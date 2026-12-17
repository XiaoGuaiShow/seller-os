"""领星 weekly advisory automation (P2) — analyse ad/product performance and
produce **structured recommendations only**. It never writes to LingXing.

Split by design:
* deterministic **metric aggregation** (code) — pulls SP campaigns + the last
  N days of campaign reports through the gateway (cache-friendly: past dates are
  immutable), aggregates spend/sales/ACOS/CTR/CVR per campaign;
* **LLM judgement** (``ai_synthesis_service.generate_text``) — turns the metric
  table into a strict-JSON proposal list (action + before→after + rationale +
  expected impact + confidence + risk), bounded by the configured guardrails.

Proposals are persisted to ``lingxing_auto_runs`` and surfaced in the UI. When
the operate switch is on (P3) these same proposals feed the triple-review +
human-confirm execution path; in P2 they are advisory.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from app.core import hub_settings as _hs
from app.services import lingxing_data as _data
from app.services import lingxing_advice as advice
from app.services import lingxing_service as _gw

logger = logging.getLogger("seller_os.services.lingxing_automation")

_run_lock = asyncio.Lock()


# --- persistence ------------------------------------------------------------
def _save_run(run: Dict[str, Any]) -> Optional[str]:
    """首次登记定时任务时，同一服务本地日已有记录就返回原 id，任何状态都不补跑。"""
    conn = _gw.connect()
    try:
        if run.get("trigger") == "scheduled" and run.get("status") == "collecting":
            scheduled_start = datetime.fromisoformat(run["started_at"])
            # 调度按本地日，库里是 UTC。两个本地零点分别换算，兼容夏令时和旧版随机 id。
            midnight = datetime.combine(scheduled_start.astimezone().date(), datetime.min.time())
            bounds = tuple((midnight + timedelta(days=i)).astimezone(timezone.utc).isoformat()
                           for i in (0, 1))
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT id FROM lingxing_auto_runs WHERE trigger='scheduled' "
                "AND started_at>=? AND started_at<? ORDER BY started_at LIMIT 1", bounds,
            ).fetchone()
            if existing:
                return existing[0]
        conn.execute(
            "INSERT OR REPLACE INTO lingxing_auto_runs "
            "(id,started_at,finished_at,status,trigger,scope_json,metrics_json,"
            "proposals_json,summary,error) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (run["id"], run.get("started_at"), run.get("finished_at"), run.get("status"),
             run.get("trigger"), json.dumps(run.get("scope"), ensure_ascii=False, default=str),
             json.dumps(run.get("metrics"), ensure_ascii=False, default=str),
             json.dumps(run.get("proposals"), ensure_ascii=False, default=str),
             run.get("summary", ""), run.get("error", "")))
        conn.commit()
        return None
    finally:
        conn.close()


def list_runs(limit: int = 30) -> List[Dict[str, Any]]:
    conn = _gw.connect()
    try:
        cur = conn.execute(
            "SELECT id,started_at,finished_at,status,trigger,summary,error "
            "FROM lingxing_auto_runs ORDER BY started_at DESC LIMIT ?", (int(limit),))
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def get_run(run_id: str) -> Optional[Dict[str, Any]]:
    conn = _gw.connect()
    try:
        cur = conn.execute("SELECT * FROM lingxing_auto_runs WHERE id=?", (run_id,))
        row = cur.fetchone()
        if not row:
            return None
        cols = [c[0] for c in cur.description]
        d = dict(zip(cols, row))
    finally:
        conn.close()
    for k in ("scope_json", "metrics_json", "proposals_json"):
        try:
            d[k[:-5]] = json.loads(d.pop(k) or "null")
        except Exception:
            d[k[:-5]] = None
    return d


# --- metric collection (deterministic) --------------------------------------
def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


async def _collect_store(store: dict, days: int, now: datetime, lag: int = 0) -> List[Dict[str, Any]]:
    """Aggregate per-campaign metrics for one store over the last ``days`` days."""
    sid = store["sid"]
    profiles = {}
    agg: Dict[str, Dict[str, float]] = {}
    today = _data.campaign_today(store, now)
    async for _, rows in _data.campaign_window(store, today, range(1 + lag, days + 1 + lag), caller="lingxing_automation"):
        for r in rows:
            cid = str(r.get("campaign_id"))
            profiles[cid] = str(r["profile_id"])
            a = agg.setdefault(cid, {"spend": 0, "sales": 0, "orders": 0, "clicks": 0, "impressions": 0})
            a["spend"] += _f(r.get("cost"))
            a["sales"] += _f(r.get("sales"))
            a["orders"] += _f(r.get("orders"))
            a["clicks"] += _f(r.get("clicks"))
            a["impressions"] += _f(r.get("impressions"))
    out: List[Dict[str, Any]] = []
    base = await _data.ad_config(store, "sp_campaigns", "lingxing_automation") if agg else {}
    for cid, m in agg.items():
        spend, sales, clicks, impr, orders = (m["spend"], m["sales"], m["clicks"],
                                              m["impressions"], m["orders"])
        info = base.get(cid, {})
        if str(info.get("profile_id")) != profiles[cid]:
            info = {}
        b = dict(campaign_id=cid, name=info.get("name"), state=info.get("state"),
                 targeting_type=info.get("targeting_type"), daily_budget=advice.number(info.get("daily_budget")),
                 start_date=(today - timedelta(days=days + lag)).isoformat(),
                 end_date=(today - timedelta(days=1 + lag)).isoformat())
        out.append({
            "sid": sid, **b,
            "spend": round(spend, 2), "sales": round(sales, 2), "orders": int(orders),
            "clicks": int(clicks), "impressions": int(impr),
            "acos": round(spend / sales, 4) if sales else None,
            "roas": round(sales / spend, 2) if spend else None,
            "ctr": round(clicks / impr, 4) if impr else None,
            "cvr": round(orders / clicks, 4) if clicks else None,
        })
    # include campaigns with no spend too (state context), but spend-sorted first
    out.sort(key=lambda x: x["spend"], reverse=True)
    return out


async def _collect(sids: List[int], days: int, max_campaigns: int,
                   problems: Optional[List[str]] = None, *, lag: int = 0) -> List[Dict[str, Any]]:
    """跨店排名只使用核齐的完整窗口，缺页时不向模型提交部分数据。"""
    if not sids:
        return []
    now = datetime.now(timezone.utc)
    rows: List[Dict[str, Any]] = []
    try:
        stores, _ = await _data.campaign_stores(sids, caller="lingxing_automation")
        for store in stores.values():
            rows.extend(await _collect_store(store, days, now, lag))
    except _gw.LingXingError as exc:
        if problems is None:
            raise
        problems.append(str(exc))
        return []
    rows.sort(key=lambda x: x["spend"], reverse=True)
    return rows[:max_campaigns]


# --- LLM advisory -----------------------------------------------------------
def _build_prompt(metrics: List[Dict[str, Any]], days: int, max_pct: int) -> str:
    table = json.dumps(metrics, ensure_ascii=False, indent=1)
    return f"""你是资深亚马逊广告优化师。下面是剔除归因等待期后的 {days} 天、按花费排序的 SP 广告活动聚合数据（JSON）。
