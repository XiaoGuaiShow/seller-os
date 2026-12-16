"""BI 同步：把领星「产品表现」按「每店每天」攒进本地数据仓。

规则
----
* 回填窗口 = 最近 ``bi_backfill_days`` 天（含今天）。**新的天先拉**：开启后几分钟内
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
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from app.core import hub_settings as _hs
from app.core import marketplaces as _mkt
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

#: 当前这一轮的进度（给页面看「正在同步 37/120」）。
_progress: Dict[str, Any] = {"running": False, "done": 0, "total": 0, "started_at": 0.0,
                             "finished_at": 0.0, "last_error": "", "trigger": ""}
_lock = asyncio.Lock()
_manual_task: Optional[asyncio.Task] = None


def currency() -> str:
    c = str(_hs.get("bi_currency") or "CNY").upper()
    return c if c in ("CNY", "USD") else "CNY"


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
         days: Optional[int] = None, cur: Optional[str] = None) -> List[tuple]:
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
            age = now - float(st.get("synced_at") or 0)
            if st.get("status") != "ok":
                if age > _RETRY_ERROR_AFTER_S:
                    todo.append((sid, day))
                continue
            if st.get("currency") and st["currency"] != cur:
                todo.append((sid, day))
            elif day == today.isoformat() and age > _TODAY_REFRESH_S:
                todo.append((sid, day))
            elif day in recent and age > _RECENT_REFRESH_S:
                todo.append((sid, day))
    return todo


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
    conn = _openapi.connection_state()
    stores = warehouse.stores()
    problem = ""
    try:
        for sid, s in scope.catalog()["stores"].items():
            stores[sid] = {**s, "group_key": s["group"], "group_name": s["account_name"],
                           "erp_name": s["erp_account_name"], "verified": True}
    except ValueError as exc:
        problem = str(exc)
    return {
        "enabled": bool(_hs.get("bi_sync_enabled")),
        "lingxing_configured": _openapi.is_configured(),
        "lingxing_enabled": _gw.is_master_enabled(),
        "connection": conn,
        "currency": currency(),
        "backfill_days": backfill_days(),
        "progress": {**_progress, "unattempted": []} if _progress["running"] else dict(_progress),
        "coverage": warehouse.coverage(),
        "stores": list(stores.values()), "catalog_error": problem,
    }


def manual(sids: list, start: str, end: str, mode: str, preview_id: Optional[str]) -> Dict[str, Any]:
    """在同一事件循环中重新核验并预占本轮，不在检查和预占之间让出执行权。"""
    global _manual_task
    if _lock.locked() or _progress["running"]:
        raise RuntimeError("已有同步正在运行，请结束后重新预览")
    batch = scope.preview(sids, start, end, mode, currency(), _progress)
    if preview_id is None:
        return {k: v for k, v in batch.items() if k != "binding"}
    if preview_id != batch["preview_id"]:
        raise ValueError("预览已失效，请重新核对店铺、日期和币种")
    if not batch["total"]:
        raise ValueError("所选范围无需取数")
    _start("manual", batch["total"], batch["scope"])
    _progress["unattempted"] = [[r["sid"], r["day"]] for r in batch["days"] if r["read"]]
    _manual_task = asyncio.create_task(_run(batch, batch["total"]))
    return {"ok": True, "progress": dict(_progress)}


def _start(trigger: str, total: int, bounds: Optional[dict] = None) -> None:
    _progress.update(running=True, done=0, total=total, started_at=time.time(), finished_at=0,
                     last_error="", trigger=trigger, scope=bounds, failed=[], retained=[], unattempted=[])


async def sync_once(*, trigger: str = "scheduled", max_calls: int = _MAX_CALLS_PER_ROUND) -> Dict[str, Any]:
    """定时任务继续使用全局配置。手动任务只能通过预览确认入口。"""
    if trigger == "manual":
        raise ValueError("请在经营分析中选择范围并预览")
    if _lock.locked() or _progress["running"]:
        return {"skipped": "running", "progress": dict(_progress)}
    _start(trigger, 0)
    return await _run(None, max_calls)


class _ScopeChanged(ValueError):
    pass


async def _run(batch: Optional[dict], max_calls: int) -> Dict[str, Any]:
    async with _lock:
        try:
            if not (_openapi.is_configured() and _gw.is_master_enabled()):
                _progress["last_error"] = "领星未配置或数据总开关未开"
                return {"skipped": "lingxing_off"}
            if batch:
                bounds = batch["scope"]
                cur = bounds["currency"]
                todo = [(r["sid"], r["day"]) for r in batch["days"] if r["read"]]

                def check():
                    try:
                        _, binding = scope.selected(bounds["sids"], bounds["end"])
                    except ValueError as exc:
                        raise _ScopeChanged(str(exc)) from exc
                    if binding != batch["binding"] or currency() != cur:
                        raise _ScopeChanged("同步范围或连接已变化，请重新预览")

                check()
                warehouse.save_stores(batch["stores"])
            else:
                stores = await _store_list()
                todo = plan([s["sid"] for s in stores])[:max_calls]
                cur = currency()
            _progress["total"] = len(todo)
            for sid, day in todo:
                if _progress["done"]:
                    await asyncio.sleep(_CALL_GAP_S)
                try:
                    if batch:
                        rows = await source.fetch_store_day(sid, day, cur, check=check)
                        check()
                    else:
                        rows = await source.fetch_store_day(sid, day, cur)
                    warehouse.replace_day(sid, day, cur, rows)
                except _ScopeChanged:
                    raise
                except Exception as exc:  # 单日校验不通过时保留上次成功数据
                    msg = str(exc) if isinstance(exc, (_gw.LingXingError, ValueError)) else type(exc).__name__
                    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                        msg = "领星请求超时"
                    msg = (msg or type(exc).__name__)[:300]
                    warehouse.mark_error(sid, day, cur, msg)
                    _progress["failed"].append([sid, day])
                    if warehouse.sync_states([sid], [day])[(sid, day)]["status"] == "ok":
                        _progress["retained"].append([sid, day])
                    _progress["last_error"] = msg
                    if _openapi.connection_state().get("ok") is False:
                        _progress["done"] += 1
                        break
                _progress["done"] += 1
            return {"done": _progress["done"], "total": _progress["total"]}
        except _ScopeChanged as exc:
            _progress["last_error"] = str(exc)
            return {"skipped": "scope_changed"}
        except Exception:
            logger.exception("经营分析同步中断")
            _progress["last_error"] = "同步中断，请核对本地数据仓与连接"
            return {"skipped": "interrupted"}
        finally:
            _progress["unattempted"] = _progress["unattempted"][_progress["done"]:]
            _progress.update(running=False, finished_at=time.time())


async def scheduler_loop() -> None:
    """后台循环。开关每轮重新读：配置页改完不用重启服务。"""
    await asyncio.sleep(120)   # 让开机先稳下来，别和驾驶舱预热抢领星配额
    while True:
        try:
            if _hs.get("bi_sync_enabled"):
                await sync_once(trigger="scheduled")
        except asyncio.CancelledError:
            raise
        except Exception:   # noqa: BLE001
            logger.warning("BI 同步循环异常（已忽略，下一轮再试）", exc_info=True)
        await asyncio.sleep(_LOOP_INTERVAL_S)
