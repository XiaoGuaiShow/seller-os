"""广告建议。先核齐归因等待期外的日报和当前对象，再按明确的目标和幅度生成候选。"""
from __future__ import annotations

import asyncio
import logging
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core import hub_settings as _hs
from app.services import lingxing_advice as advice
from app.services import lingxing_data as _data
from app.services import lingxing_service as _gw

logger = logging.getLogger("seller_os.services.lingxing_optimizer")


def _cfg() -> Dict[str, Any]:
    return _hs.load()


async def _report_window(sid: int, c: dict) -> tuple:
    store = await _data.campaign_store(sid, caller="lingxing_optimizer")
    today = _data.campaign_today(store, datetime.now(timezone.utc))
    first = advice.wait_days(c) + 1
    win = int(c.get("lingxing_opt_window_days") or 30)
    return store, today, range(first, first + win)


async def _report_rows(dataset: str, window: tuple):
    store, today, ages = window
    if dataset == "sp_campaign_report":
        # 缺日或缺页必须终止本轮，避免对不完整的窗口计算预算利用率。
        async for _, rows in _data.campaign_window(store, today, ages, caller="lingxing_optimizer"):
            yield rows
        return
    profile = None
    for age in ages:
        day = (today - timedelta(days=age)).isoformat()
        batch = await _data.sp_batch(store, dataset, day, ttl=_data.campaign_ttl(age),
                                     force=False, caller="lingxing_optimizer")
        if not batch["complete"]:
            raise _gw.LingXingError(f"{day} {batch['reason']}")
        rows = batch["rows"]
        if rows:
            pid = str(rows[0]["profile_id"])
            if profile and profile != pid:
                raise _gw.LingXingError(f"{day} 跨日广告账号不一致")
            profile = pid
        yield rows


def _bucket() -> Dict[str, float]:
    return {"spend": 0.0, "sales": 0.0, "orders": 0.0, "clicks": 0.0, "impressions": 0.0}


def _add(b: Dict[str, float], r: Dict[str, Any]) -> None:
    b["spend"] += advice.number(r.get("cost")); b["sales"] += advice.number(r.get("sales"))
    b["orders"] += advice.number(r.get("orders")); b["clicks"] += advice.number(r.get("clicks"))
    b["impressions"] += advice.number(r.get("impressions"))


def _metrics(b: Dict[str, float]) -> Dict[str, Any]:
    s, sa, ck, im, od = b["spend"], b["sales"], b["clicks"], b["impressions"], b["orders"]
    return {"spend": round(s, 2), "sales": round(sa, 2), "orders": int(od), "clicks": int(ck),
            "impressions": int(im), "acos": (s / sa) if sa else None, "cpc": (s / ck) if ck else None,
            "rpc": (sa / ck) if ck else None, "cvr": (od / ck) if ck else None,
            "aov": (sa / od) if od else None}


async def _agg(sid: int, dataset: str, key_fn: Callable[[Dict[str, Any]], Any],
               capture: Tuple[str, ...],
               on_day: Optional[Callable[[], None]] = None, *, window: Optional[tuple] = None) -> Dict[Any, Dict[str, Any]]:
    """Sum a per-day report over the window, bucketed by key_fn; capture static fields."""
    out: Dict[Any, Dict[str, Any]] = {}
    if window is None:
        window = await _report_window(sid, _cfg())
    async for rows in _report_rows(dataset, window):
        if on_day:
            on_day()
        for r in rows:
            k = key_fn(r)
            if k is None:
                continue
            b = out.get(k)
            if b is None:
                b = {"_b": _bucket(), "_days": set()}
                for c in capture:
                    b[c] = r.get(c)
                out[k] = b
            b["_days"].add(r["report_date"])
            _add(b["_b"], r)
    return out


async def search_terms(window: tuple, on_day=None) -> dict:
    return await _agg(window[0]["sid"], "sp_search_term_report",
                      lambda r: (str(r["campaign_id"]), str(r["ad_group_id"]), r["query"].strip()),
                      ("profile_id",), window=window, on_day=on_day)


async def _recent_touched(sid: int) -> set:
    """target_ids touched by executed/rolled_back tickets within the cooldown."""
    from app.services import lingxing_operate as _op
    days = int(_cfg().get("lingxing_cooldown_days") or 7)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    touched = set()
    for t in _op.list_tickets(200):
        if t.get("status") not in ("executed", "rolled_back"):
            continue
        intent = t.get("intent") or {}
        if str(intent.get("sid")) != str(sid):
            continue
        try:
            if datetime.fromisoformat(t.get("created_at")) < cutoff:
                continue
        except Exception:
            logger.debug("if datetime.fromisoformat 失败（旁路，已忽略）", exc_info=True)
        tid = intent.get("target_id") or intent.get("keyword_text")
        if tid:
            touched.add(str(tid))
    return touched


