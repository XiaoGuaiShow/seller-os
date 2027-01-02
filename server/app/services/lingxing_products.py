"""商品盈利、库存、增长和售后。只解释已核实的 BI 窗口，不分摊广告归因。"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from app.services import lingxing_advice as advice
from app.services.auto_reports import model as m


COST = "先核退款与成本"
HALO = "核对变体引流"
AD = "复核低效投放"
UNCERTAIN = "核对盈亏边界"


def classify(profit: float, ads: float, parent_profit: float) -> str:
    if profit >= 0:
        return ""
    if Decimal(str(profit)) + Decimal(str(ads)) <= 0:
        return COST
    if parent_profit > 0:
        return HALO
    return AD if parent_profit < 0 else UNCERTAIN


def details(conn, sid: int, start: date, end: date, *, families=None) -> dict:
    """外层先在同一快照核对日历、金额、行数与归属。ASIN 期末库存不能跨日累加。"""
    rows = conn.execute(
        "SELECT asin,parent_asin,COUNT(*) AS days, SUM(volume) AS units, SUM(amount) AS amount, "
        "SUM(predict_gross_profit) AS profit, SUM(spend) AS ads, "
        "CASE WHEN COUNT(return_count)=COUNT(*) THEN SUM(return_count) END AS refunds, "
        "CASE WHEN COUNT(return_goods_count)=COUNT(*) THEN SUM(return_goods_count) END AS returns_n, "
        "CASE WHEN COUNT(promotion_discount)=COUNT(*) THEN SUM(promotion_discount) END AS discount, "
        "MAX(CASE WHEN day=? THEN afn_fulfillable_quantity END) AS stock "
        "FROM bi_asin_daily WHERE sid=? AND day BETWEEN ? AND ? GROUP BY parent_asin,asin ORDER BY asin",
        (str(end), sid, str(start), str(end)),
    )
    children = {}
    for r in rows:
        # 换父涉及的所有父体已在同一读事务的经营窗口中排除。禁止按 ASIN 覆盖成其中一条。
        if families is not None and r["parent_asin"] not in families:
            continue
        row = dict(r)
        for k in ("profit", "amount", "ads", "discount"):
            if row[k] is not None:
                row[k] = round(row[k], 2)
        children[row.pop("asin")] = row
    return children


def build(conn, store, start, end, families, cfg, window, profiles) -> dict:
    n = (end - start).days + 1
    sid = store["sid"]
    children = details(conn, sid, start, end, families=families)
    first, last = start - timedelta(days=n), start - timedelta(days=1)
    portfolio = {"children": children, "parents": {}, "previous": f"{first} 至 {last}",
                 "days": n, "floor": cfg.get("lingxing_profit_floor", 0.0)}
    previous, history = {}, {}
    try:
        previous, _ = window(store, first, last)
        history = details(conn, sid, first, last, families=previous)
    except (ValueError, sqlite3.Error) as exc:
        portfolio["prior_gap"] = str(exc) if isinstance(exc, ValueError) else "上期经营数据不可读"
    incomplete = {r["parent_asin"] for part in (children, history) for r in part.values() if r["days"] != n}
    overrides = advice.parent_targets(cfg.get("lingxing_parent_acos", ""))
    common = advice.targets(cfg)["target_acos"]
    for parent, f in families.items():
        old = previous.get(parent)
        comparable = (old and parent not in incomplete and old["members"] == f["members"]
                      and old["currency"] == f["currency"])
        ratio = overrides.get((sid, parent), common)
        source = "父体" if (sid, parent) in overrides else "通用" if common else "待设置"
        portfolio["parents"][parent] = {
            **f, "target": ratio, "source": source, "old": old if comparable else None,
            "margin": f["profit"] / f["amount"] if f["amount"] > 0 else None,
        }
    # 30 天趋势已通过店铺日历、父体和币种校验。销量逐日为零，库存逐日有值且为正。
    slow = conn.execute(
        "SELECT asin FROM bi_asin_daily WHERE sid=? AND day BETWEEN ? AND ? GROUP BY asin "
        "HAVING COUNT(*)=30 AND COUNT(afn_fulfillable_quantity)=30 AND MIN(afn_fulfillable_quantity)>0 "
        "AND MAX(ABS(volume))=0",
        (sid, str(end - timedelta(days=29)), str(end)),
    )
    portfolio["idle"] = [r["asin"] for r in slow if r["asin"] in children
                         and profiles[children[r["asin"]]["parent_asin"]]["pnl"]["30"] is not None]
    for asin, r in children.items():
        f = portfolio["parents"][r["parent_asin"]]
        r["kind"] = classify(r["profit"], r["ads"], f["profit"])
        if f["old"]:
            r["old"] = history[asin]
    return portfolio


def changes(previous: dict, current: dict, run_id: str, start: str, end: str) -> dict:
    """只对同一历史期间同一父体做回填核对。不同期间的自然变化另列。"""
    result = {}
    for parent, old in previous.items():
        new = current.get(parent)
        if not new or new["currency"] != old["currency"] or new["members"] != old["members"]:
            continue
        if new["profit"] != old["profit"]:
            result[parent] = {"run": run_id, "window": f"{start} 至 {end}", "before": old["profit"],
                              "after": new["profit"], "currency": old["currency"]}
    return result


def basis(portfolio: dict, asins) -> dict:
    return {a: {k: v for k, v in portfolio["children"][a].items() if k != "old"} for a in sorted(asins)}


def restriction(row: dict, action: str) -> str:
    f = row["family"]
    evidence = row["basis"]
    if row.get("revised"):
        return "原观察期毛利回填后盈亏方向变化，请先复核"
    if f["profit"] + f["ads"] <= 0 or any(
        child["kind"] == COST for child in evidence.get("variants", {}).values()
    ):
        return "加回广告费仍未盈利，先核退款、售价与成本"
    if action in ("increase_budget", "enable"):
        floor = evidence.get("profit_floor", 0)
        if floor and (f["amount"] <= 0 or f["profit"] / f["amount"] < floor):
            return "父体毛利率未达到下限，暂不扩量"
        for child in evidence.get("variants", {}).values():
            if child["kind"] or child["stock"] is None or child["stock"] <= 0 or child["stock"] < child["units"]:
                return "投放变体亏损、库存不足或待核，暂不扩量"
    return ""


def record_sp(portfolio: dict, row: dict) -> None:
    p = portfolio["parents"][row["family"]["parent"]]
    sp = p.setdefault("sp", {"spend": 0, "sales": 0, "count": 0})
    for k in ("spend", "sales"):
        sp[k] = round(sp[k] + row[k], 2)
    sp["count"] += 1


def fmt(value) -> str:
    return "待核" if value is None else f"{value:,.2f}"


def pct(value) -> str:
    return "待核" if value is None else f"{value:.2%}"


def delta(old, now) -> str:
    return f"{fmt(old)} → {fmt(now)}"


def _signals(r, p, days, floor, idle=False):
    """建议仅供调查。用相同期间的件数做库存对照，不假定补货交期。"""
    pnl, stock, units, old = r["profit"], r["stock"], r["units"], r.get("old")
    facts = [("子体毛利", fmt(pnl)), ("加回广告费", fmt(pnl + r["ads"])), ("父体毛利", fmt(p["profit"]))]
    if r["kind"]:
        guidance = {
            COST: "加回广告费仍未盈利。对照退款明细、优惠、成交价、采购成本与履约费用。",
            HALO: "子体亏损、父体盈利。先查广告实际购买商品与变体转化，不能据此直接停投。",
            AD: "加回广告费后子体为正，父体亏损。核对具体投放及归因期，再决定是否调整。",
            UNCERTAIN: "父体毛利为零。先核实费用是否已回补。",
        }
        if r["kind"] == AD and p["profit"] + p["ads"] <= 0:
            guidance[AD] = "子体加回广告费后转正，但整个父体加回广告费仍未盈利。先核全组成本、退款及价格，暂不调价。"
        yield "商品盈利", r["kind"], guidance[r["kind"]], facts, -pnl
    if stock is not None and stock >= 0 and r["days"] == days:
        evidence = [("期末可售", fmt(stock)), ("本期销量", fmt(units)), ("子体毛利", fmt(pnl))]
        if r.get("shortage") or units > 0 and stock < units and pnl > 0:
            reason = ("近期存在需求，期末无可售库存。核对常态销量与现有供给。" if r.get("shortage")
                      else "期末可售少于本期销量。先核对当前可售与在途，再决定补货或控量。")
            yield ("库存与资金", "核实可售库存", reason,
                   evidence, pnl)
        elif idle and stock > 0:
            yield ("库存与资金", "有库存未动销", "截至期末连续 30 天每日有可售库存、销量为零。先核对库存归属、上架状态、库龄与仓储费。",
                   [("期末可售", fmt(stock)), ("连续有货", "30 天"), ("30 天销量", "0")], stock)
    if not old:
        return
    returns, last = r["returns_n"], old["returns_n"]
    refunds, prev_refunds = r["refunds"], old["refunds"]
    pairs = [(last, returns), (prev_refunds, refunds)]
    increases = [b - a for a, b in pairs if None not in (a, b) and b >= 2 and b > a]
    if increases:
        yield ("质量与售后", "核查售后增加", "退款量与退货量分别核对，不相加。对照销量、售后原因及批次，不能直接认定为质量问题。",
               [("退款量", delta(prev_refunds, refunds)), ("退货量", delta(last, returns)),
                ("销量", delta(old["units"], units))], max(increases))
    elif (all(None not in (a, b) and b <= a for a, b in pairs)
          and not p.get("hold") and days >= 7 and pnl > old["profit"] > 0 and units > old["units"] > 0
          and r["amount"] > old["amount"] > 0 and p["profit"] > p["old"]["profit"] > 0
          and stock is not None and stock >= units and p["margin"] is not None
          and p["margin"] >= floor):
        yield ("商品增长", "核实增长能否持续", "销量、销售额和毛利同步增长。对照优惠与成交价，先确认增长能否持续，再考虑小范围验证。",
               [("销量", delta(old["units"], units)), ("子体毛利", delta(old["profit"], pnl)),
                ("期末可售", fmt(stock))], pnl - old["profit"])


def restock_priority(card, asin):
    """只比较查证状态和销量，不用跨店金额判断缺货优先级。"""
    snap = card.get("inquiry", {}).get("stock", {}).get(asin, {})
    empty = snap.get("identity") is True and all(
        snap.get(k) == 0 for k in ("available", "total", "share", "shipped", "receiving", "working")
    )
    recent = card["portfolio"]["children"][asin]["units"]
    long = card.get("restock_history", {}).get(asin, {}).get("90", {}).get("units")
    return empty, recent, long if long is not None else -1


def _card_items(card, items, idle):
    port = card["portfolio"]
    groups = defaultdict(list)
    priority = {r["parent"] for r in card.get("risks", []) if r["tier"] == "优先复核"}
    for asin, r in port["children"].items():
        parent = r["parent_asin"]
        p = port["parents"][parent]
        for group, title, text, facts, weight in _signals(r, p, port["days"], port["floor"], asin in idle):
            groups[parent, group, title].append((weight, asin, text, facts))
    for parent, p in port["parents"].items():
        # 即使前一等长期间缺失，日巡仍可依据同归属滚动快照追查退款与库存突变。
        for asin, event in card.get("rolling_changes", {}).get(parent, {}).get("signals", []):
            row = port["children"][asin]
            group = "质量与售后" if event == "refund" else "库存与资金"
            if any(key[:2] == (parent, group) and any(entry[1] == asin for entry in values)
                   for key, values in groups.items()):
                continue
            title = "滚动期退款增加" if event == "refund" else "期末可售降至零"
            groups[parent, group, title].append((
                row["refunds"] if event == "refund" else row["units"], asin,
                "与上次可比快照核对，滚动窗口可能重叠。先查原始明细。", [("上次截至", card["comparison_end"])]))
        revision = port.get("changes", {}).get(parent)
        if revision and (revision["before"] < 0) != (revision["after"] < 0):
            groups[parent, "数据复核", "历史盈亏方向变化"].append((
                0, "父体汇总", "同一期间毛利已回填。请重核旧判断，差额不能计作执行收益。",
                [("原观察期", revision["window"]), ("毛利回填", delta(revision["before"], revision["after"])),
                 ("原报告", revision["run"])]))
        if (port["floor"] and p["margin"] is not None and 0 <= p["margin"] < port["floor"]):
            groups[parent, "商品盈利", "毛利率低于下限"].append((
                0, "父体汇总", "按父体预估毛利除以销售额计算。核对价格、折扣与成本，暂不扩大投放。",
                [("毛利率", pct(p["margin"])), ("设定下限", pct(port["floor"])), ("父体毛利", fmt(p["profit"]))]))
    for (parent, group, title), entries in groups.items():
        if len(entries) > 1 and card.get("restock_ranking") == 2 and (group, title) == ("库存与资金", "核实可售库存"):
            weight, asin, text, facts = max(entries, key=lambda e: (restock_priority(card, e[1]), e[0], e[1]))
            text += " 优先核查已确认缺货的变体，再比较本期和近 90 天销量。"
        else:
            weight, asin, text, facts = max(entries)
        currency = port["parents"][parent]["currency"]
        urgent = group == "数据复核" or (parent in priority and group == "商品盈利" and title != HALO)
        if urgent and group == "商品盈利":
            text = "父体多周亏损。" + text
        if len(entries) > 1:
            text += f" 同一父体共 {len(entries)} 个变体符合，其他见明细。"
        if group in ("商品增长", "质量与售后"):
            text += " 对比期 " + port["previous"] + "。"
        items.append(m.item(
            m.key_of("product", card["sid"], parent, asin, title),
            f'{card["name"]} · {title} · {parent if asin == "父体汇总" else asin}',
            group=group, level="high" if urgent else "low" if group == "商品增长" else "mid", why=text,
            facts=[("店铺 SID", str(card["sid"])), ("父 ASIN", parent), ("ASIN", asin),
                   ("观察期", f'{card["start"]} 至 {card["end"]}'), ("毛利币种", currency), *facts],
            # 同组内先看金额较大的亏损。已可建单的活动与回填复核排在同级最前。
            sort=1 if group == "数据复核" else weight / (1 + weight) if group == "商品盈利" else 0,
        ))


def tables(cards, items):
    parents, children, revisions, coverage = [], [], [], []
    # 同一卖家分组内的跨站同数只提示核实，不能相加，也不能假设一定共享库存。
    quantities = defaultdict(set)
    for card in cards:
        for asin, r in card.get("portfolio", {}).get("children", {}).items():
            if r["stock"] and card.get("group_key"):
                quantities[card["group_key"], card["end"], asin, r["stock"]].add(card["sid"])
    for card in cards:
        port = card.get("portfolio")
        if not port:
            continue
        shared = {a for a, r in port["children"].items() if r["stock"]
                  and len(quantities[card.get("group_key"), card["end"], a, r["stock"]]) > 1}
        idle = set(port.get("idle", [])) - shared
        _card_items(card, items, idle)
        prefix = [card["name"], str(card["sid"])]
        comparable = sum(bool(p["old"]) for p in port["parents"].values())
        coverage.append([*prefix, port["previous"], f'{comparable} / {len(port["parents"])}',
                         port.get("prior_gap") or port.get("revision_gap") or ("部分变体或天数不同" if comparable < len(port["parents"]) else "已核对"),
                         pct(port["floor"]) if port["floor"] else "未设"])
        for parent, p in port["parents"].items():
            sp = p.get("sp")
            actual = pct(sp["spend"] / sp["sales"]) if sp and sp["sales"] > 0 else ("无归因销售" if sp else "未匹配" if card.get("sp_scanned") else "未扫描")
            parents.append([*prefix, parent, p["currency"], fmt(p["amount"]), fmt(p["profit"]),
                            fmt((p["old"] or {}).get("profit")), pct(p["margin"]),
                            f'{p["source"]} {pct(p["target"])}' if p["target"] else "未设置",
                            actual, str(sp["count"]) if sp else "—", card["currency"],
                            fmt(sp["spend"] if sp else None), fmt(sp["sales"] if sp else None)])
        for asin, r in port["children"].items():
            p = port["parents"][r["parent_asin"]]
            signals = [x[1] for x in _signals(r, p, port["days"], port["floor"], asin in idle)]
            if asin in shared:
                signals.append("跨站可售数相同，核对库存归属")
            children.append([*prefix, r["parent_asin"], asin, p["currency"], fmt(r["profit"]),
                             fmt(r["ads"]), fmt(r["profit"] + r["ads"]), fmt(p["profit"]),
                             fmt(r["units"]), fmt(r["stock"]), fmt(r["returns_n"]),
                             fmt((r.get("old") or {}).get("returns_n")), fmt(r["refunds"]),
                             fmt((r.get("old") or {}).get("refunds")), fmt(r["discount"]),
                             "、".join(signals) or "—"])
        for parent, r in port.get("changes", {}).items():
            revisions.append([*prefix, parent, r["run"], r["window"], r["currency"], fmt(r["before"]), fmt(r["after"])])
    columns = ["店铺", "SID", "父 ASIN"]
    return [{"title": title, "columns": names, "rows": rows} for title, names, rows in [
        ("父体盈利与目标", [*columns, "毛利币种", "销售额", "本期毛利", "上期毛利", "毛利率", "目标 ACOS",
                      "匹配 SP 的 ACOS", "活动数", "广告币种", "SP 花费", "SP 归因销售"], parents),
        ("商品经营明细", [*columns, "ASIN", "币种", "毛利", "广告费", "加回广告费", "父体毛利", "销量",
                     "期末可售", "本期退货", "上期退货", "本期退款量", "上期退款量", "优惠", "复核方向"], children),
        ("同一期间毛利回填", [*columns, "原报告", "原观察期", "币种", "原毛利", "重读毛利"], revisions),
        ("相邻等长期间", ["店铺", "SID", "上期", "可比父体", "核对结果", "毛利率下限"], coverage),
    ] if rows]
