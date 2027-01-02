"""缺货跟进。销售、库存和历史成本分开取证，不产生采购参数或外部动作。"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from app.services import inventory_data as inv, lingxing_data, lingxing_service, lingxing_lines, lingxing_products
from app.services.bi import warehouse

log = logging.getLogger(__name__)
NORMAL, SMALL, WAIT, STOP, UNKNOWN = "正常补货", "小批量补货", "暂缓补货", "停止补货", "证据不足，继续调查"
_WINDOWS = (7, 30, 60, 90)
_BJ = timezone(timedelta(hours=8))


def _window(rows):
    totals = {}
    for column in ("volume", "amount", "predict_gross_profit", "spend"):
        values = [Decimal(str(r[column])) for r in rows]
        if any(not n.is_finite() or column == "volume" and (n < 0 or n != int(n)) for n in values):
            raise ValueError
        totals[column] = sum(values)
    stock = [inv._quantity(r["afn_fulfillable_quantity"]) for r in rows]
    normal = [r for r, n in zip(rows, stock) if n and r["promotion_discount"] == 0 and r["promotion_amount"] == 0]
    units, sales, profit, ads = totals.values()
    return {
        "units": int(units),
        "sales": float(sales),
        "profit": float(profit),
        "ads": float(ads),
        "days": len(normal),
        "regular": int(sum(r["volume"] for r in normal)),
        "zero": stock.count(0),
        "missing": stock.count(None),
    }


def history(card):
    """仅在已核验的同步主体上下文内调用。每段独立核对，缺数不可当零。"""
    port = card.get("portfolio")
    if not port or not card.get("owner"):
        return
    end = date.fromisoformat(card["end"])
    args = card["sid"], str(end - timedelta(days=89)), str(end)
    history = card["restock_history"] = {}
    try:
        with warehouse.snapshot(), warehouse.connect() as db:
            days = {
                r["day"]: r
                for r in db.execute(
                    """SELECT day,currency,status,rows FROM bi_sync_days WHERE sid=? AND day BETWEEN ? AND ?""", args
                )
            }
            counts = defaultdict(int)
            by_asin = defaultdict(list)
            for r in db.execute(
                """SELECT day,asin,parent_asin,currency,volume,amount,predict_gross_profit,gross_profit,spend,
                    promotion_discount,promotion_amount,afn_fulfillable_quantity FROM bi_asin_daily
                    WHERE sid=? AND day BETWEEN ? AND ? ORDER BY day DESC""",
                args,
            ):
                counts[r["day"]] += 1
                by_asin[r["asin"]].append(r)
    except sqlite3.Error:
        return
    # 排序会改变代表子体及其跟进 ID，旧快照回放必须保留原选择。
    card["restock_ranking"] = 2
    card["_line_periods"] = lingxing_lines.history(card, days, counts, by_asin)
    for asin, child in port["children"].items():
        if child["stock"] is None or not (0 <= child["stock"] < child["units"] or child["stock"] == 0):
            continue
        rows = by_asin[asin]
        parent = child["parent_asin"]
        currency = port["parents"][parent]["currency"]
        windows = {}
        for n in _WINDOWS:
            if len(rows) < n:
                break
            valid = True
            for i, r in enumerate(rows[:n]):
                day = r["day"]
                d = days.get(day)
                if (
                    day != str(end - timedelta(days=i))
                    or not d
                    or d["status"] != "ok"
                    or d["rows"] != counts[day]
                    or d["currency"] != currency
                    or r["currency"] != currency
                    or r["parent_asin"] != parent
                ):
                    valid = False
                    break
            if not valid:
                break
            try:
                windows[str(n)] = _window(rows[:n])
            except (InvalidOperation, ValueError, TypeError, OverflowError):
                break
        if child["units"] > 0 or any(w["units"] > 0 for w in windows.values()):
            history[asin] = windows
            # 缺货持续整周或近期亏损仍须跟进，不能随本周销量归零而消失。
            if child["stock"] == 0:
                child["shortage"] = True


def _money(value):
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError
    return number


def _purchase(rows, card, stock):
    """仅用同一销售链接有实际入库证据的采购行。草稿、作废及未下单的数量不当作确定在途。"""
    prices, products = [], set()
    pending = unplaced = 0
    for order in rows:
        seen = set()
        for item in order["item_list"]:
            if str(item.get("sid")) not in (str(card["sid"]), "0") or item.get("sku") != stock["sku"]:
                continue
            if inv._quantity(item["is_delete"]) == 1:
                continue
            if (
                inv._quantity(item["is_delete"]) != 0
                or not inv._quantity(item.get("product_id"))
                or item.get("fnsku") != stock["fnsku"]
                or item.get("msku") != [stock["msku"]]
                or str(item["sid"]) != str(card["sid"])
            ):
                raise ValueError
            if item["product_id"] in seen:
                raise ValueError
            seen.add(item["product_id"])
            products.add(item["product_id"])
            if not order.get("order_time"):
                unplaced += 1
                continue
            placed = datetime.fromisoformat(order["order_time"])
            if str(order["status"]) == "-1":
                continue
            if str(order["status"]) == "2":
                qty = inv._quantity(item.get("quantity_receive"))
                if qty is None:
                    raise ValueError
                pending += qty
            if inv._quantity(item.get("quantity_entry")):
                price = _money(item["price"])
                if price <= 0 or not re.fullmatch("[A-Z]{3}", order["purchase_currency"]):
                    raise ValueError
                prices.append((placed, price, order["purchase_currency"]))
    if len(products) > 1:
        raise ValueError
    result = {"pending": pending, "unplaced": unplaced}
    if prices:
        latest = max(r[0] for r in prices)
        recent = {r[1:] for r in prices if r[0] == latest}
        if len(recent) == 1:
            price, currency = recent.pop()
            result.update(price=str(price), currency=currency, date=str(latest.date()))
    return result


def _pool(rows, card, asin, stock, awd=False):
    matches = [
        r
        for r in rows
        if r["sku"] == stock["sku"]
        and r["sid"] in (0, card["sid"])
        or awd
        and r["sid"] == card["sid"]
        and r["asin"] == asin
    ]
    if not matches:
        return None
    if len({r["product"] for r in matches}) != 1 or any(
        r["sid"] != card["sid"]
        or r["fnsku"] != stock["fnsku"]
        or awd
        and (r["asin"] != asin or r["msku"] != stock["msku"] or r["sku"] != stock["sku"])
        for r in matches
    ):
        raise ValueError
    keys = ("available", "inbound", "to_fba") if awd else ("available", "transfer", "pending")
    if any(r[k] is None for k in keys for r in matches):
        raise ValueError
    return {k: sum(r[k] for r in matches) for k in keys}


async def _costs(card, guard):
    """沿用店铺洞察的 ASIN 结算报表分页。历史费用保留原币、原符号与期间。"""
    end = date.fromisoformat(card["end"])
    start = str(end - timedelta(days=6))
    items = {}
    total = None
    for _ in range(10):
        guard()
        payload = await lingxing_service.call_openapi_read(
            lingxing_data.READ_DATASETS["asin_profit"]["route"],
            {"sids": [card["sid"]], "startDate": start, "endDate": str(end), "length": 200, "offset": len(items)},
            caller="profit_brief",
        )
        if (
            str(payload.get("code")) != "0"
            or payload.get("error_details")
            or payload.get("success") is False
            or payload.get("_account_errors")
        ):
            raise ValueError
        data = payload["data"]
        page = data["records"]
        n = inv._quantity(data["total"])
        if (
            n is None
            or total not in (None, n)
            or not isinstance(page, list)
            or len(page) != min(200, n - len(items))
            or "offset" in data
            and inv._quantity(data["offset"]) != len(items)
        ):
            raise ValueError
        total = n
        for r in page:
            if (
                str(r["sid"]) != str(card["sid"])
                or r["currencyCode"] != card["currency"]
                or not r["asin"]
                or r["asin"] in items
                or not start <= r["dataDate"] <= str(end)
                or r.get("startDate", start) != start
                or r.get("endDate", str(end)) != str(end)
            ):
                raise ValueError
            items[r["asin"]] = r
        if len(items) == total:
            return items
    raise ValueError


def _facts(card, case, data):
    asin = case["asin"]
    stock = card["inquiry"]["stock"][asin]
    facts = {}
    for name in ("local", "overseas", "awd", "orders", "costs"):
        if name not in data:
            continue
        try:
            if name == "orders":
                facts[name] = _purchase(data[name], card, stock)
            elif name == "costs":
                row = data[name][asin]
                facts[name] = {
                    "purchase": str(_money(row["cgPrice"])),
                    "transport": str(_money(row["cgTransportCosts"])),
                    "currency": row["currencyCode"],
                }
            else:
                facts[name] = _pool(data[name], card, asin, stock, name == "awd")
        except (ValueError, KeyError, InvalidOperation, TypeError, AttributeError):
            continue
    return facts


async def supplement(scope, brief, guard, muted):
    """同轮最多三个重点缺货商品。原始订单只留在内存中，按核实的店铺和货号提取摘要。"""
    cards = {c["sid"]: c for c in scope["stores"]}
    targets = []
    candidates = [case for case in brief["tracking"] if case.get("restock")]
    if scope.get("cadence"):
        # 经营风险排序不能挤占最有需求的缺货款的供给查证名额。
        candidates.sort(key=lambda case: lingxing_products.restock_priority(cards[case["sid"]], case["asin"]), reverse=True)
    for case in candidates:
        if not case.get("restock") or any(i in muted for i in case["item_ids"]):
            continue
        card = cards[case["sid"]]
        snap = card["inquiry"]["stock"].get(case["asin"], {})
        if snap.get("identity") and not any(snap[k] for k in ("available", "total", "share", "shipped", "receiving")):
            targets.append((card, case))
        if len(targets) == 3:
            break
    if not targets:
        return
    catalog = {str(card["sid"]) for card, _ in targets}

    async def pooled(kind):
        names = await inv._directory(kind)
        guard()
        return await (inv._awd(catalog, names) if kind == 6 else inv._inventory(catalog, kind, names))

    shared = {}
    for name, loader in [
        ("orders", lambda: inv.purchase_rows(datetime.now(_BJ).date())),
        ("local", lambda: pooled(1)),
        ("overseas", lambda: pooled(3)),
        ("awd", lambda: pooled(6)),
    ]:
        guard()
        try:
            shared[name] = await asyncio.wait_for(loader(), 22)
        except Exception as exc:
            log.warning("restock %s unavailable (%s)", name, type(exc).__name__)
    reports = {}
    for card, case in targets:
        guard()
        if card["sid"] not in reports:
            try:
                reports[card["sid"]] = await asyncio.wait_for(_costs(card, guard), 16)
            except Exception as exc:
                reports[card["sid"]] = {}
                log.warning("restock costs unavailable (%s)", type(exc).__name__)
        guard()
        card.setdefault("supply", {})[case["asin"]] = _facts(card, case, {**shared, "costs": reports[card["sid"]]})


def _direction(card, asin, windows, stock, facts):
    child = card["portfolio"]["children"][asin]
    parent = card["portfolio"]["parents"][child["parent_asin"]]
    short, long = windows.get("30"), windows.get("90")
    if (
        not stock.get("identity")
        or stock.get("gap")
        or stock.get("working") is None
        or stock.get("share")
        or stock.get("total") != stock.get("available")
    ):
        return UNKNOWN, "商品身份、共享库存或可售口径未核齐，不能按单店重复备货。"
    if stock["shipped"] or stock["receiving"] or stock.get("working"):
        return WAIT, "已有在途、接收中或待发运的货物，先核实同批货物的入仓进度。"
    if stock["available"] and stock["available"] >= child["units"]:
        return WAIT, "最新可售量已覆盖观察期销量，暂不追加。"
    if facts.get("orders", {}).get("pending") or any(
        any((facts.get(k) or {}).values()) for k in ("local", "overseas", "awd")
    ):
        return WAIT, "查到仓内供给或在途线索，先核可用批次，不重复采购。"
    if (
        not long
        or not short
        or not long["days"]
        or parent.get("hold")
        or card["portfolio"].get("revision_gap")
        or any(str(n) not in windows for n in _WINDOWS)
        or card.get("gap")
        or child.get("refunds") is None
        or child.get("returns_n") is None
        or (child.get("refunds") or child.get("returns_n"))
        and not card["inquiry"]["after"].get(asin, {}).get("orders", 0)
    ):
        return UNKNOWN, "历史窗口、有效需求或利润回填不完整，保留缺货跟进。"
    if not long["units"] or long["sales"] <= 0:
        return UNKNOWN, "没有可比销量或销售额，无法判断补货回报。"
    unit = long["profit"] / long["units"]
    margin = long["profit"] / long["sales"]
    currency = parent["currency"]
    basis = f"近 90 天售 {long['units']} 件，预估毛利率 {margin:.2%}，平均每件 {unit:.2f} {currency}。近 30 天预估毛利 {short['profit']:.2f} {currency}。"
    if all(windows[k]["profit"] < 0 for k in ("30", "60", "90")) and long["profit"] + long["ads"] <= 0:
        return STOP, basis + "多期亏损，单独加回广告费仍未扭亏，建议停止新增备货并复核成本。"
    if long["profit"] <= 0 or not long["regular"]:
        return WAIT, basis + "当前未证明长期回报和常态需求能支持新增备货。"
    if not facts or "orders" not in facts or any(k not in facts for k in ("local", "overseas", "awd")):
        return UNKNOWN, basis + "需先核齐仓库和采购，避免重复制订补货计划。"
    if (
        all(windows[k]["profit"] > 0 for k in ("7", "30", "60", "90"))
        and short["regular"]
        and not facts["orders"]["unplaced"]
        and facts["orders"].get("price")
        and "costs" in facts
        and not long["missing"]
        and facts["local"] is not None
        and not child.get("refunds")
        and not child.get("returns_n")
        and parent["profit"] > 0
        and margin >= card["portfolio"].get("floor", 0)
    ):
        return NORMAL, basis + "各期盈利且有常态需求，可按常规批次评估。"
    return SMALL, basis + "仍有需求，但不宜放大备货风险，优先评估随常规批次少量补入。"


def allowed(verdict):
    if verdict == NORMAL:
        return [NORMAL, SMALL, WAIT, UNKNOWN]
    if verdict in (SMALL, STOP):
        return [verdict, WAIT, UNKNOWN]
    return [verdict] if verdict == UNKNOWN else [WAIT, UNKNOWN]


def evaluate(card, asin, prior):
    windows = card["restock_history"][asin]
    child = card["portfolio"]["children"][asin]
    ccy = card["portfolio"]["parents"][child["parent_asin"]]["currency"]
    stock = card["inquiry"]["stock"].get(asin, {})
    facts = card.get("supply", {}).get(asin, {})
    verdict, why = _direction(card, asin, windows, stock, facts)
    evidence = []
    gaps = []
    sims = []
    for n in _WINDOWS:
        w = windows.get(str(n))
        if w is None:
            gaps.append(f"{n} 天可比数据")
            continue
        daily = (
            f"，{w['days']} 个期末有货且未见促销的业务日均售 {w['regular'] / w['days']:.2f} 件"
            if w["days"]
            else "，无可比日均"
        )
        evidence.append(
            f"截至 {card['end']} 近 {n} 天售 {w['units']} 件，销售额 {w['sales']:.2f}、广告费 {w['ads']:.2f}、预估毛利 {w['profit']:.2f} {ccy}，期末零库存 {w['zero']} 天"
            + daily
        )
    long = windows.get("90")
    if long and long["units"] and long["sales"] > 0:
        sims.append(
            f"若销量、成交价与其他成本不变，近 90 天广告费减少 10% 的模拟毛利为 {long['profit'] + long['ads'] * 0.1:.2f} {ccy}。广告变化会影响销量，此项仅作敏感性测试。"
        )
        sims.append(
            f"若广告费不变、销量和广告前贡献同步下降 10%，其他条件不变，模拟毛利为 {long['profit'] - (long['profit'] + long['ads']) * 0.1:.2f} {ccy}。不能从归因销量反推自然销量。"
        )
        if long["profit"] > 0:
            sims.append(
                f"按过去 90 天每件预估毛利，新增物流或其他成本达到 {long['profit'] / long['units']:.2f} {ccy}/件左右即耗尽毛利，不能据此批准加急。"
            )
        if long["missing"]:
            gaps.append("部分日期库存")
        if long["days"] and long["regular"]:
            daily = Decimal(long["regular"]) / long["days"]
            if stock.get("identity") and not stock.get("share") and stock.get("total") == stock.get("available"):
                sims.append(
                    f"按近 90 天有货非促销日样本，当前 FBA 可售约覆盖 {Decimal(stock['available']) / daily:.1f} 天。期末库存无法证明全天可售。"
                )
            units = (long["regular"] * 7 + long["days"] - 1) // long["days"]
            text = f"若只观察恢复可售后 7 天的需求，约 {units} 件（向上取整，未抵扣供给，不是采购量）"
            order = facts.get("orders", {})
            if order.get("price"):
                text += f"，按历史单价模拟占款 {units * Decimal(order['price']):.2f} {order['currency']}，未含新增运费"
            sims.append(text + "。")
    if not stock.get("identity") or stock.get("share") or stock.get("total") != stock.get("available"):
        gaps.append("同店商品与共享库存归属")
    elif stock:
        evidence.append(
            f"FBA 可售 {stock['available']}、在途 {stock['shipped']}、接收中 {stock['receiving']} 件，各状态分列。"
        )
    if stock.get("working") is not None:
        evidence.append(f"FBA 建单准备中 {stock['working']} 件。")
    else:
        gaps.append("FBA 建单准备量")
    for k, label in (("local", "本地仓"), ("overseas", "其他海外仓"), ("awd", "AWD")):
        if k not in facts:
            gaps.append(label + "归属或数量")
        elif facts[k] is None:
            evidence.append(f"{label}未匹配到同店明细，不能据此断言无货。")
        elif k == "awd":
            w = facts[k]
            evidence.append(f"AWD 可分配 {w['available']}、入库在途 {w['inbound']}、转往 FBA {w['to_fba']} 件。")
        else:
            w = facts[k]
            evidence.append(
                f"{label}可用 {w['available']}、调拨在途 {w['transfer']}、待收 {w['pending']} 件，未与采购单相加。"
            )
    order = facts.get("orders", {})
    if order:
        evidence.append(
            f"近 365 天更新的同店同货号采购单中，待到货状态待收 {order['pending']} 件，另有 {order['unplaced']} 行无下单时间，不计作在途。"
        )
        if order["unplaced"]:
            gaps.append("未下单记录的后续安排")
        if order.get("price"):
            evidence.append(
                f"最近有入库记录的订单下单于 {order['date']}，历史单价 {order['price']} {order['currency']}。"
            )
    else:
        gaps.append("采购记录")
    costs = facts.get("costs")
    if costs:
        evidence.append(
            f"截至 {card['end']} 的 7 天领星利润报表，采购成本项 {costs['purchase']}、运输成本项 {costs['transport']} {costs['currency']}，保留原符号，不再从预估毛利扣除。"
        )
    elif facts:
        gaps.append("历史运输成本")
    if verdict in (SMALL, NORMAL):
        gaps.extend(["新批次采购与物流报价", "有效交期、覆盖目标、安全量及装箱约束"])
    current, both = windows.get("30"), windows.get("60")
    if current and both and current["days"] and both["days"] > current["days"]:
        prior_rate = (both["regular"] - current["regular"]) / (both["days"] - current["days"])
        evidence.append(
            f"有货非促销样本日均销量从前 30 天的 {prior_rate:.2f} 件变为近 30 天的 {current['regular'] / current['days']:.2f} 件。"
        )
    evidence.append("最长 90 天窗口不足以判断年度季节性。库存、在途和订单可能重叠，未相加。")
    action = {
        SMALL: "优先评估随下批合并运输，先核对已安排的供给和增量成本，暂不单独加急。",
        NORMAL: "优先核验常规批次的报价和可售时间，暂不确定采购量。",
        WAIT: "复查现有供给和实际成交成本，暂不追加采购。",
        STOP: "先复核单件利润与父体贡献，暂不新增备货。",
        UNKNOWN: "继续核对缺失依据，暂不提出采购数量。",
    }[verdict]
    out = {
        "verdict": verdict,
        "source": "rules",
        "product": stock.get("msku") or stock.get("name") or asin,
        "rationale": why,
        "evidence": evidence,
        "gaps": gaps,
        "simulation": sims,
        "next": action,
        "review": "下一轮复查可售、在途、订单、近期销量和毛利。恢复可售后再验证需求。",
    }
    if prior and prior.get("restock") and prior["asin"] == asin:
        out["previous"] = (
            f"上次截至 {prior['end']} 为「{prior['restock']}」，本期售 {child['units']:g} 件，预估毛利 {child['profit']:.2f} {ccy}。未推定已执行或产生收益。"
        )
    return out