async def run_store(sid: int,
                    progress: Optional[Callable[[str, int, int], None]] = None, *,
                    patrol_days: Optional[int] = None) -> Dict[str, Any]:
    c = _cfg()
    if patrol_days is not None:
        # 巡检只看所选周期内已过等待期的部分，不另取关键词出价。
        mature_days = patrol_days - advice.wait_days(c)
        if mature_days <= 0:
            raise _gw.LingXingError("本期仍在归因等待期，暂停搜索词建议")
        c = {**c, "lingxing_opt_window_days": mature_days}
    basis = advice.targets(c)
    target, breakeven = basis["target_acos"], basis["breakeven_acos"]
    neg_clicks = int(c.get("lingxing_neg_min_clicks") or 15)
    bid_clicks = int(c.get("lingxing_bid_min_clicks") or 15)
    scale_orders = int(c.get("lingxing_scale_min_orders") or 3)
    harvest_orders = int(c.get("lingxing_harvest_min_orders") or 3)
    step = advice.change_limit(c)
    floor = advice.number(c.get("lingxing_bid_floor")) or 0.02
    window = await _report_window(sid, c)
    store, today, ages = window
    win = len(ages)
    start, end = [(today - timedelta(days=age)).isoformat() for age in (ages[-1], ages[0])]
    total_steps = 3 * win + 2
    state = {"done": 0}

    def tick(phase: str) -> None:
        state["done"] += 1
        if progress:
            try:
                progress(phase, min(state["done"], total_steps), total_steps)
            except Exception:  # noqa: BLE001 — progress must never break the run
                logger.debug("progress 失败（旁路，已忽略）", exc_info=True)

    touched = await _recent_touched(sid)
    cands: List[Dict[str, Any]] = []
    gaps: List[str] = []

    def pause(reason: str):
        if reason not in gaps:
            gaps.append(reason)

    cr = await _agg(sid, "sp_campaign_report", lambda r: str(r["campaign_id"]), ("profile_id",),
                    window=window, on_day=lambda: tick("核对活动日报"))
    try:
        campaigns = await _data.ad_config(store, "sp_campaigns", "lingxing_optimizer") if cr else {}
    except _gw.LingXingError as exc:
        campaigns = {}
        pause(f"活动配置未核齐，{exc}")
    tick("核对活动配置")
    active = {}
    for cid, b in cr.items():
        row = campaigns.get(cid)
        if not row or str(row["profile_id"]) != str(b["profile_id"]) or not row.get("state"):
            pause("部分活动配置、账号或状态待核")
        elif advice.enabled(row):
            active[cid] = row

    def matches(cid, b):
        if (cid not in cr or str(cr[cid]["profile_id"]) != str(b["profile_id"])
                or not b["_days"] <= cr[cid]["_days"]):
            pause("明细与活动日报的账号、活动或日期不一致")
            return False
        return cid in active

    try:
        st = await search_terms(window, lambda: tick("核对搜索词日报")) if active else {}
    except _gw.LingXingError as exc:
        st = {}
        pause(f"搜索词建议暂停，{exc}")
    for (cid, group, q), b in st.items():
        if not matches(cid, b):
            continue
        m = _metrics(b["_b"])
        base = dict(sid=sid, campaign_id=cid, ad_group_id=group, target_name=q, metrics=m,
                    opt_target=target, opt_breakeven=breakeven)
        if advice.zero_orders(m, neg_clicks) and q not in touched:
            why = f"{m['clicks']} 次点击，0 单，花费 {m['spend']}"
            cands.append(dict(base, lever="否词", op_type="negate_keyword",
                              rule=f"广告组 {group} 达到 {neg_clicks} 次点击门槛，建议组内精准否定",
                              significance=why, rationale=why,
                              payload=dict(op_type="negate_keyword", sid=sid, campaign_id=cid,
                                           ad_group_id=group, keyword_text=q, match_type="negativeExact",
                                           rationale=why)))
        elif (target and m["orders"] >= harvest_orders and m["clicks"] > 0 and m["sales"] > 0
              and m["spend"] >= 0 and m["acos"] <= target):
            suggested = round(m["rpc"] * target, 2)
            if suggested >= floor:
                cands.append(dict(base, lever="收割", op_type="add_keyword", advisory=True,
                                  harvest=dict(query=q, source_campaign_id=cid, source_ad_group_id=group,
                                               suggested_bid=suggested, match_type="EXACT"),
                                  rule=f"广告组 {group} 达到订单门槛且 ACOS 不高于目标，考虑精准投放",
                                  significance=f"{m['orders']} 单，ACOS {m['acos']:.2%}",
                                  rationale=f"建议竞价 {suggested}，请核对目标活动和广告组"))

    if patrol_days is not None:
        return {"candidates": [x for x in cands if x["lever"] == "否词"], "gaps": gaps,
                "start_date": start, "end_date": end}

    try:
        kr = await _agg(sid, "sp_keyword_report",
                        lambda r: (str(r["campaign_id"]), str(r["ad_group_id"]), str(r["keyword_id"])),
                        ("keyword_text", "profile_id"), window=window,
                        on_day=lambda: tick("核对关键词日报")) if active and target else {}
        bids = await _data.ad_config(store, "sp_keywords", "lingxing_optimizer") if kr else {}
    except _gw.LingXingError as exc:
        kr, bids = {}, {}
        pause(f"调价暂停，{exc}")
    tick("核对当前竞价")
    for (cid, group, kid), b in kr.items():
        if not matches(cid, b) or kid in touched:
            continue
        row = bids.get(kid, {})
        cur = advice.number(row.get("bid"))
        if (str(row.get("profile_id")) != str(b["profile_id"]) or str(row.get("campaign_id")) != cid
                or str(row.get("ad_group_id")) != group or not row.get("state") or cur <= 0):
            pause("部分关键词的归属、状态或当前竞价待核")
            continue
        m = _metrics(b["_b"])
        if not advice.enabled(row) or m["clicks"] < bid_clicks or m["spend"] < 0:
            continue
        if advice.zero_orders(m, bid_clicks):
            desired, reason = floor, f"{m['clicks']} 次点击，0 单，花费 {m['spend']}"
        elif m["sales"] > 0 and m["orders"] > 0 and m["acos"] > target:
            desired, reason = max(floor, m["rpc"] * target), f"ACOS {m['acos']:.2%} 高于目标 {target:.2%}"
        elif m["sales"] > 0 and m["orders"] >= scale_orders and m["acos"] <= 0.8 * target:
            desired, reason = m["rpc"] * target, f"ACOS {m['acos']:.2%} 不高于目标的 80%"
            if desired <= cur:
                continue
        else:
            continue
        if (m["orders"] == 0 or m["acos"] > target) and desired >= cur:
            continue
        price = advice.bounded_price(cur, desired, step)
        if price is None or abs(price - cur) <= cur * .02:
            continue
        lever = "降bid" if price < cur else "加bid"
        cand = _bid_cand(lever, sid, kid, b["keyword_text"] or kid, cur, price, m, target, breakeven,
                         f"{reason}，单次调整不超过 {step:g}%", f"{reason}，{cur} → {price}")
        cand.update(campaign_id=cid, ad_group_id=group)
        cand["payload"].update(campaign_id=cid, ad_group_id=group)
        cands.append(cand)

    for cid, info in active.items():
        m = _metrics(cr[cid]["_b"])
        bud = advice.number(info.get("daily_budget"))
        if not target or cid in touched:
            continue
        if bud <= 0:
            pause("部分活动当前预算待核")
            continue
        avg_daily = m["spend"] / win
        if avg_daily >= 0.85 * bud and m["orders"] > 0 and m["sales"] > 0 and m["acos"] <= target:
            new_bud = advice.bounded_price(bud, 2 * bud, step)
            if new_bud is None:
                continue
            why = f"日均花费 {avg_daily:.2f}，预算 {bud}，ACOS {m['acos']:.2%} 不高于目标 {target:.2%}"
            cands.append(dict(lever="加预算", op_type="campaign_budget", sid=sid, campaign_id=cid,
                              target_name=info.get("name") or cid, metrics=m, opt_target=target,
                              opt_breakeven=breakeven, current={"daily_budget": bud},
                              proposed={"daily_budget": new_bud}, change_pct=round((new_bud / bud - 1) * 100, 1),
                              rule=why, significance=f"预算利用率 {avg_daily / bud:.0%}", rationale=why,
                              payload=dict(op_type="campaign_budget", sid=sid, target_id=cid,
                                           target_name=info.get("name") or cid, cur_value=bud,
                                           new_value=new_bud, rationale=why)))

    # carry the rule trail into each ticket payload (for review rubric + report)
    for cc in cands:
        if cc.get("payload"):
            cc["payload"]["opt"] = {"lever": cc["lever"], "rule": cc["rule"],
                                    "significance": cc.get("significance"), "metrics": cc.get("metrics"),
                                    "target_acos": target, "start_date": start, "end_date": end,
                                    "breakeven_acos": cc.get("opt_breakeven", breakeven)}

    order = {"否词": 0, "收割": 1, "降bid": 2, "加bid": 3, "加预算": 4}
    cands.sort(key=lambda c: (order.get(c["lever"], 9), -(c["metrics"].get("spend") or 0)))
    return {
        **basis, "sid": sid, "window_days": win, "start_date": start, "end_date": end,
        "excluded_days": advice.wait_days(c), "per_campaign": False, "gaps": gaps,
        "note": "。".join([basis["note"], *gaps]),
        "count": len(cands), "candidates": cands,
    }


