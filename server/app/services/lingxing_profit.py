"""商品盈利管理专员。经营分析只读同一主机数据仓，SP 投放仅用于确定范围，不分摊利润。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from itertools import zip_longest
from zoneinfo import ZoneInfo

from app.services import lingxing_advice as advice
from app.services import lingxing_data as data
from app.services import lingxing_service as gw
from app.services import lingxing_products as goods
from app.services.bi import sync, warehouse


def owner(store: dict) -> dict:
    return {
        "erp_account": str(store["erp_account"]),
        "marketplace_id": str(store["marketplace_id"]),
        "seller": hashlib.sha256(str(store["seller_id"]).encode()).hexdigest(),
        "currency": store["currency"],
        "sid": str(store["sid"]),
    }


def _limited_trial(cfg: dict) -> bool:
    stop = cfg.get("lingxing_profit_trial_until")
    return cfg.get("lingxing_profit_trial") is True and type(stop) is int and stop > 0


def family_window(store: dict, start: date, end: date, *, coverage: list[str] | None = None) -> tuple[dict, dict]:
    """默认拒绝换父。限期只读复核可显式接收缺口，移除受影响的完整父体及其所有子体。"""
    if not store.get("seller_id") or not store.get("marketplace_id") or not store.get("currency"):
        raise ValueError("缺少卖家、站点或币种")
    if not warehouse.db_path().is_file():
        raise ValueError("经营分析未同步")
    currency = sync.currency()
    with warehouse.snapshot(), warehouse.connect() as conn:
        sid = store["sid"]
        old = conn.execute("SELECT group_key,country FROM bi_stores WHERE sid=?", (sid,)).fetchone()
        if not old or old["group_key"] != store["group"] or old["country"] not in (store["country"], store["code"]):
            raise ValueError("经营分析的账号或站点不匹配")
        args = sid, start.isoformat(), end.isoformat()
        records = conn.execute(
            "SELECT day,status,currency,rows FROM bi_sync_days WHERE sid=? AND day BETWEEN ? AND ?", args
        )
        calendar = {r["day"]: r for r in records}
        for offset in range((end - start).days + 1):
            day = (start + timedelta(days=offset)).isoformat()
            row = calendar.get(day)
            if not row or row["status"] != "ok" or row["currency"] != currency:
                raise ValueError(f"{day} 的经营数据未齐或币种不匹配")
        remaining = {key: r["rows"] for key, r in calendar.items()}
        families, mapping = {}, {}
        conflicted, moved = set(), set()
        for row in conn.execute(
            "SELECT day,asin,parent_asin,currency,predict_gross_profit,spend,volume,amount "
            "FROM bi_asin_daily WHERE sid=? AND day BETWEEN ? AND ?",
            args,
        ):
            if row["day"] not in remaining or row["currency"] != currency:
                raise ValueError("经营明细的日期或币种不匹配")
            remaining[row["day"]] -= 1
            asin, parent = row["asin"], row["parent_asin"]
            if not all(re.fullmatch(r"[A-Z0-9]{10}", v or "") for v in (asin, parent)):
                raise ValueError("商品缺少明确父体")
            original = mapping.setdefault(asin, parent)
            if original != parent:
                if coverage is None:
                    raise ValueError("同一商品在观察期内更换了父体")
                conflicted.update((original, parent))
                moved.add(asin)
            f = families.setdefault(
                parent, {"parent": parent, "currency": currency, "profit": 0, "units": 0, "ads": 0, "amount": 0}
            )
            for field, source in (
                ("profit", "predict_gross_profit"),
                ("ads", "spend"),
                ("amount", "amount"),
                ("units", "volume"),
            ):
                try:
                    val = Decimal(str(row[source]))
                except InvalidOperation as exc:
                    raise ValueError("经营指标缺失或无效") from exc
                if not val.is_finite():
                    raise ValueError("经营指标无效")
                f[field] += val
        if any(remaining.values()):
            raise ValueError("经营明细与日同步行数不符")
    # 所有原始行（含隔离行）都必须先通过日历、行数、币种和金额校验。
    if conflicted:
        excluded = {a for a, p in mapping.items() if p in conflicted}
        for parent in conflicted:
            del families[parent]
        for asin in excluded:
            del mapping[asin]
        sample = "、".join(sorted(moved)[:3])
        note = (f"{start} 至 {end} 有 {len(moved)} 个子体换父（如 {sample}），"
                f"已排除关联的 {len(conflicted)} 个父体及 {len(excluded)} 个子体，未分摊。")
        if note not in coverage:
            coverage.append(note)
    members = defaultdict(list)
    for asin, parent in mapping.items():
        members[parent].append(asin)
    for f in families.values():
        f["members"] = hashlib.sha256("|".join(sorted(members[f["parent"]])).encode()).hexdigest()
        for k in ("profit", "ads", "amount", "units"):
            f[k] = float(round(f[k], 2))
    return families, mapping


def product_sets(products: dict) -> dict:
    grouped = defaultdict(list)
    for ad in products.values():
        if ad.get("state") == "archived":
            continue
        key = (str(ad["profile_id"]), str(ad["campaign_id"]))
        grouped[key].append(
            (
                str(ad["ad_group_id"]),
                str(ad["ad_id"]),
                ad.get("asin") or "",
                ad.get("sku") or "",
                ad.get("state") or "",
            )
        )
    return grouped


def footprint(ads: list) -> str:
    return hashlib.sha256(json.dumps(sorted(ads), ensure_ascii=False).encode()).hexdigest()


async def verify_products(store: dict, intent: dict) -> None:
    """重新核对投放范围，不能把旧方案套到已换品的活动上。"""
    basis = intent["specialist"]
    if owner(store) != basis["owner"]:
        raise gw.LingXingError("店铺归属或币种已变化，请重新分析")
    key = (intent["profile_id"], intent["campaign_id"])
    products = await data.ad_config(store, "sp_product_ads", "ticket")
    ads = product_sets(products).get(key)
    if not ads or footprint(ads) != basis["products"]:
        raise gw.LingXingError("投放商品或广告组已变化，请重新分析")
    if intent["op_type"] == "target_bid":
        for dataset, field in (("sp_campaigns", "campaign_id"), ("sp_adgroups", "ad_group_id")):
            obj = (await data.ad_config(store, dataset, "ticket")).get(intent[field]) or {}
            if obj.get("state") != "enabled" or (str(obj.get("profile_id")), str(obj.get("campaign_id"))) != key:
                raise gw.LingXingError("定向所属活动或广告组已变化，请重新分析")


async def _targets(store: dict, by_campaign: dict, start: date, end: date, cfg: dict, lag: int) -> dict:
    """只挑同一父体下高花费低产出的独立定向。候选价由系统限幅，AI 只能选取。"""
    if not by_campaign:
        return {}
    totals = {}
    for n in range((end - start).days + 1):
        day = (end - timedelta(days=n)).isoformat()
        batch = await data.sp_batch(
            store,
            "sp_target_report",
            day,
            ttl=data.campaign_ttl(n + lag + 1),
            force=False,
            caller="lingxing_automation",
        )
        if not batch["complete"]:
            raise gw.LingXingError("定向报表不完整")
        for r in batch["rows"]:
            cid, gid, tid = (str(r[k]) for k in ("campaign_id", "ad_group_id", "target_id"))
            if cid not in by_campaign:
                continue
            m = by_campaign[cid]
            if str(r["profile_id"]) != m["profile_id"]:
                raise ValueError("定向与活动广告账号不同")
            t = totals.setdefault(
                tid,
                {
                    "target_id": tid,
                    "campaign_id": cid,
                    "ad_group_id": gid,
                    "clicks": 0,
                    "orders": 0,
                    "spend": 0,
                    "sales": 0,
                },
            )
            if (cid, gid) != (t["campaign_id"], t["ad_group_id"]):
                raise ValueError("定向归属发生变化")
            for k in ("clicks", "orders", "sales", "spend"):
                t[k] += Decimal(str(r["cost" if k == "spend" else k]))
    if not totals:
        return {}
    live = await data.ad_config(store, "sp_targets", "lingxing_automation")
    selected = {}
    for tid, t in sorted(totals.items(), key=lambda kv: -kv[1]["spend"]):
        cid = t["campaign_id"]
        obj = live.get(tid, {})
        if (
            cid in selected
            or not advice.enabled(obj)
            or str(obj.get("campaign_id")) != cid
            or str(obj.get("profile_id")) != by_campaign[cid]["profile_id"]
            or str(obj.get("ad_group_id")) != t["ad_group_id"]
            or t["ad_group_id"] not in by_campaign[cid]["groups"]
            or t["clicks"] < max(1, int(cfg["lingxing_bid_min_clicks"]))
            or t["spend"] <= max(0, t["sales"])
            or t["sales"] < 0
        ):
            continue
        bid = advice.number(obj.get("bid"))
        new = advice.bounded_price(bid, 0, advice.change_limit(cfg))
        if not new or new < advice.number(cfg["lingxing_bid_floor"]):
            continue
        selected[cid] = {
            **t,
            "bid": bid,
            "new_bid": new,
            "sales": float(round(t["sales"], 2)),
            "spend": float(round(t["spend"], 2)),
            "orders": int(t["orders"]),
            "clicks": int(t["clicks"]),
        }
    return selected


def trend_for(family: dict, periods: dict, weeks: list) -> dict:
    """仅看截至同一观察日的数据。滚动累计与四段独立周分开，不能重复计票。"""
    def comparable(row):
        return bool(row and row["currency"] == family["currency"] and row["members"] == family["members"])

    pnl = {str(n): r["profit"] if comparable(r) else None for n, r in periods.items()}
    separate = [w["profit"] if comparable(w) and w["ads"] > 0 else None for w in weeks]
    usable = [v for v in separate if v is not None]
    losses = sum(v < 0 for v in usable)
    latest = separate[0]
    extended = any(pnl[n] is not None and pnl[n] < 0 for n in ("14", "30"))
    repeated = losses >= 2 and extended
    if latest is None:
        tier = "观察"
    elif latest < 0:
        tier = "优先复核" if repeated else "当周亏损"
    else:
        tier = "反复跟踪" if repeated else "观察"
    downside = round(sum(max(-v, 0) for v in usable) / len(usable), 2) if usable else None
    return {"tier": tier, "weeks": separate, "losses": losses, "valid": len(usable), "pnl": pnl,
            "weekly_downside": downside}


def trend_windows(store: dict, start: date, end: date, families: dict, *, window=None) -> tuple[dict, list]:
    """和主窗口共用同一读事务。缺少历史窗口时仅说明现有证据。"""
    cache = {(start, end): families}
    gaps = []

    def read(days, offset=0):
        last = end - timedelta(days=offset)
        first = last - timedelta(days=days - 1)
        if (first, last) not in cache:
            try:
                cache[first, last] = (window or family_window)(store, first, last)[0]
            except (ValueError, sqlite3.Error) as e:
                gaps.append(f"{first} 至 {last} " + (str(e) if isinstance(e, ValueError) else "历史数据不可读"))
                cache[first, last] = {}
        return cache[first, last]

    periods = {n: read(n) for n in (7, 14, 30)}
    weeks = [read(7, k * 7) for k in range(4)]
    profiles = {}
    for parent, f in families.items():
        profiles[parent] = trend_for(f, {n: records.get(parent) for n, records in periods.items()},
                                     [records.get(parent) for records in weeks])
    return profiles, gaps


def context_window(store: dict, end: date) -> dict:
    """仅作经营解释线索。均价是实际销售额除以销量，库存只取期末，不推算自然订单。"""
    with warehouse.connect() as conn:
        records = conn.execute(
            "SELECT parent_asin, SUM(amount) AS sales, SUM(volume) AS units, "
            "SUM(return_count) AS returns_n, SUM(promotion_discount) AS promo, "
            "SUM(ad_sales_amount) AS attributed, "
            "SUM(CASE WHEN day=? THEN afn_fulfillable_quantity END) AS available, "
            "COUNT(*) AS n, COUNT(return_count) AS nr, COUNT(promotion_discount) AS np, "
            "COUNT(ad_sales_amount) AS na, SUM(day=?) AS last_n, "
            "COUNT(CASE WHEN day=? THEN afn_fulfillable_quantity END) AS inv_n "
            "FROM bi_asin_daily WHERE sid=? AND day BETWEEN ? AND ? GROUP BY parent_asin",
            (str(end), str(end), str(end), store["sid"], str(end - timedelta(days=6)), str(end)),
        )
        return {r["parent_asin"]: {
            "unit_price": round(r["sales"] / r["units"], 2) if r["units"] > 0 else None,
            "returns": r["returns_n"] if r["nr"] == r["n"] else None,
            "promotion": round(r["promo"], 2) if r["np"] == r["n"] else None,
            "ad_sales": round(r["attributed"], 2) if r["na"] == r["n"] else None,
            "available": r["available"] if r["last_n"] and r["inv_n"] == r["last_n"] else None,
        } for r in records}


def previous_portfolios(stores: dict, *, skip_daily=False) -> dict:
    """仅取每店最近一次同归属的完整经营快照，跳过旧版和无数据报告。"""
    pending = {sid: owner(s) for sid, s in stores.items() if s.get("seller_id")}
    found = {}
    if pending:
        with closing(gw.connect()) as conn:
            for run_id, raw in conn.execute(
                "SELECT id,scope_json FROM lingxing_auto_runs WHERE status='done' "
                "AND (?=0 OR json_extract(scope_json,'$.cadence') IS NOT 'daily') ORDER BY started_at DESC LIMIT 12",
                (int(skip_daily),),
            ):
                for card in (json.loads(raw) or {}).get("stores", []):
                    if not isinstance(card, dict):
                        continue
                    sid = card.get("sid")
                    if sid in pending and card.get("portfolio") and pending[sid] == card.get("owner"):
                        found[sid] = (run_id, card)
                        del pending[sid]
                if not pending:
                    break
    return found


def business_scan(store: dict, start: date, end: date, cfg: dict, card: dict, prior=None) -> tuple[dict, dict, dict]:
    """父体风险与 SP 候选分开。没有配置目标时也能只读复盘。"""
    if not warehouse.db_path().is_file():
        raise ValueError("经营分析未同步")
    notes = card.setdefault("coverage_notes", []) if _limited_trial(cfg) else None

    def window(shop, first, last):
        if notes is None:
            return family_window(shop, first, last)
        return family_window(shop, first, last, coverage=notes)

    with warehouse.snapshot():
        families, parents = window(store, start, end)
        if notes:
            card["partial_portfolio"] = True
            if not families:
                raise ValueError("换父涉及本期全部父体，无可归属的商品经营明细")
            card["gap"] = "本期仅分析归属稳定的父体"
        profiles, gaps = trend_windows(store, start, end, families, window=window)
        factors = context_window(store, end)
        card["owner"] = owner(store)
        card["group_key"] = hashlib.sha256(store["group"].encode()).hexdigest()
        with warehouse.connect() as conn:
            port = card["portfolio"] = goods.build(conn, store, start, end, families, cfg, window, profiles)
        if prior:
            rid, old = prior
            first, last = date.fromisoformat(old["start"]), date.fromisoformat(old["end"])
            try:
                reread = families if (first, last) == (start, end) else window(store, first, last)[0]
                port["changes"] = goods.changes(old["portfolio"]["parents"], reread, rid, old["start"], old["end"])
                for parent, rev in port["changes"].items():
                    if parent in port["parents"] and (rev["before"] < 0) != (rev["after"] < 0):
                        port["parents"][parent]["hold"] = True
            except (ValueError, sqlite3.Error):
                port["revision_gap"] = "原报告期间已无法完整核对"
        if not families:
            card["gap"] = "观察期内无商品经营明细"
    card["history_gaps"] = gaps
    card["losses"] = sorted((f for f in families.values() if f["profit"] < 0 and f["ads"] > 0),
                            key=lambda f: f["profit"])
    card["risks"] = []
    for parent, f in families.items():
        profile = profiles[parent]
        if profile["pnl"]["7"] is not None:
            profile["context"] = factors.get(parent, {})
        if profile["tier"] == "观察" and not (f["profit"] < 0 and f["ads"] > 0):
            continue
        row = port["parents"][parent]
        ratio, source = row["target"], row["source"]
        card["risks"].append({"parent": parent, "currency": f["currency"], **profile,
                              "target": ratio, "source": source})
    return families, parents, profiles


async def manual_keywords(store: dict, by_campaign: dict, start: date, end: date, cfg: dict, lag: int) -> list:
    """按广告账号、活动、广告组及关键词汇总。只读线索不转为否词或出价工单。"""
    manual = {cid: m for cid, m in by_campaign.items() if str(m.get("targeting_type")).lower() == "manual"}
    if not manual:
        return []
    totals = {}
    for n in range((end - start).days + 1):
        batch = await data.sp_batch(store, "sp_keyword_report", str(end - timedelta(days=n)),
                                    ttl=data.campaign_ttl(n + lag + 1), force=False, caller="lingxing_automation")
        if not batch["complete"]:
            raise ValueError("关键词日报不完整")
        for r in batch["rows"]:
            cid, gid, kid = (str(r[k]) for k in ("campaign_id", "ad_group_id", "keyword_id"))
            row = manual.get(cid)
            if not row or gid not in row["groups"]:
                continue
            if str(r["profile_id"]) != row["profile_id"]:
                raise ValueError("关键词广告账号不一致")
            key = cid, gid, kid
            t = totals.setdefault(key, {"clicks": Decimal(0), "orders": Decimal(0),
                                        "cost": Decimal(0), "sales": Decimal(0)})
            for k in t:
                t[k] += Decimal(str(r[k]))
    findings = []
    for (cid, gid, kid), t in sorted(totals.items(), key=lambda pair: -pair[1]["cost"]):
        if t["clicks"] < max(1, int(cfg["lingxing_bid_min_clicks"])) or t["sales"] < 0 or t["cost"] <= t["sales"]:
            continue
        item = {"campaign": cid, "group": gid, "keyword": kid, "spend": float(round(t["cost"], 2)),
                "sales": float(round(t["sales"], 2)), "clicks": int(t["clicks"]), "orders": int(t["orders"])}
        findings.append(item)
        manual[cid].setdefault("keyword_review", item)
    return findings


def inspect_business(store: dict, days: int, now: datetime, lag: int, cfg: dict, prior=None) -> tuple:
    end = data.campaign_today(store, now) - timedelta(days=lag + 1)
    start = end - timedelta(days=days - 1)
    card = {
        "sid": store["sid"],
        "name": store["name"],
        "currency": store["currency"],
        "start": start.isoformat(),
        "end": end.isoformat(),
        "mapped": 0,
        "losses": [],
    }
    try:
        return card, start, end, business_scan(store, start, end, cfg, card, prior)
    except (ValueError, sqlite3.Error) as exc:
        card["gap"] = str(exc) if isinstance(exc, ValueError) else "经营数据暂不可读"
        return card, start, end, None


async def inspect_store(store: dict, rows: list, days: int, now: datetime, lag: int, cfg: dict, prior=None,
                        *, prepared=None) -> dict:
    card, start, end, snapshot = prepared or inspect_business(store, days, now, lag, cfg, prior)
    card.update(scanned=len(rows), spend=round(sum(r["spend"] for r in rows), 2),
                active=sum(r["spend"] > 0 for r in rows))
    for r in rows:
        r["currency"] = store["currency"]
        r["store_name"] = store["name"]
    if not card["active"]:
        return card
    limited = _limited_trial(cfg)
    if not snapshot:
        if limited:
            card.setdefault("coverage_notes", []).append(f"经营明细未核齐，{card['active']} 个有花费 SP 活动未归属。")
        return card
    families, parents, profiles = snapshot
    try:
        ads = product_sets(await data.ad_config(store, "sp_product_ads", "lingxing_automation"))
    except gw.LingXingError:
        card["gap"] = "，".join(filter(None, (card.get("gap"), "投放商品清单未核齐")))
        if limited:
            card.setdefault("coverage_notes", []).append(f"投放商品清单未核齐，{card['active']} 个有花费 SP 活动未归属。")
        return card
    negative = {}
    unmatched = defaultdict(list)
    for m in rows:
        if m["spend"] <= 0:
            continue
        cid = m["campaign_id"]
        products = ads.get((m["profile_id"], cid), [])
        groups = sorted({group for group, _, _, _, state in products if state == "enabled"})
        matches = {parents.get(asin) for _, _, asin, _, _ in products}
        # 每个有花费活动只记首个阻断原因，不能把跨父体或缺商品的花费分给其余商品。
        reason = ""
        if not products:
            reason = "未匹配到未归档的投放商品"
        elif any(state not in ("enabled", "paused") for *_, state in products):
            reason = "投放商品状态待核"
        elif not groups:
            reason = "无启用的投放商品"
        elif None in matches:
            reason = "投放商品缺少本期可核实的父体"
        elif len(matches) != 1:
            reason = "同一活动跨多个父体"
        if reason:
            if limited:
                unmatched[reason].append(str(cid))
            continue
        f = families[matches.pop()]
        m["family"] = f
        m["trend"] = profiles[f["parent"]]
        port = card["portfolio"]
        goods.record_sp(port, m)
        m["revised"] = port["parents"][f["parent"]].get("hold", False)
        m["basis"] = {"owner": owner(store), "products": footprint(products), "profit_floor": port["floor"],
                      "variants": goods.basis(port, {a for _, _, a, _, _ in products}), "days": days}
        m["groups"] = groups
        card["mapped"] += 1
        if f["profit"] < 0 and advice.enabled(m):
            negative[cid] = m
    if cfg.get("lingxing_profit_trial"):
        for reason, ids in sorted(unmatched.items()):
            sample = "、".join(sorted(ids)[:3])
            card.setdefault("coverage_notes", []).append(
                f"{len(ids)} 个有花费 SP 活动未归属，{reason}（活动 ID 示例 {sample}）。"
            )
        return card
    try:
        card["keywords"] = await manual_keywords(store, negative, start, end, cfg, lag)
    except (gw.LingXingError, ValueError):
        card["keyword_gap"] = True
        for m in negative.values():
            if str(m.get("targeting_type")).lower() == "manual":
                m["keyword_gap"] = True
    try:
        targets = await _targets(store, negative, start, end, cfg, lag)
    except (gw.LingXingError, ValueError):
        card["gap"] = "定向明细未核齐，亏损父体仅观察"
        for m in negative.values():
            m["target_gap"] = True
    else:
        for cid, t in targets.items():
            negative[cid]["target"] = t
    return card


def decision(row: dict, action: str) -> str:
    """模型只能选动作，不能改变对象、证据、归属或越过不确定性。"""
    f = row.get("family")
    if not f or not row.get("basis"):
        return "未能把全部投放商品核对到同一父体，仅供观察"
    if f["ads"] <= 0 or not f["profit"]:
        return "父体广告费或盈亏依据不足"
    blocked = goods.restriction(row, action)
    if blocked:
        return blocked
    if row.get("target_gap"):
        return "定向报表未核齐，暂不调整"
    if "trend" in row:
        trend = row["trend"]
        if trend["tier"] == "反复跟踪":
            return "近期已转好但历史反复亏损，继续观察"
        if row.get("keyword_gap"):
            return "关键词数据未核齐，暂不调整"
        if action != "decrease_bid":
            if row.get("keyword_review"):
                return "先核查广告组与关键词，暂不调整整个活动"
            if not row.get("orders") or not row.get("sales"):
                return "零单只提示检查，不能据此调整整个活动"
            profit7, profit14 = trend["pnl"]["7"], trend["pnl"]["14"]
            if not profit7 or not profit14 or profit7 * f["profit"] <= 0 or profit14 * f["profit"] <= 0:
                return "7 天和 14 天的盈亏依据不齐或方向不同"
            if action in ("increase_budget", "enable") and not (trend.get("context", {}).get("available") or 0) > 0:
                return "期末可售库存不足或待核，不扩大投放"
        elif row.get("target") and not row["target"]["orders"]:
            return "定向零单只供复核，需核对后续归因"
        elif trend["pnl"]["7"] is not None and trend["pnl"]["7"] >= 0:
            return "近期已不亏损，先核对经营变化"
    if row.get("target") and action != "decrease_bid":
        return "先核对具体定向，不扩大到整个活动"
    if action in ("decrease_budget", "pause", "decrease_bid"):
        if f["profit"] >= 0:
            return "父体仍盈利，先核对变体引流"
        if action != "decrease_bid" and row["sales"] and row["spend"] <= row["sales"] * row["target_acos"]:
            return "活动在目标范围内，先检查其他成本"
    elif f["profit"] <= 0 or not row["sales"] or row["spend"] > row["sales"] * row["target_acos"]:
        return "加预算或启用需要父体盈利且活动达到目标"
    return ""


def check_family(store: dict, basis: dict) -> None:
    """确认前复读同一期间，回补、改绑或币种变化均不沿用旧结论。"""
    try:
        start, end = date.fromisoformat(basis["start"]), date.fromisoformat(basis["end"])
        with warehouse.snapshot():
            families, _ = family_window(store, start, end)
            if "variants" in basis:
                with warehouse.connect() as conn:
                    children = goods.details(conn, store["sid"], start, end)
                for asin, old_child in basis["variants"].items():
                    current_child = children.get(asin)
                    if not current_child:
                        raise ValueError("投放变体缺失")
                    parent = families[current_child["parent_asin"]]
                    current_child["kind"] = goods.classify(current_child["profit"], current_child["ads"], parent["profit"])
                    if old_child != current_child:
                        raise ValueError("投放变体数据已变化")
            if "trend" in basis:
                profiles, _ = trend_windows(store, start, end, families)
                parent = basis["family"]["parent"]
                current = profiles.get(parent)
                if current and current["pnl"]["7"] is not None:
                    current["context"] = context_window(store, end).get(parent, {})
                if current != basis["trend"]:
                    raise ValueError("历史窗口已变化")
    except (sqlite3.Error, ValueError) as exc:
        raise gw.LingXingError("无法核对原父体数据，请重新分析") from exc
    old = basis["family"]
    if families.get(old["parent"]) != old:
        raise gw.LingXingError("父体或原观察期经营数据已变，请重新分析")


def select(rows: list, maximum: int) -> list:
    """店内按花费排序，店间轮换，不以不同币种的金额相互排名。"""
    buckets = defaultdict(list)
    for r in rows:
        buckets[r["sid"]].append(r)
    for bucket in buckets.values():
        bucket.sort(
            key=lambda r: (
                not r.get("target"),
                not r.get("family"),
                (r.get("trend") or {}).get("tier") != "优先复核",
                (r.get("family") or {}).get("profit", 0) >= 0,
                -r["spend"],
            )
        )
    result = []
    for turn in zip_longest(*buckets.values()):
        result.extend(r for r in turn if r is not None)
        if len(result) >= maximum:
            break
    return result[:maximum]


def decision_history(stores: dict) -> list:
    """只展示同主机、店铺、站点的专员工单状态。拒绝和回执不明不进入收益复盘。"""
    statuses = {"pending_verification": "待核验", "executed": "已执行", "rolled_back": "已回滚",
                "rollback_failed": "回滚失败", "failed": "失败", "guardrail_blocked": "条件不满足",
                "reviewing": "复核中", "review_rejected": "复核否决", "rejected": "已驳回",
                "awaiting_human": "待确认", "executing": "执行中",
                "verified_applied": "人工核验已生效", "verified_not_applied": "人工核验未生效"}
    rows = []
    with closing(gw.connect()) as conn:
        for tid, stamp, raw, status in conn.execute(
                "SELECT id, updated_at, intent_json, status FROM lingxing_op_ticket "
                "WHERE source LIKE 'run:%' ORDER BY updated_at DESC"):
            intent = json.loads(raw)
            basis = intent.get("specialist")
            shop = stores.get(intent.get("sid"))
            if not basis or not shop or basis["owner"] != owner(shop):
                continue
            rows.append([shop["name"], basis["family"]["parent"], str(intent["campaign_id"]),
                         tid, statuses.get(status, status), str(stamp)[:10]])
            if len(rows) == 30:
                break
    return rows


def followups(stores: dict, now: datetime, lag: int) -> list:
    """仅观察有明确外部成功回执的专员工单。排除执行当天，保留归因等待期。"""

    with closing(gw.connect()) as conn:
        records = conn.execute(
            "SELECT id,intent_json,result_json FROM lingxing_op_ticket "
            "WHERE source LIKE 'run:%' AND status='executed' ORDER BY updated_at DESC"
        ).fetchall()
    checks, windows = [], {}
    for tid, raw, result in records:
        intent = json.loads(raw)
        basis = intent.get("specialist")
        store = stores.get(int(intent["sid"])) if basis else None
        if not store or owner(store) != basis["owner"]:
            continue
        receipt = json.loads(result or "{}") or {}
        if not receipt.get("completed_at") or receipt.get("action") != "execute":
            continue
        stamp = datetime.fromisoformat(receipt["completed_at"]).astimezone(ZoneInfo(store["tz"]))
        start = stamp.date() + timedelta(days=1)
        end = start + (date.fromisoformat(basis["end"]) - date.fromisoformat(basis["start"]))
        old = basis["family"]
        check = {
            "ticket": tid,
            "store": store["name"],
            "parent": old["parent"],
            "currency": old["currency"],
            "before": old,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "note": "等待归因和经营数据",
        }
        checks.append(check)
        if end >= data.campaign_today(store, now) - timedelta(days=max(lag, basis["lag"])):
            continue
        try:
            key = (store["sid"], start, end)
            if key not in windows:
                windows[key] = family_window(store, start, end)[0]
            after = windows[key].get(old["parent"])
            if after and after["currency"] != old["currency"]:
                check["note"] = "毛利折算币种已变，无法对比"
            elif after:
                note = (
                    "两期有记录的变体不同，谨慎比较"
                    if old["members"] != after["members"]
                    else "同周期对比，不能单独归因"
                )
                check.update(after=after, note=note)
            else:
                check["note"] = "观察期内未找到该父体"
        except (sqlite3.Error, ValueError):
            check["note"] = "观察期数据未核齐"
    return checks


def _ticket(run: dict, row: dict, p: dict) -> dict:
    """只把持久化的本次建议转为工单。活动和定向各自只有一个待改字段。"""
    scope, action = run["scope"], p["action"]
    target = row["target"] if action == "decrease_bid" else None
    cid = row["campaign_id"]
    basis = {
        **row["basis"],
        "family": row["family"],
        "start": row["start_date"],
        "end": row["end_date"],
        "run": run["id"],
        "target_acos": row["target_acos"],
        "lag": scope["excluded_days"],
        "metric": {k: (target or row)[k] for k in ("orders", "spend", "sales", "clicks")},
    }
    if "trend" in row:
        basis.update(trend=row["trend"], target_source=row["target_source"])
    f = basis["family"]
    reason = (
        f"{row['store_name']} · {basis['start']} 至 {basis['end']} · 父体 {f['parent']} "
        f"订单预估毛利 {f['profit']:.2f} {f['currency']}，投放币种 {row['currency']}。{p['rationale']}"
    )
    intent = {
        "sid": row["sid"],
        "profile_id": row["profile_id"],
        "campaign_id": cid,
        "target_id": cid,
        "target_name": p["campaign_name"],
        "op_type": "campaign_budget",
        "op_label": "活动预算或状态",
        "change": p["proposed"],
        "before": p["current"],
        "change_pct": p["change_pct"],
        "rationale": reason,
        "specialist": basis,
    }
    if target:
        intent.update(
            op_type="target_bid",
            op_label="商品定向竞价",
            target_id=target["target_id"],
            target_name=f"{p['campaign_name']} · 定向 {target['target_id']}",
            ad_group_id=target["ad_group_id"],
            before={"bid": target["bid"], "state": "enabled"},
        )
    return intent


def diagnostic_tables(cards: list, items: list, diagnostic_only: bool) -> list:
    from app.services.auto_reports import model

    def fmt(val):
        return "待核" if val is None else f"{val:,.2f}"

    risks, causes, keywords, gaps = [], [], [], []
    watch = []
    for card in cards:
        for r in card.get("risks", []):
            p, ctx = r["pnl"], r.get("context", {})
            pref = [card["name"], r["parent"], r["currency"]]
            target = f'{r["source"]} {r["target"]:.2%}' if r.get("target") else "待设置"
            weekly = f'{r["losses"]}/{r["valid"]}' if r["valid"] else "待核"
            evidence = [r["tier"], *pref, fmt(p["7"]), fmt(p["14"]), fmt(p["30"]), weekly,
                        fmt(r.get("weekly_downside")), target]
            if r["tier"] == "反复跟踪":
                watch.append(evidence)
            else:
                risks.append((-(r.get("weekly_downside") or 0), p["7"] or 0, evidence))
            causes.append([*pref, *[fmt(ctx.get(k)) for k in ("unit_price", "returns", "promotion", "available", "ad_sales")]])
            if diagnostic_only and not card.get("portfolio") and r["tier"] in ("优先复核", "当周亏损"):
                text = "多周亏损，先核查成本和低效投放。" if r["tier"] == "优先复核" else "核对归因、促销、退款及库存，暂不扩大到整个活动。"
                items.append(model.item(model.key_of("profit-watch", card["sid"], r["parent"]),
                    f'{card["name"]} · {r["tier"]} · {r["parent"]}',
                    why=text, level="mid", sort=r.get("weekly_downside") or 0,
                    facts=[("7 天毛利", fmt(p["7"]) + " " + r["currency"]), ("14 天", fmt(p["14"])),
                           ("30 天", fmt(p["30"])), ("亏损周 / 可比周", weekly), ("目标 ACOS", target)]))
        for kw in card.get("keywords", []):
            keywords.append([card["name"], kw["campaign"], kw["group"], kw["keyword"], card["currency"],
                             fmt(kw["spend"]), fmt(kw["sales"]), str(kw["clicks"]), str(kw["orders"])])
        if card.get("history_gaps"):
            gaps.append([card["name"], "；".join(card["history_gaps"])])
        if card.get("keyword_gap"):
            gaps.append([card["name"], "关键词数据未核齐，相关活动不整体调整"])
    columns = ["分级", "店铺", "父 ASIN", "币种", "7 天毛利", "14 天毛利", "30 天毛利", "亏损周 / 可比周", "周均亏损额", "目标 ACOS"]
    specs = [
        ("父体趋势与复核顺序", columns, [entry for _, _, entry in sorted(risks)]),
        ("反复跟踪 · 仅观察", columns, watch),
        ("近 7 天经营线索", ["店铺", "父 ASIN", "币种", "成交均价", "退款量", "促销折扣", "期末可售", "广告归因销售"], causes),
        ("手动投放关键词复核", ["店铺", "活动 ID", "广告组 ID", "关键词 ID", "币种", "花费", "归因销售", "点击", "订单"], keywords),
        ("数据缺口", ["店铺", "待核原因"], gaps),
    ]
    return [{"title": t, "columns": cols, "rows": rows} for t, cols, rows in specs if rows]


def report(run: dict, muted: dict, *, freeze=False) -> dict:
    from app.services.auto_reports import model

    scope = run["scope"]
    cards, reviews = scope["stores"], scope.get("followups", [])
    rows = {(r["sid"], r["campaign_id"]): r for r in run.get("metrics") or []}
    labels = {
        "increase_budget": "增加日预算",
        "decrease_budget": "降低日预算",
        "pause": "暂停活动",
        "enable": "启用活动",
        "decrease_bid": "降低定向竞价",
    }
    items = []
    for p in run.get("proposals") or []:
        action = p["action"]
        if action not in labels:
            continue
        row = rows[p["sid"], p["campaign_id"]]
        ccy, f = row["currency"], row.get("family")
        t = row.get("target") if action == "decrease_bid" else None
        metric = t or row
        flag = p.get("guardrail_flag") or decision(row, action)
        if t:
            delta = f"{t['bid']} → {t['new_bid']} {ccy}"
        elif "daily_budget" in p["proposed"]:
            delta = f"{row['daily_budget']} → {p['proposed']['daily_budget']} {ccy}"
        else:
            delta = "投放中 → 暂停" if action == "pause" else "暂停 → 投放中"
        reason = [flag or f"{labels[action]} {delta}", p["rationale"]]
        if row.get("target_source"):
            reason.insert(1, f'{row["target_source"]}目标 ACOS {row["target_acos"]:.2%}')
        if p.get("expected_impact") and not flag:
            reason.append(p["expected_impact"])
        tag = f"{t['ad_group_id']} / {t['target_id']}" if t else None
        facts = [
            ("活动 ID", row["campaign_id"]),
            ("广告组 / 定向", tag),
            ("父 ASIN", f["parent"] if f else "待核实"),
            ("父体预估毛利", model.money(f["profit"], f["currency"]) if f else "待核实"),
            ("广告费", model.money(metric["spend"], ccy)),
            ("归因销售", model.money(metric["sales"], ccy)),
            ("点击 / 订单", f"{metric['clicks']} / {metric['orders']}"),
            ("ACOS", f"{metric['spend'] / metric['sales']:.2%}" if metric["sales"] else "无归因销售"),
        ]
        items.append(
            model.item(
                model.key_of("lx", row["sid"], row["campaign_id"], action),
                f"{row['store_name']} · {'仅观察' if flag else labels[action]} · {p['campaign_name']}",
                level="low" if flag else "high" if f["profit"] < 0 else "mid", sort=1 if not flag else 0,
                why=" · ".join(filter(None, reason)),
                facts=facts,
                actions=[] if flag else [model.ticket("建单复核", _ticket(run, row, p))],
            )
        )
    diagnostic_only = bool(scope.get("diagnostic_only"))
    diagnostics = diagnostic_tables(cards, items, diagnostic_only)
    coverage, losses, outcomes = [], [], []
    for card in cards:
        ccy = card["currency"]
        bi_only = not card.get("sp_scanned", not diagnostic_only)
        coverage.append(
            [
                card["name"],
                f"{card['start']} 至 {card['end']}",
                "未扫描" if bi_only else str(card["scanned"]),
                "—" if bi_only else str(card["active"]),
                "—" if bi_only else str(card["mapped"]),
                "—" if bi_only else model.money(card["spend"], ccy),
                card.get("gap") or ("只读经营分析" if bi_only else "")
                or (
                    "无花费"
                    if not card["active"]
                    else "部分活动无法唯一匹配"
                    if card["active"] != card["mapped"]
                    else "已核对"
                ),
            ]
        )
        for f in card["losses"]:
            losses.append(
                [
                    card["name"],
                    f["parent"],
                    f["currency"],
                    model.money(f["amount"]),
                    model.big(f["units"]),
                    model.money(f["ads"]),
                    model.money(f["profit"]),
                ]
            )
    for skipped in scope.get("skipped", []):
        coverage.append([skipped["name"], "—", "—", "—", "—", "—", skipped["reason"]])
    for check in reviews:
        before, after = check["before"], check.get("after")

        def compare(k):
            return f"{before[k]:g} → {after[k]:g}" if after else "待复查"

        outcomes.append(
            [
                check["store"],
                check["ticket"],
                check["parent"],
                f"{check['start']} 至 {check['end']}",
                compare("units"),
                f"{compare('profit')} {check['currency']}",
                check["note"],
            ]
        )
    tables = [
        {
            "title": "店铺覆盖",
            "columns": ["店铺", "当地业务日", "SP 活动", "有花费", "匹配父体", "SP 花费", "核对结果"],
            "rows": coverage,
        },
        {
            "title": "亏损父体",
            "columns": ["店铺", "父 ASIN", "币种", "销售额", "销量", "广告费", "预估毛利"],
            "rows": losses,
        },
        {
            "title": "执行后复盘",
            "columns": ["店铺", "工单", "父 ASIN", "观察期", "销量", "预估毛利", "状态"],
            "rows": outcomes,
        },
    ]
    tables.extend(diagnostics)
    tables.extend(goods.tables(cards, items))
    sp_checked = any(c.get("sp_scanned", not diagnostic_only) for c in cards)
    trial = scope.get("trial")
    if scope.get("decisions"):
        tables.append({"title": "专员工单近况 · 本次运行时", "columns": ["店铺", "父 ASIN", "活动 ID", "工单", "状态", "更新日 UTC"],
                       "rows": scope["decisions"]})
    count = sum(bool(it["actions"]) for it in items)
    skipped = bool(scope.get("skipped")) or any(
        c.get("gap") or c["active"] > c["mapped"] or c.get("portfolio", {}).get("prior_gap")
        or c.get("portfolio", {}).get("revision_gap") for c in cards
    )
    headline = f"{count} 项可建单复核，{len(losses)} 个亏损父体"
    watch_count = sum(r["tier"] == "反复跟踪" for c in cards for r in c.get("risks", []))
    if diagnostic_only:
        headline = f"只读诊断 · {len(items)} 项需复核，未生成调整建议"
        if any(c.get("history_gaps") for c in cards):
            headline += "，历史窗口不全"
            skipped = True
    if watch_count:
        headline += f"，另跟踪 {watch_count} 个父体"
    if skipped:
        headline += "，部分依据待核实"
    if not cards:
        skipped = True
        headline = run["summary"] or "未取得可分析店铺"
    notes = [
        f"每店按当地日期分析 {scope['days']} 天，剔除最近 {scope['excluded_days']} 天，归因和费用可能回补。",
        "父体销售额、订单预估毛利及广告费使用经营分析折算币种。SP 活动和定向按站点本币展示，不将父体亏损直接归因于广告。",
        ("只读研判仅使用核验后的数据，未生成工单。模型调用和查证情况见经营简报。" if trial and scope.get("research") else
         "仅试用，按唯一匹配的 SP 活动合计计算 ACOS，未调用模型或生成工单。" if trial and sp_checked else
         "仅试用，未扫描 SP 或调用模型。" if trial else
         "目标或调整幅度待核，仅使用经营分析检查风险，未扫描 SP 或调用模型。" if diagnostic_only else
         "先扫描 SP 活动，按店轮流选取候选。未匹配或多父体活动不建单。"),
        "以最近 7 天判断当周盈亏，近四周至少两周亏损且 14 或 30 天仍亏时加注复发。只计有广告费且变体可比的周。",
        "复核按近四周亏损额合计除以可比周数排序，盈利周计零。反复跟踪单列，不计入当周预警。",
        "商品按同店同父体与前一等长期间比较。期末可售不代表当前库存，加回广告费只用于排查，不能当作可节约金额。" if any(c.get("portfolio") for c in cards) else "",
        "均价按销售额与销量计算。经营线索只供核对，不能用总销量减广告归因量推算自然销量。",
        "复盘比较建议基线与执行回执次日起的等长完整窗口，需同时考虑促销、改价与断货。" if reviews else "",
    ]
    rep = model.report(
        "act" if items else "nodata" if skipped or (not rows and not diagnostic_only) else "ok",
        headline,
        items=items,
        body=run["summary"],
        notes=notes,
        tables=tables,
        stats=[
            ("扫描活动", "未扫描" if not sp_checked else sum(c["scanned"] for c in cards)),
            ("有花费", "—" if not sp_checked else sum(c["active"] for c in cards)),
            ("匹配父体", "—" if not sp_checked else sum(c["mapped"] for c in cards)),
            ("广告调价候选" if trial else "AI 研判", f"{len(rows)} / {scope['eligible']}"),
            ("通用目标", f"{scope['target_acos']:.2%}" if scope.get("target_acos") else "未设置"),
            ("可建单", count),
        ],
    )
    rep = model.finish(rep, None, muted, limit=max(30, len(items)))
    if trial and diagnostic_only and not count:
        from app.services import lingxing_brief
        brief = rep["brief"] = lingxing_brief.build(scope, rep["items"], freeze=freeze, muted=muted)
        if scope.get("research"):
            from app.services import lingxing_research
            lingxing_research.attach(scope, brief)
        n = len(brief["decisions"])
        available = any(c.get("portfolio") and c.get("owner") for c in cards)
        rep["verdict"] = "act" if n else "ok" if available else "nodata"
        head = f"{n} 项待决策" if n else "已核实事项无需操作" if available else "经营数据待核"
        rep["headline"] = f'{head}，跟进 {len(brief["tracking"])} 项，已排查 {len(brief["archived"])} 项'
        if brief.get("cadence"):
            label = {"daily": "每日巡检", "weekly": "每周复盘", "manual": "手动复核"}[brief["cadence"]]
            rep["headline"] = f'{label} · {n} 项待决策，{len(brief["highlights"])} 项优先跟进' if available else f"{label} · 经营数据待核"
        if brief["gaps"]:
            rep["headline"] += "，部分数据待核实"
    return rep
