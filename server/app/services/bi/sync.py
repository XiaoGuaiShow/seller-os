"""BI 同步：把领星「产品表现」按「每店每天」攒进本地数据仓。

规则
----
* 回填窗口 = 最近 ``bi_backfill_days`` 天（本地模式含今天，统一账号截至各店已结束的业务日）。**新的天先拉**：开启后几分钟内
  就能看到最近一周，而不是等十几分钟回填完才有东西。
* 哪些天要（重）拉：
    - 从没拉过 / 上次失败且过了 30 分钟；
    - 最近 3 天：亚马逊的 Sessions、退款会回补，超过 6 小时就重拉；今天超过 1 小时重拉；
    - 折算币种换了（行里的 currency 与当前设置不同）。
* 限流：领星文档要求串行、单店请求间隔 ≥1 秒。这里每次调用后睡 1.2 秒，整轮串行。
* 领星连不上（换令牌失败）时**整轮停下**，不对每个店挨个撞墙；下一轮再看。
* 每轮最多调 ``_MAX_CALLS_PER_ROUND`` 次，剩下的下一轮继续 —— 回填期间也不会长时间
  独占领星配额。
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from app.core import hub_settings as _hs
from app.core import marketplaces as _mkt
from app.core.security import workspace_id
from app.services import sync_owner
from app.services import lingxing_data as _data
from app.services import lingxing_openapi as _openapi
from app.services import lingxing_service as _gw
from app.services.bi import scope, source, warehouse

logger = logging.getLogger("seller_os.services.bi.sync")

_CALL_GAP_S = source.CALL_GAP_S
_MAX_CALLS_PER_ROUND = scope.MAX_DAYS
_RETRY_ERROR_AFTER_S = 1800
_RECENT_DAYS = 3
_RECENT_REFRESH_S = 6 * 3600
_TODAY_REFRESH_S = 3600
_LOOP_INTERVAL_S = 600


@dataclass
class SyncState:
    progress: Dict[str, Any] = field(default_factory=lambda: {
        "running": False, "done": 0, "total": 0, "started_at": 0.0,
        "finished_at": 0.0, "last_error": "", "trigger": "",
    })
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    manual_task: Optional[asyncio.Task] = None


_states: Dict[Optional[int], SyncState] = {}


def current_state() -> SyncState:
    # create_task 继承当前上下文。每个账号保留自己的最近一轮结果供失败重试。
    owner = workspace_id()
    if owner not in _states:
        _states.setdefault(owner, SyncState())
    return _states[owner]


def currency() -> str:
    c = str(_hs.get("bi_currency")).strip().upper()
    return c if c in ("CNY", "USD") else _hs.DEFAULT_BI_CURRENCY


def running() -> bool:
    state = current_state()
    return state.lock.locked() or state.progress["running"]


def backfill_days() -> int:
    try:
        return max(7, min(int(_hs.get("bi_backfill_days") or 90), 730))
    except (TypeError, ValueError):
        return 90


def window(today: Optional[date] = None, days: Optional[int] = None) -> List[str]:
    """最近 N 天（含今天），新的在前。"""
    today = today or date.today()
    n = days or backfill_days()
    return [(today - timedelta(days=i)).isoformat() for i in range(n)]


def plan(sids: List[int], *, today: Optional[date] = None, now: Optional[float] = None,
         days: Optional[int] = None, cur: Optional[str] = None,
         closed_zone: Optional[ZoneInfo] = None) -> List[tuple]:
    """算出这一轮要拉的 (sid, day) 列表，新的天在前。纯函数，便于测试。"""
    now = now if now is not None else time.time()
    today = today or date.today()
    cur = cur or currency()
    win = window(today, days)
    states = warehouse.sync_states(sids, win)
    recent = set(win[:_RECENT_DAYS])
    todo: List[tuple] = []
    for day in win:
        for sid in sids:
            st = states.get((sid, day))
            if st is None:
                todo.append((sid, day))
                continue
            synced_at = float(st.get("synced_at") or 0)
            age = now - synced_at
            if st.get("status") != "ok":
                if age > _RETRY_ERROR_AFTER_S:
                    todo.append((sid, day))
                continue
            # 接管前可能存有该店当天的快照。即使刚同步过，闭日后也须完整重取。
            if closed_zone and datetime.fromtimestamp(synced_at, closed_zone).date().isoformat() <= day:
                todo.append((sid, day))
            elif st.get("currency") and st["currency"] != cur:
                todo.append((sid, day))
            elif day == today.isoformat() and age > _TODAY_REFRESH_S:
                todo.append((sid, day))
            elif day in recent and age > _RECENT_REFRESH_S:
                todo.append((sid, day))
    return todo


def completed_plan(stores: dict, cur: str, days: int) -> list[tuple]:
    """以目录核验时各店的最近闭日为终点，合并后再限量，避免首店独占回填。"""
    now = time.time()
    todo = []
    for sid, store in sorted(stores.items()):
        todo.extend(plan([sid], today=date.fromisoformat(store["last_day"]), now=now,
                         days=days, cur=cur, closed_zone=ZoneInfo(store["tz"])))
    return sorted(todo, key=lambda pair: pair[1], reverse=True)


async def _store_list() -> List[Dict[str, Any]]:
    """店铺清单。连不上时用缓存（店铺不常变）。"""
    try:
        res = await _data.fetch_dataset("sellers", {}, caller="bi")
        rows = res.get("rows") or []
    except (_gw.LingXingError, ValueError):
        hit = _data.latest_cached("sellers")
        rows = (hit or {}).get("rows") or []
    out = []
    for row in rows if isinstance(rows, list) else []:
        meta = _mkt.store_meta(row)
        if isinstance(meta.get("sid"), int):
            out.append(meta)
    if out:
        warehouse.save_stores(out)
    return out


def status() -> Dict[str, Any]:
    cur = currency()
    progress = current_state().progress
    conn = _openapi.connection_state()
    stores, problem = scope.report_stores()
    return {
        "enabled": bool(_hs.get("bi_sync_enabled")),
        "lingxing_configured": _openapi.is_configured(),
        "lingxing_enabled": _gw.is_master_enabled(),
        "connection": conn,
        "currency": cur,
        "backfill_days": backfill_days(),
        "progress": {**progress, "unattempted": []} if progress["running"] else dict(progress),
        "coverage": warehouse.coverage(cur),
        "stores": list(stores.values()), "catalog_error": problem,
    }


def manual(sids: list, start: str, end: str, mode: str, preview_id: Optional[str]) -> Dict[str, Any]:
    """在同一事件循环中重新核验并预占本轮，不在检查和预占之间让出执行权。"""
    state = current_state()
    progress = state.progress
    if running():
        raise RuntimeError("已有同步正在运行，请结束后重新预览")
    batch = scope.preview(sids, start, end, mode, currency(), progress)
    if preview_id is None:
        return {k: v for k, v in batch.items() if k != "binding"}
    if preview_id != batch["preview_id"]:
        raise ValueError("预览已失效，请重新核对店铺、日期和币种")
    if not batch["total"]:
        raise ValueError("所选范围无需取数")
    _start("manual", batch["total"], batch["scope"])
    progress["unattempted"] = [[r["sid"], r["day"]] for r in batch["days"] if r["read"]]
    state.manual_task = asyncio.create_task(_run(batch, batch["total"]))
    return {"ok": True, "progress": dict(progress)}


def _start(trigger: str, total: int, bounds: Optional[dict] = None) -> None:
    current_state().progress.update(
        running=True, done=0, total=total, started_at=time.time(), finished_at=0,
        last_error="", trigger=trigger, scope=bounds, failed=[], retained=[], unattempted=[],
    )


async def sync_once(*, trigger: str = "scheduled", max_calls: int = _MAX_CALLS_PER_ROUND,
                    owner: Optional[sync_owner.Owner] = None) -> Dict[str, Any]:
    """手动任务只能通过预览确认入口。个人后台任务必须持有本轮部署绑定。"""
    if trigger == "manual":
        raise ValueError("请在经营分析中选择范围并预览")
    if workspace_id() is not None and owner is None:
        raise sync_owner.Stopped
    if running():
        return {"skipped": "running", "progress": dict(current_state().progress)}
    _start(trigger, 0)
    return await _run(None, max_calls, owner=owner)


class ScheduledSyncError(ValueError):
    """自动同步未完整执行。只返回本地诊断，不暴露上游响应。"""


async def scheduled_batch(batch: dict, still_current) -> int:
    if (workspace_id() is None or running() or batch["mode"] != "refresh"
            or len(batch["scope"]["sids"]) != 1 or not 1 <= batch["total"] <= 7):
        raise ScheduledSyncError("自动同步范围失效或有其他同步正在运行")
    progress = current_state().progress
    _start("personal_schedule", batch["total"], batch["scope"])
    progress["unattempted"] = [[r["sid"], r["day"]] for r in batch["days"] if r["read"]]
    result = await _run(batch, batch["total"], still_current=still_current)
    if result.get("skipped") or progress["failed"] or progress["done"] != batch["total"]:
        raise ScheduledSyncError("本轮未全部同步成功，已保留原有成功记录，请在经营分析中查看进度")
    return progress["done"]


class _ScopeChanged(ValueError):
    pass


async def _run(batch: Optional[dict], max_calls: int, *, still_current=None,
               owner: Optional[sync_owner.Owner] = None) -> Dict[str, Any]:
    state = current_state()
    progress = state.progress
    async with state.lock:
        try:
            if not (_openapi.is_configured() and _gw.is_master_enabled()):
                progress["last_error"] = "领星未配置或数据总开关未开"
                return {"skipped": "lingxing_off"}
            if batch:
                bounds = batch["scope"]
                cur = bounds["currency"]
                todo = [(r["sid"], r["day"]) for r in batch["days"] if r["read"]]

                def check():
                    if still_current is not None and not still_current():
                        raise _ScopeChanged("计划已变更，已停止同步")
                    try:
                        _, binding = scope.selected(bounds["sids"], bounds["end"])
                    except ValueError as exc:
                        raise _ScopeChanged(str(exc)) from exc
                    if binding != batch["binding"] or currency() != cur:
                        raise _ScopeChanged("同步范围或连接已变化，请重新预览")

                check()
                warehouse.save_stores(batch["stores"])
            elif owner:
                check = owner.check
                check()
                cur = currency()
                todo = completed_plan(owner.stores, cur, backfill_days())[:max_calls]
                progress["unattempted"] = [[sid, day] for sid, day in todo]
            else:
                stores = await _store_list()
                todo = plan([s["sid"] for s in stores])[:max_calls]
                cur = currency()
            progress["total"] = len(todo)
            for sid, day in todo:
                if progress["done"]:
                    await asyncio.sleep(_CALL_GAP_S)
                try:
                    if batch or owner:
                        rows = await source.fetch_store_day(sid, day, cur, check=check)
                        check()
                    else:
                        rows = await source.fetch_store_day(sid, day, cur)
                    warehouse.replace_day(sid, day, cur, rows)
                except (_ScopeChanged, sync_owner.Stopped):
                    raise
                except Exception as exc:  # 单日校验不通过时保留上次成功数据
                    if owner:
                        owner.check()
                    msg = str(exc) if isinstance(exc, (_gw.LingXingError, ValueError)) else type(exc).__name__
                    if owner:
                        msg = "产品表现读取或校验失败，已保留原数据"
                    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                        msg = "领星请求超时"
                    msg = (msg or type(exc).__name__)[:300]
                    warehouse.mark_error(sid, day, cur, msg)
                    progress["failed"].append([sid, day])
                    if warehouse.sync_states([sid], [day])[(sid, day)]["status"] == "ok":
                        progress["retained"].append([sid, day])
                    progress["last_error"] = msg
                    if _openapi.connection_state().get("ok") is False:
                        progress["done"] += 1
                        break
                progress["done"] += 1
            return {"done": progress["done"], "total": progress["total"]}
        except _ScopeChanged as exc:
            progress["last_error"] = str(exc)
            return {"skipped": "scope_changed"}
        except sync_owner.Stopped:
            progress["last_error"] = "自动同步归属或店铺目录已失效，本轮已停止"
            return {"skipped": "scope_changed"}
        except Exception:
            logger.exception("经营分析同步中断")
            progress["last_error"] = "同步中断，请核对本地数据仓与连接"
            return {"skipped": "interrupted"}
        finally:
            progress["unattempted"] = progress["unattempted"][progress["done"]:]
            progress.update(running=False, finished_at=time.time())


async def scheduled_once():
    async with sync_owner.owner("bi_sync_enabled") as owner:
        if _hs.get("bi_sync_enabled"):
            return await sync_once(trigger="scheduled", owner=owner)


async def scheduler_loop() -> None:
    """后台循环。开关每轮重新读：配置页改完不用重启服务。"""
    await asyncio.sleep(120)   # 让开机先稳下来，别和驾驶舱预热抢领星配额
    while True:
        started = time.monotonic()
        try:
            await scheduled_once()
        except asyncio.CancelledError:
            raise
        except Exception:   # noqa: BLE001
            logger.warning("BI 自动同步未完成，请核对任务归属、店铺目录和连接")
        await asyncio.sleep(sync_owner.next_delay(started, _LOOP_INTERVAL_S))