# --- background runs (persisted, with progress) ------------------------------
def _save_opt_run(run: Dict[str, Any]) -> None:
    conn = _gw.connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO lingxing_optimizer_runs "
            "(id,sid,started_at,finished_at,status,phase,done,total,summary,result_json,error) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (run["id"], run.get("sid"), run.get("started_at"), run.get("finished_at"),
             run.get("status"), run.get("phase", ""), int(run.get("done") or 0),
             int(run.get("total") or 0), run.get("summary", ""),
             json.dumps(run.get("result"), ensure_ascii=False, default=str) if run.get("result") is not None else "",
             run.get("error", "")))
        conn.commit()
    finally:
        conn.close()


def list_opt_runs(sid: Optional[int] = None, limit: int = 20) -> List[Dict[str, Any]]:
    conn = _gw.connect()
    try:
        q = ("SELECT id,sid,started_at,finished_at,status,phase,done,total,summary,error "
             "FROM lingxing_optimizer_runs ")
        args: List[Any] = []
        if sid is not None:
            q += "WHERE sid=? "
            args.append(int(sid))
        q += "ORDER BY started_at DESC LIMIT ?"
        args.append(int(limit))
        cur = conn.execute(q, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def get_opt_run(run_id: str) -> Optional[Dict[str, Any]]:
    conn = _gw.connect()
    try:
        cur = conn.execute("SELECT * FROM lingxing_optimizer_runs WHERE id=?", (run_id,))
        row = cur.fetchone()
        if not row:
            return None
        cols = [c[0] for c in cur.description]
        d = dict(zip(cols, row))
    finally:
        conn.close()
    try:
        d["result"] = json.loads(d.pop("result_json") or "null")
    except Exception:
        d["result"] = None
    return d


def start_background_run(sid: int) -> Dict[str, Any]:
    """Kick one rule-engine run in the background; returns the run row
    immediately so the UI can poll ``get_opt_run`` for progress + result."""
    run: Dict[str, Any] = {
        "id": uuid.uuid4().hex[:12], "sid": int(sid),
        "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None,
        "status": "running", "phase": "启动中", "done": 0, "total": 0,
        "summary": "", "result": None, "error": "",
    }
    _save_opt_run(run)

    def _progress(phase: str, done: int, total: int) -> None:
        run.update(phase=phase, done=done, total=total)
        _save_opt_run(run)

    async def _go() -> None:
        try:
            res = await run_store(int(sid), progress=_progress)
            run.update(status="done", phase="完成", result=res,
                       summary=f"候选 {res.get('count', 0)} 条 · {res.get('note', '')}"[:200],
                       finished_at=datetime.now(timezone.utc).isoformat())
        except Exception as e:  # noqa: BLE001
            run.update(status="failed", error=str(e)[:500], phase="失败",
                       finished_at=datetime.now(timezone.utc).isoformat())
        _save_opt_run(run)

    asyncio.create_task(_go(), name=f"lingxing-opt-{run['id']}")
    return run


def _bid_cand(lever, sid, kid, name, cur, new_bid, m, target, breakeven, rule, rationale):
    return {
        "lever": lever, "op_type": "keyword_bid", "sid": sid, "target_id": kid, "target_name": name,
        "metrics": m, "current": {"bid": cur}, "proposed": {"bid": new_bid},
        "opt_target": target, "opt_breakeven": breakeven,
        "change_pct": round((new_bid - cur) / cur * 100, 1) if cur else None,
        "rule": rule, "significance": f"{m['clicks']}点击/{m['orders']}单",
        "rationale": rationale,
        "payload": {"op_type": "keyword_bid", "sid": sid, "target_id": kid, "target_name": name,
                    "new_value": new_bid, "rationale": rationale},
    }