请基于数据给出**针对性的调整建议**（仅建议，不执行）。

数据：
{table}

要求：
1. 只针对数据充分且有明确依据的活动，使用提供的目标 ACOS。达到目标不代表盈利。
2. 每条建议的预算/出价改动幅度**不得超过 ±{max_pct}%**（护栏）。
3. action 取值：decrease_budget | increase_budget | pause | enable | keep。
4. 给出量化依据（引用 ACOS/ROAS/CTR/CVR/花费/订单）与预期影响、置信度(0~1)、风险(low/medium/high)。
5. **只输出 JSON**，不要任何额外文字，结构如下：
{{
  "summary": "一句话总体判断，40 字以内，不要引用编号",
  "proposals": [
    {{
      "sid": <int>, "campaign_id": "<str>", "campaign_name": "<str>",
      "metric": {{"spend":..,"sales":..,"acos":..,"orders":..}},
      "current": {{"daily_budget":..,"state":".."}},
      "action": "decrease_budget|increase_budget|pause|enable|keep",
      "proposed": {{"daily_budget":..,"state":".."}},
      "change_pct": <number>,
      "rationale": "..", "expected_impact": "..",
      "confidence": <0~1>, "risk": "low|medium|high"
    }}
  ]
}}
若没有任何值得调整的活动，proposals 返回 []。"""


def _parse_json(text: str) -> Dict[str, Any]:
    """Extract the JSON object from a model response (tolerates code fences)."""
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", t, re.DOTALL)
    if m:
        t = m.group(1)
    else:
        i, j = t.find("{"), t.rfind("}")
        if i != -1 and j != -1:
            t = t[i:j + 1]
    return json.loads(t)


def _enforce_guardrails(proposals: list, max_pct: float, metrics: list) -> list:
    """只接受原始范围内可复核的建议。幅度按现值复算，不信任模型自报的百分比。"""
    scope = {(str(m["sid"]), m["campaign_id"]): m for m in metrics}
    out = []
    seen = set()
    for p in proposals:
        if not isinstance(p, dict):
            continue
        key = str(p.get("sid")), str(p.get("campaign_id"))
        row = scope.get(key)
        if not row or key in seen or not row.get("target_acos"):
            continue
        action = p.get("action")
        budget = row["daily_budget"]
        current = p.get("current") or {}
        proposed = p.get("proposed") or {}
        if (not isinstance(current, dict) or not isinstance(proposed, dict)
                or advice.number(current.get("daily_budget")) != budget or budget <= 0
                or str(current.get("state")).lower() != str(row["state"]).lower()):
            continue
        change = 0.0
        if action in ("increase_budget", "decrease_budget"):
            value = advice.number(proposed.get("daily_budget"))
            up = action == "increase_budget"
            if (not advice.enabled(row) or value <= 0 or (value > budget) != up or value == budget
                    or proposed.get("state", row["state"]) != row["state"]
                    or advice.bounded_price(budget, value, max_pct) != value):
                continue
            at_target = row["sales"] > 0 and row["orders"] > 0 and (
                Decimal(str(row["spend"])) <= Decimal(str(row["sales"])) * Decimal(str(row["target_acos"])))
            if up != at_target:
                continue
            change = round((value / budget - 1) * 100, 2)
            proposed = {"daily_budget": value}
        elif action in ("pause", "enable"):
            state = "paused" if action == "pause" else "enabled"
            if (proposed.get("state") != state or str(row["state"]).lower() == state
                    or advice.number(proposed.get("daily_budget", budget)) != budget):
                continue
            proposed = {"state": state}
        elif action == "keep":
            proposed = {}
        else:
            continue
        seen.add(key)
        out.append({**p, "sid": row["sid"], "campaign_id": row["campaign_id"],
                    "campaign_name": row.get("name") or row["campaign_id"],
                    "metric": {k: row[k] for k in ("spend", "sales", "acos", "orders")},
                    "current": {"daily_budget": budget, "state": row["state"]},
                    "proposed": proposed, "change_pct": change})
    return out


async def _resolve_sids() -> List[int]:
    raw = (_hs.get("lingxing_auto_stores") or "").replace("，", ",").strip()
    if raw:
        return [int(x) for x in raw.split(",") if x.strip().isdigit()]
    sellers = await _data.fetch_dataset("sellers")
    return [int(s["sid"]) for s in (sellers.get("rows") or []) if str(s.get("sid", "")).isdigit()]


async def run_once(trigger: str = "manual") -> Dict[str, Any]:
    """Execute one advisory run. Serialised; returns the persisted run dict."""
    async with _run_lock:
        run: Dict[str, Any] = {
            "id": uuid.uuid4().hex[:12],
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None, "status": "collecting", "trigger": trigger,
            "scope": None, "metrics": None, "proposals": None, "summary": "", "error": "",
        }
        existing = _save_run(run)
        if existing:
            previous = get_run(existing)
            if previous is None:
                raise RuntimeError("当日定时建议记录已丢失，请核对运行历史")
            return previous
        try:
            if not _gw.is_master_enabled():
                raise _gw.LingXingError("领星集成未启用（总开关关闭）")
            days = int(_hs.get("lingxing_auto_report_days") or 7)
            max_c = int(_hs.get("lingxing_auto_max_campaigns") or 40)
            cfg = _hs.load()
            max_pct, lag = advice.change_limit(cfg), advice.wait_days(cfg)
            target = advice.targets(cfg)["target_acos"]
            sids = await _resolve_sids()
            run["scope"] = {"sids": sids, "days": days, "max_campaigns": max_c,
                            "excluded_days": lag, "target_acos": target}
            metrics = []
            raw_rows = []
            if target and 0 < max_pct <= 100:
                raw_rows = await _collect(sids, days, max_c, lag=lag)
                metrics = [dict(r, target_acos=target) for r in raw_rows
                           if str(r.get("state")).lower() in ("enabled", "paused")
                           and r["daily_budget"] > 0 and r["spend"] > 0
                           and ((r["orders"] > 0 and r["sales"] > 0)
                                or advice.zero_orders(r, int(cfg.get("lingxing_bid_min_clicks") or 15)))]
            run["metrics"] = metrics
            run["status"] = "analyzing"
            _save_run(run)

            if not metrics:
                reason = "目标待确认" if not target else "活动配置、报表或幅度依据不足"
                run.update(status="done", summary=reason + "，暂停自动化建议。",
                           proposals=[], finished_at=datetime.now(timezone.utc).isoformat())
                _save_run(run)
                await _notify_run(run)
                return run

            from app.services import lingxing_ai
            prompt = _build_prompt(metrics, days, max_pct)
            provider = _hs.get("lingxing_analysis_provider") or "global"
            raw = await lingxing_ai._review_generate(provider, prompt)
            parsed = _parse_json(raw)
            proposed = parsed.get("proposals") or []
            proposals = _enforce_guardrails(proposed, max_pct, metrics)
            summary = parsed.get("summary", "")
            if len(proposals) != len(proposed) or len(raw_rows) != len(metrics):
                summary = f"核对后保留 {len(proposals)} 条建议。依据不足或超出限制的建议已暂停。"
            run.update(status="done", summary=summary,
                       proposals=proposals, finished_at=datetime.now(timezone.utc).isoformat())
            _save_run(run)
            await _notify_run(run)
            return run
        except Exception as e:  # noqa: BLE001
            run.update(status="failed", error=str(e)[:500],
                       finished_at=datetime.now(timezone.utc).isoformat())
            _save_run(run)
            await _notify_run(run)
            return run


async def _notify_run(run: Dict[str, Any]) -> None:
    """Best-effort webhook summary when an advisory run finishes (esp. the
    scheduled weekly run, which no one is watching)."""
    try:
        from app.services import lingxing_ai as _op
        if run.get("status") == "failed":
            await _op.send_alert(f"自动化建议运行失败：{run.get('error', '')[:200]}")
        else:
            n = len(run.get("proposals") or [])
            await _op.send_alert(
                f"自动化建议完成（{'定时' if run.get('trigger') == 'scheduled' else '手动'}）："
                f"{n} 条建议。{(run.get('summary') or '')[:150]}")
    except Exception:  # noqa: BLE001
        logger.debug("_op.send_alert 失败（旁路，已忽略）", exc_info=True)


def start_background_run(trigger: str = "manual") -> str:
    """Kick a run without blocking the request; returns the run id immediately."""
    run_id = uuid.uuid4().hex[:12]

    async def _go():
        await run_once(trigger=trigger)

    asyncio.create_task(_go(), name=f"lingxing-auto-{run_id}")
    return run_id


# --- scheduler --------------------------------------------------------------
def _int_setting(key: str, default: int, lo: int, hi: int) -> int:
    """0 是有效值（周一 / 0 点 / 整点），不能用 `or default` 兜底。"""
    v = _hs.get(key)
    try:
        n = int(v) if v is not None and v != "" else default
    except (TypeError, ValueError):
        n = default
    return n if lo <= n <= hi else default


def advisory_time() -> "tuple[int, int, int]":
    """(weekday 0=周一…6=周日, 时, 分)。"""
    return (_int_setting("lingxing_auto_weekday", 0, 0, 6), _int_setting("lingxing_auto_hour", 9, 0, 23),
            _int_setting("lingxing_auto_minute", 0, 0, 59))


def due(now: datetime, last_fired_date: Optional[str]) -> bool:
    """到了设定那天的设定时刻、这一小时内、今天还没跑过。每分钟醒一次检查，分钟才不会被错过。"""
    wd, hr, mn = advisory_time()
    return now.weekday() == wd and now.hour == hr and now.minute >= mn and last_fired_date != now.strftime("%Y-%m-%d")


async def scheduler_loop() -> None:
    """Weekly trigger: wakes every minute, fires once on the configured
    weekday+hour:minute. Best-effort; gated by ``lingxing_auto_enabled``."""
    last_fired_date: Optional[str] = None
    while True:
        try:
            if _hs.get("lingxing_auto_enabled") and _gw.is_master_enabled():
                now = datetime.now()
                today = now.strftime("%Y-%m-%d")
                if due(now, last_fired_date):
                    await run_once(trigger="scheduled")
                    last_fired_date = today
        except Exception as e:  # noqa: BLE001
            logger.warning("lingxing auto scheduler error: %s", e)
        await asyncio.sleep(60)
