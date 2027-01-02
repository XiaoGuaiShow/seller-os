"""试用期经营简报。运行时只读核查，打开报告时仅解释当时冻结的证据。"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from app.services import lingxing_products as goods, lingxing_restock, lingxing_lines, lingxing_trial
from app.services import lingxing_service as gateway
from app.services.auto_reports import model

_AFTER = "/erp/sc/routing/amzod/order/afterSaleList"
_STOCK = "/erp/sc/routing/fba/fbaStock/fbaList"
_BJ = timezone(timedelta(hours=8))
_PAGE = 200
_MAX_PAGES = 20


def next_check(now: datetime, timing: tuple[int, int, int], stop: int, enabled: bool, *, daily=False) -> str:
    if not enabled:
        return ""
    weekday, hour, minute = timing
    local = now.astimezone()
    nxt = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not daily:
        nxt += timedelta(days=(weekday - local.weekday()) % 7)
    if nxt <= local:
        nxt += timedelta(days=1 if daily else 7)
    if stop and nxt.timestamp() >= stop:
        return "试用期内无后续排程"
    nxt = nxt.astimezone(_BJ)
    return f"{nxt.month} 月 {nxt.day} 日 {nxt:%H:%M}（北京时间）"


def _quantity(n) -> int:
    if type(n) not in (int, str) or not str(n).isascii() or not str(n).isdigit():
        raise ValueError("数量缺失")
    return int(n)


async def _read(card: dict, route: str, stop: int) -> list:
    """逐店走现有只读网关。售后区间右端不含当天，库存分页总数位于 data 内。"""
    params = {"sid": str(card["sid"]), "length": _PAGE}
    if route == _AFTER:
        end = date.fromisoformat(card["end"]) + timedelta(days=1)
        params.update(start_date=card["start"], end_date=end.isoformat(), date_type=1)
    elif route != _STOCK:
        raise ValueError("非核查接口")
    rows, total = [], None
    for _ in range(_MAX_PAGES):
        if stop and datetime.now(timezone.utc).timestamp() >= stop:
            raise ValueError("已过试用期")
        raw = await gateway.call_openapi_read(route, {**params, "offset": len(rows)}, caller="profit_brief")
        if (
            not isinstance(raw, dict)
            or raw.get("_account_errors")
            or str(raw.get("code")) != "0"
            or raw.get("error_details")
            or raw.get("success") is False
        ):
            raise ValueError("接口返回不完整")
        payload = raw if route == _AFTER else raw["data"]
        page = payload["data" if route == _AFTER else "list"]
        n = _quantity(payload["total"])
        if (total is not None and total != n) or not isinstance(page, list) or len(page) > _PAGE:
            raise ValueError("页数变动")
        if any(str(r["sid"]) != str(card["sid"]) for r in page):
            raise ValueError("店铺不符")
        total = n
        rows.extend(page)
        if len(rows) == n:
            return rows
        if not page or len(rows) > n:
            break
    raise ValueError("分页未齐")


def _returns(card: dict, rows: list, wanted: set) -> dict:
    # 同一订单可含不同日期、不同商品的多笔售后。只统计本期明细，不汇总订单头金额。
    refund_orders, reasons = defaultdict(set), defaultdict(Counter)
    qty, amounts, dates = Counter(), defaultdict(Decimal), defaultdict(set)
    seen, ambiguous = set(), set()
    symbols = defaultdict(set)
    for order in rows:
        if not isinstance(order.get("item_list"), list) or not order["item_list"]:
            # 领星可能返回无明细的订单头。只用头部 ASIN 标记缺口，不用头部金额拼单。
            sku = order.get("asin")
            if not isinstance(sku, str) or not re.fullmatch(r"[A-Z0-9]{10}", sku):
                raise ValueError("缺少可定位的售后明细")
            ambiguous.add(sku)
            continue
        for item in order["item_list"]:
            asin, kind = item["asin"], item["after_type"]
            if asin not in wanted or kind == "换货":
                continue
            day = datetime.fromisoformat(item["after_time"]).date().isoformat()
            if not card["start"] <= day <= card["end"]:
                continue
            oid, row_id = order["amazon_order_id"], item["item_identifier"]
            identity = (oid, asin, kind, row_id, item.get("md5_v3"))
            if not oid or not row_id or identity in seen:
                ambiguous.add(asin)
                continue
            seen.add(identity)
            n = _quantity(item["after_quantity"])
            if n < 1 or kind not in ("退款", "退货"):
                raise ValueError("售后明细异常")
            qty[asin, kind] += n
            if kind == "退款":
                value = Decimal(str(item["refund_amount_number"]))
                if not value.is_finite() or value > 0:
                    raise ValueError("退款金额异常")
                symbol = order.get("total_refund_amount_currency_code")
                if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 8:
                    ambiguous.add(asin)
                    continue
                symbols[asin].add(symbol)
                amounts[asin] += value
                refund_orders[asin].add(oid)
                dates[asin].add(day)
            else:
                reasons[asin][item.get("after_reason") or "未注明"] += n
    result = {}
    for asin in sorted(wanted):
        child = card["portfolio"]["children"][asin]
        refunds, returns = qty[asin, "退款"], qty[asin, "退货"]
        if asin in ambiguous or len(symbols[asin]) > 1 or (refunds, returns) != (child["refunds"], child["returns_n"]):
            result[asin] = {"gap": "售后件数与经营分析未对齐，暂不推断原因"}
            continue
        undelivered = reasons[asin]["UNDELIVERABLE_UNKNOWN"]
        result[asin] = {
            "refunds": refunds,
            "orders": len(refund_orders[asin]),
            "returns": returns,
            "amount": str(amounts[asin]),
            "symbol": next(iter(symbols[asin]), ""),
            "dates": sorted(dates[asin]),
            "undelivered": undelivered,
            "defective": reasons[asin]["DEFECTIVE"],
        }
    return result


def _stock(card: dict, rows: list, wanted: set) -> dict:
    by_asin = defaultdict(list)
    for row in rows:
        if row["asin"] in wanted:
            by_asin[row["asin"]].append(row)
    result = {}
    for asin in sorted(wanted):
        matches = by_asin[asin]
        if len(matches) != 1:
            result[asin] = {"gap": "库存行未唯一匹配，不合并跨仓数量"}
            continue
        r = matches[0]
        try:
            result[asin] = {
                "available": _quantity(r.get("afn_fulfillable_quantity")),
                "shipped": _quantity(r.get("afn_inbound_shipped_quantity")),
                "receiving": _quantity(r.get("afn_inbound_receiving_quantity")),
                "total": _quantity(r.get("total_fulfillable_quantity")),
                "share": _quantity(r.get("share_type")),
                "name": str(r.get("product_name") or "")[:60],
            }
            if asin in card.get("restock_history", {}):
                identity = {k: r.get(k) for k in ("sku", "msku", "fnsku")}
                parent = card["portfolio"]["children"][asin]["parent_asin"]
                if (r.get("parent_asin") == parent and
                        all(isinstance(v, str) and v.strip() == v and 0 < len(v) <= 128 for v in identity.values())):
                    result[asin].update(identity=True, **identity)
                value = r.get("afn_inbound_working_quantity")
                if value is not None:
                    result[asin]["working"] = _quantity(value)
        except ValueError:
            result[asin] = {"gap": "库存可售或在途字段缺失"}
    return result


async def investigate(card: dict, prior: tuple | None, stop: int) -> None:
    """每店只取本次涉及的数据集。历史只沿用已校验同归属的上轮摘要，禁止递归保存。"""
    port = card.get("portfolio")
    if not port or not card.get("owner"):
        return
    probe = card["inquiry"] = {"gaps": [], "after": {}, "stock": {}, "prior": {}}
    if prior:
        rid, old = prior
        if old.get("owner") == card["owner"] and (old["start"], old["end"]) == (card["start"], card["end"]):
            # 同期刷新补齐证据，不算下一个周期，也不能把尚待决策的事项误作重复。
            probe["prior"] = dict(old.get("inquiry", {}).get("prior", {}))
        elif old.get("owner") == card["owner"] and old["end"] < card["start"]:
            for parent, memo in old.get("inquiry", {}).get("watch", {}).items():
                probe["prior"][parent] = {**memo, "end": old["end"], "run": rid}
    line_periods = card.pop("_line_periods", None)
    after, stock = set(), set()
    for asin, row in port["children"].items():
        if row["refunds"] or row["returns_n"]:
            after.add(asin)
        if (
            row["stock"] is not None
            and 0 <= row["stock"] < row["units"]
            and row["profit"] > 0
            or row.get("shortage")
            or asin in port.get("idle", ())
            or row["parent_asin"] in probe["prior"]
            or (row["kind"] == goods.AD and port["parents"][row["parent_asin"]].get("target"))
        ):
            stock.add(asin)
    for field, name, route, wanted, extract in (
        ("after", "售后订单", _AFTER, after, _returns),
        ("stock", "FBA 库存", _STOCK, stock, _stock),
    ):
        if not wanted and not (route == _STOCK and line_periods is not None):
            continue
        try:
            rows = await _read(card, route, stop)
            probe[field] = extract(card, rows, wanted)
        except (
            gateway.LingXingError,
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            InvalidOperation,
            OverflowError,
        ):
            probe["gaps"].append(f"{name}未核齐")
            if route == _STOCK and line_periods is not None:
                card["line_gap"] = "FBA 明细不完整，无法核实产品线分类。"
        else:
            gaps = sum("gap" in r for r in probe[field].values())
            if gaps:
                probe["gaps"].append(f"{name}有 {gaps} 个商品待核")
            if route == _STOCK and line_periods is not None:
                try:
                    lingxing_lines.collect(card, rows, line_periods, datetime.now(_BJ).strftime("%Y-%m-%d %H:%M"), prior)
                except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
                    card["line_gap"] = "分类或经营指标异常，未形成产品线结论。"
    probe["at"] = datetime.now(_BJ).strftime("%Y-%m-%d %H:%M")


def _after_text(asin, match):
    if not match or match.get("gap"):
        return f"{asin} 售后待核，不能将退款件数当成订单数"
    text = []
    if match["refunds"]:
        when = match["dates"][0] if len(match["dates"]) == 1 else "本期"
        text.append(
            f"{when}共 {match['orders']} 笔订单退款 {match['refunds']} 件"
            f"，退款金额 {match['symbol']}{Decimal(match['amount']):,.2f}"
        )
    if match["returns"]:
        text.append(f"退货 {match['returns']} 件")
        if match["undelivered"]:
            text.append(f"其中 {match['undelivered']} 件标为无法配送")
        if match["defective"]:
            text.append(f"其中 {match['defective']} 件标为商品缺陷")
    return f"{asin} " + "，".join(text)


def _stock_text(asin, snap):
    if not snap or snap.get("gap"):
        return f"{asin} " + (snap or {}).get("gap", "FBA 可售与在途待核")
    return f"{asin} FBA 可售 {snap['available']} 件，在途 {snap['shipped']} 件，接收中 {snap['receiving']} 件" + (
        f"，总可用口径 {snap['total']} 件" if snap["total"] != snap["available"] else ""
    )


def _case(card, parent, signals):
    port = card["portfolio"]
    p = port["parents"][parent]
    probe = card.get("inquiry", {})
    previous = probe.get("prior", {}).get(parent)
    same = bool(previous and previous["members"] == p["members"] and previous["currency"] == p["currency"])
    groups = {i["group"] for i, _ in signals}
    children = {a: port["children"][a] for _, a in signals if a in port["children"]}
    sales = {a: r for a, r in children.items() if r["refunds"] or r["returns_n"]}
    priority = any(i["level"] == "high" for i, _ in signals)
    low = [a for i, a in signals if i["group"] == "库存与资金" and a in children and (children[a]["units"] > 0 or children[a].get("shortage"))]
    asin = (low or list(sales) or list(children) or [parent])[0]
    stock = probe.get("stock", {})
    after = probe.get("after", {})
    ccy = p["currency"]
    pnl, ads = p["profit"], p["ads"]
    old = p.get("old")
    evidence = [
        f"{card['start']} 至 {card['end']} 父体预估毛利 {pnl:,.2f} {ccy}"
        + (f"，上期 {old['profit']:,.2f} {ccy}" if old else "，上期不可比")
    ]
    if same:
        evidence.append(f"上次核查截至 {previous['end']}，当时为「{previous['title']}」")
    elif previous:
        evidence.append("上次核查的币种或变体集合不同，已重新判断")
    for a, r in children.items():
        if r["profit"] < 0:
            evidence.append(f"{a} 预估毛利 {r['profit']:,.2f} {ccy}，加回广告费后 {r['profit'] + r['ads']:,.2f} {ccy}")
        if a in sales and (a != asin or low or p.get("hold")):
            evidence.append(_after_text(a, after.get(a)))
        if a in stock or a in low:
            evidence.append(_stock_text(a, stock.get(a)) + (f"（{probe['at']} 北京时间）" if probe.get("at") else ""))
    sp = p.get("sp")
    target = p.get("target")
    if sp:
        actual = f"{sp['spend'] / sp['sales']:.2%}" if sp["sales"] > 0 else "无归因销售"
        evidence.append(
            f"唯一匹配的 {sp['count']} 个 SP 活动花费 {sp['spend']:,.2f} {card['currency']}"
            f"，ACOS {actual}" + (f"，目标 {target:.2%}" if target else "")
        )
    blocked = (
        not probe
        or bool(previous and not same)
        or any(r["refunds"] is None or r["returns_n"] is None for r in children.values())
        or card.get("gap")
        or p.get("hold")
        or port.get("revision_gap")
        or any(not after.get(a) or after[a].get("gap") for a in sales)
    )
    state, rank = "tracking", 2 if priority else 4
    review = "下次对照同店同父体的毛利与广告费"
    if p.get("hold") or "数据复核" in groups:
        title, summary = "历史盈亏发生反转", "原观察期的毛利已回填，原判断需要重核。"
        action, risk = "暂停沿用上次建议，保留两次依据。", "回填金额不能计作经营改善。"
        rank = 0
    elif low:
        snap = stock.get(asin)
        row = children[asin]
        summary = f"本期售出 {row['units']:g} 件，期末可售 {row['stock']:g} 件，预估毛利 {row['profit']:,.2f} {ccy}。"
        rank, review = 1, "下次重查 FBA 可售、在途和接收数量"
        risk = "可售不足可能影响销售，仓间转运和共享库存不能重复相加。"
        if not snap or snap.get("gap"):
            title, action = "待核实可售库存", "先确认可售与在途，暂不追加补货。"
        elif snap["available"] > 0 and snap["available"] >= row["units"]:
            title, action = "可售已覆盖本期销量", "本轮无需追加补货。"
            if not blocked and len(signals) == 1:
                state, review = "archived", ""
        elif snap["shipped"] or snap["receiving"]:
            title = "跟踪在途货物入仓"
            action = "已有在途或接收记录，先跟踪上架进度，暂不重复补货。"
        elif (
            not blocked
            and not snap["available"]
            and not snap["total"]
            and not snap["share"]
            and not sales
            and row["refunds"] == row["returns_n"] == 0
            and row["days"] == port["days"]
            and old
            and pnl > 0
        ):
            state, title = "decisions", "是否优先调拨，缩短缺货时间？"
            action = "建议优先查可调拨库存及未发运计划，有现货再考虑调拨，暂不追加采购。"
            risk = "继续缺货可能损失销量，加急运费也可能超过毛利。没有运费报价，暂不估算收益。"
        else:
            title, action = "核对库存归属与可售量", "先查共享仓及在途计划，避免重复补货。"
    elif sales:
        match = after.get(asin, {})
        title, action = "核对售后与费用", "先对照原订单、退款和实际费用，暂不调整广告。"
        summary = _after_text(asin, match) + "。"
        if match.get("orders") == 1 and match["refunds"] > 1:
            title = "多件退款集中在一笔订单"
        elif match.get("undelivered"):
            title = "退货中有无法配送记录"
        risk = "退款与退货不能相加，单次售后不足以认定产品质量问题。"
        review = "下次核对新增售后、原因及原期间毛利回填"
    elif "库存与资金" in groups and any(
        a in children and children[a]["stock"] == 0 for i, a in signals if i["group"] == "库存与资金"
    ):
        title, summary = "复核库存变化", "上次仍有库存，本期末可售降至零。"
        action, risk = "核对库存流水、在途和近期成交。", "期末库存无法证明全天缺货。"
        review = "下次核对库存和实际动销。"
    elif "库存与资金" in groups:
        title, summary = "核对未动销库存", "观察期末连续 30 天可售且零销量。"
        action, risk = "先核对库存归属、上架状态和库龄。", "缺少仓储费和库存成本，暂不推算损失。"
        review = "下次检查是否恢复销售"
    elif "商品增长" in groups and groups == {"商品增长"}:
        title, summary = "跟踪增长持续性", "本期销量、销售额和毛利同时增长。"
        action, risk = "等待下一观察期验证，再考虑小范围增加投放。", "短期增长可能受促销影响。"
    elif pnl < 0 and pnl + ads <= 0:
        title = "优先核对非广告成本"
        summary = f"父体加回全部广告费后仍为 {pnl + ads:,.2f} {ccy}。"
        action, risk = "先复查实际成交价、折扣、采购和履约成本。", "仅靠削减广告无法解释全部亏损。"
    elif (
        not blocked
        and priority
        and old
        and old["profit"] < 0
        and pnl < 0 < pnl + ads
        and sp
        and target
        and sp["sales"] > 0
        and sp["spend"] / sp["sales"] > target
        and all(
            r["kind"] == goods.AD and r["refunds"] == r["returns_n"] == 0 and stock.get(a, {}).get("available", 0) > 0
            for a, r in children.items()
        )
        and children
    ):
        title, summary = "是否优先复核广告预算？", "父体连续两期亏损，匹配活动的 ACOS 高于目标。"
        action, risk = (
            "建议优先核对高花费活动及购买变体，暂缓扩量。",
            "直接压缩预算可能损失其他变体销量，广告费不能当作可节约金额。",
        )
        state = "decisions"
    elif pnl > 0 and children and all(r["kind"] == goods.HALO for r in children.values()):
        title, summary = "保留盈利父体的引流观察", "有变体亏损，但父体整体盈利，暂不支持整组停投。"
        action, risk = "维持现状。", "尚未证明变体之间有引流关系。"
        if not blocked and groups == {"商品盈利"} and not priority:
            state, review = "archived", ""
    else:
        title, summary = "跟踪投放与毛利", "当前依据不足以确认调整能改善整体毛利。"
        action, risk = "维持现状，继续核对投放归因、同组变体与成本。", "单期广告表现可能受归因回填影响。"
    name = stock.get(asin, {}).get("name")
    if name:
        summary = f"{name} · {summary}"
    if (
        same
        and previous["asin"] == asin
        and state == "decisions"
        and previous["title"] == title
        and previous["raised"]
        and pnl >= previous["pnl"]
    ):
        state = "tracking"
        summary += " 已提示过，毛利未进一步恶化，继续跟踪。"
    key = model.key_of("brief", card["sid"], parent, card["owner"]["seller"])
    result = {
        "key": key,
        "shop": card["name"],
        "sid": card["sid"],
        "parent": parent,
        "asin": asin,
        "title": title,
        "summary": summary,
        "evidence": evidence,
        "next": action,
        "risk": risk,
        "review": review,
        "item_ids": [i["id"] for i, _ in signals],
        "repeat": same,
    }
    if low and asin in card.get("restock_history", {}) and state != "archived" and not p.get("hold") and "数据复核" not in groups:
        assessment = lingxing_restock.evaluate(card, asin, previous if same else None)
        result.update(restock=assessment, title="补货跟进", next=assessment["next"], review=assessment["review"])
        if children[asin].get("shortage") and not children[asin]["units"]:
            result["summary"] = "本期销量和期末可售均为零，需结合缺货前的有货日判断需求。"
        snap = stock.get(asin, {})
        if snap.get("identity") and not any(snap[k] for k in ("available", "total", "shipped", "receiving", "share")):
            rank = -2 if children[asin]["units"] > 0 and children[asin]["profit"] > 0 else -1
        state = "tracking"
    lingxing_lines.constrain(card, result)
    return state, rank, result


def _revisit(card, parent, memo):
    """上一期跟进项没有再次触发时，仍核对归属和具体库存。只归档消失的信号。"""
    p = card["portfolio"]["parents"].get(parent)
    probe = card["inquiry"]
    same = bool(p and p["members"] == memo["members"] and p["currency"] == memo["currency"])
    variant = card["portfolio"]["children"].get(memo["asin"])
    verified = (
        same
        and p.get("old")
        and not p.get("hold")
        and not card.get("gap")
        and not card["portfolio"].get("revision_gap")
        and variant
        and variant["parent_asin"] == parent
        and variant["days"] == card["portfolio"]["days"]
        and variant["returns_n"] is not None
        and variant["refunds"] is not None
        and not probe["after"].get(memo["asin"], {}).get("gap")
        and not (variant["refunds"] or variant["returns_n"])
    )
    evidence = [f"上期截至 {memo['end']}，{memo['title']}"]
    if same:
        evidence.append(f"本期父体预估毛利 {p['profit']:,.2f} {p['currency']}")
    if memo["inventory"]:
        snap = probe["stock"].get(memo["asin"])
        evidence.append(_stock_text(memo["asin"], snap))
        verified = verified and bool(snap and snap.get("available", 0) > 0)
    state = "archived" if verified else "tracking"
    entry = {
        "key": memo["key"],
        "shop": card["name"],
        "sid": card["sid"],
        "parent": parent,
        "asin": memo["asin"],
        "title": "本期未再触发" if verified else "上次跟进项仍待核实",
        "summary": "原信号本期未重现，未认定为实际收益。" if verified else "数据或归属未核齐，不能判断已经恢复。",
        "evidence": evidence,
        "next": "保留原记录。" if verified else "保留跟进，暂不调整。",
        "risk": "",
        "review": "" if verified else "下次复查原商品与可售状态",
        "item_ids": [],
        "repeat": True,
    }
    return state, entry


def build(scope: dict, items: list, *, freeze=False, muted=None) -> dict:
    """只按同一店铺父体合并。分组保留原诊断编号，跨币种不按金额排名。"""
    cards = {str(c["sid"]): c for c in scope["stores"] if c.get("portfolio") and c.get("owner")}
    groups = defaultdict(list)
    gaps = []
    for c in scope["stores"]:
        issues = [c.get("gap"), c.get("portfolio", {}).get("revision_gap"), *c.get("inquiry", {}).get("gaps", [])]
        if c.get("portfolio") and c.get("sp_scanned") and c.get("active", 0) > c.get("mapped", 0):
            issues.append(f"{c['active'] - c['mapped']} 个活动未唯一匹配")
        if c.get("history_gaps"):
            issues.append("历史窗口不全")
        if any(issues):
            gaps.append(c["name"] + " · " + "，".join(filter(None, issues)))
    if scope.get("skipped"):
        gaps.append(f"另有 {len(scope['skipped'])} 家店铺未能核对")
    if not cards:
        gaps.append("没有可核实的店铺经营数据")
    elif any("inquiry" not in c for c in cards.values()):
        gaps.append("历史快照未附售后与库存复查结果，暂不作决策")
    for it in items:
        facts = {f["label"]: f["value"] for f in it["facts"]}
        sid, parent, asin = facts.get("店铺 SID"), facts.get("父 ASIN"), facts.get("ASIN")
        if sid in cards and parent in cards[sid]["portfolio"]["parents"]:
            groups[sid, parent].append((it, asin))
    brief = {
        "decisions": [],
        "tracking": [],
        "archived": [],
        "gaps": gaps,
        "total": len(items),
        "checked": len(groups),
        "until": scope.get("trial_until") or 0,
        "next_check": scope.get("next_check", ""),
    }
    lingxing_lines.publish(cards, brief)
    ranked = []
    for (sid, parent), signals in groups.items():
        state, rank, case = _case(cards[sid], parent, signals)
        # 同级缺货跟进按需求排序，避免每轮三个查证名额由店铺编号决定。
        priority = ()
        if rank < 0 and case.get("restock") and cards[sid].get("restock_ranking") == 2:
            priority = tuple(-n for n in goods.restock_priority(cards[sid], case["asin"]))
        ranked.append((rank, priority, sid, parent, state, case, signals))
    ordered = sorted(ranked)
    if scope.get("cadence"):
        ordered = lingxing_trial.rank(ordered, cards)
    for _, _, sid, parent, state, case, signals in ordered:
        if state == "decisions" and len(brief["decisions"]) >= 3:
            state = "tracking"
            case["summary"] += " 留待后续复核，不自动执行。"
        brief[state].append(case)
        probe = cards[sid].get("inquiry")
        if freeze and probe and state != "archived":
            p = cards[sid]["portfolio"]["parents"][parent]
            last = probe["prior"].get(parent, {})
            raised = state == "decisions" or bool(
                case["repeat"] and last.get("raised") and last.get("title") == case["title"]
            )
            probe.setdefault("watch", {})[parent] = {
                "key": case["key"],
                "asin": case["asin"],
                "members": p["members"],
                "currency": p["currency"],
                "title": case["title"],
                "pnl": p["profit"],
                "raised": raised,
                "ids": case["item_ids"],
                **({"restock": case["restock"]["verdict"]} if "restock" in case else {}),
                "inventory": any(i["group"] == "库存与资金" for i, _ in signals),
            }
    for sid, card in cards.items():
        probe = card.get("inquiry", {})
        for parent, memo in probe.get("prior", {}).items():
            if (sid, parent) in groups or (muted and any(i in muted for i in memo["ids"])):
                continue
            state, case = _revisit(card, parent, memo)
            brief[state].append(case)
            if freeze and state == "tracking":
                probe.setdefault("watch", {})[parent] = memo
    if scope.get("cadence"):
        lingxing_trial.present(scope, brief, cards, freeze, muted or {})
    return brief
