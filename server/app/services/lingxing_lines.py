"""只读经营简报中的产品线。只在采集时组装，报告回放不再读取仓库。"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from app.services import inventory_data as inv

EXIT, REPAIR, GROW, KEEP, WATCH = "逐步退出", "盈利修复", "战略增长", "稳定盈利", "观察验证"
ORDER = (EXIT, REPAIR, GROW, KEEP, WATCH)
_ACTIONS = {
    EXIT: (
        "建议暂停新增备货和扩投，先分款消化老库存。保留仍有贡献的在售款。",
        "下次核对存量款净售出、退回、调拨及清货成本。主力款利润恢复时重新评估。",
    ),
    REPAIR: (
        "先复核亏损变体的退款、成交价、广告及履约成本，暂缓扩量。",
        "下一完整周期对照销量、订单毛利和结算回填，确认修复能否持续。",
    ),
    GROW: (
        "优先核实供给、预算和新增投入后的单件贡献，再评估小范围扩量。",
        "下次核对常态销量和毛利率，增长依赖促销或利润变差时重新评估。",
    ),
    KEEP: ("维持当前经营节奏，分别检查有货款和缺货款。", "下次核对成交、毛利与库龄，若利润转负或周转放缓则复核。"),
    WATCH: ("保持观察，不据此增加投入。", "下次核实分类、可比经营日和库存归属，再判断方向。"),
}
_AGE = ("0_to_90", "91_to_180", "181_to_270", "271_to_365", "365_plus")


def _decimal(n):
    value = Decimal(str(n))
    if not value.is_finite():
        raise ValueError
    return value


def _sum(rows, field):
    return sum((_decimal(r[field]) for r in rows), Decimal(0))


def history(card, days, counts, by_asin):
    """复用已核验主体的同一读事务。只在两个采集步骤之间临时持有分段汇总。"""
    port = card["portfolio"]
    dates = [str(date.fromisoformat(card["end"]) - timedelta(days=i)) for i in range(90)]
    periods = {}
    for asin, rows in by_asin.items():
        child = port["children"].get(asin)
        periods[asin] = None
        if not child or len(rows) != 90:
            continue
        parent = child["parent_asin"]
        ccy = port["parents"][parent]["currency"]
        if any(
            r["day"] != d
            or r["parent_asin"] != parent
            or r["currency"] != ccy
            or d not in days
            or days[d]["status"] != "ok"
            or days[d]["currency"] != ccy
            or days[d]["rows"] != counts[d]
            for r, d in zip(rows, dates, strict=True)
        ):
            continue
        try:
            if any(inv._quantity(r["volume"]) is None for r in rows):
                continue
            chunks = (rows[60:], rows[30:60], rows[:30])
            qty = [inv._quantity(r["afn_fulfillable_quantity"]) for r in rows]
            periods[asin] = {
                "v": [int(_sum(part, "volume")) for part in chunks],
                "p": [_sum(part, "predict_gross_profit") for part in chunks],
                "sales": [_sum(part, "amount") for part in chunks],
                "ads": _sum(rows, "spend"),
                "settled": _sum(rows, "gross_profit"),
                "in_stock": all(qty),
                "normal": all(r["promotion_amount"] == r["promotion_discount"] == 0 for r in rows),
                "inactive": all(
                    q == 0
                    and all(r[k] == 0 for k in ("volume", "amount", "predict_gross_profit", "gross_profit", "spend"))
                    for q, r in zip(qty, rows, strict=True)
                ),
            }
        except (InvalidOperation, TypeError, ValueError, OverflowError):
            continue
    return periods


def _category(row):
    ident = inv._quantity(row.get("category_id"))
    path = row.get("category_name")
    if not ident or not isinstance(path, str) or not path.strip() or len(path) > 240:
        return None
    return str(ident), path.strip()


def _stock(rows):
    if any(inv._quantity(r.get("share_type")) != 0 for r in rows):
        return None, None, "共享库存或归属待核，未加总可售与库龄"
    qty = {r["asin"]: inv._quantity(r.get("afn_fulfillable_quantity")) for r in rows}
    if None in qty.values():
        return None, None, "可售字段缺失"
    ages = [0, 0]
    for r in rows:
        bins = [inv._quantity(r.get(f"inv_age_{k}_days")) for k in _AGE]
        if None in bins or sum(bins) != qty[r["asin"]]:
            return qty, None, "库龄分段与可售量未核齐"
        ages[0] += sum(bins[2:])
        ages[1] += bins[-1]
    return qty, ages, None


def _direction(profile, floor):
    p, v, sales = profile["p"], profile["v"], profile["sales"]
    if not sum(v) or sum(sales) <= 0:
        return WATCH, "没有可比成交，不能用零销量断定没有需求。"
    if profile["overhang"] and profile["aged"] and (profile["leader_loss"] or max(p) < 0 and profile["settled"] < 0):
        return EXIT, "按现存款近 30 天和 90 天销量估算，库存均超过 360 天用量，且过半库存的库龄超过 180 天。" + (
            "目前断货的主力款贡献过半销量，近 30 天预估毛利为负。"
            if profile["leader_loss"]
            else "三个时段均亏损，结算毛利也为负。"
        )
    if sum(p) <= 0 or p[-1] < 0 or profile["settled"] < 0 or sum(p) < floor * sum(sales):
        return REPAIR, "累计或近期毛利承压，优先复核亏损来源和成本。"
    if min(p) <= 0 or min(v) <= 0 or min(sales) <= 0 or profile["settled"] <= 0:
        return WATCH, "分段盈利、销量或结算结果尚未持续为正。"
    if (
        profile["steady"]
        and not profile["aged"]
        and not profile["overhang"]
        and v[0] < v[1] < v[2]
        and p[0] < p[1] < p[2]
        and p[2] * sales[0] >= p[0] * sales[2]
    ):
        return GROW, "三个时段销量与预估毛利同步递增，近期毛利率不低于首段，未见促销或期末断货。"
    return KEEP, "三个时段均有成交和正预估毛利，累计结算毛利为正。暂不扩大投入。"


def _line(card, key, rows, periods, at, blocked, partial):
    ident, path = key
    port = card["portfolio"]
    members = sorted(r["asin"] for r in rows)
    parents = sorted({port["children"][a]["parent_asin"] for a in members})
    currencies = {port["parents"][p]["currency"] for p in parents}
    qty, ages, gap = _stock(rows)
    stock = sum(qty.values()) if qty is not None else None
    gaps = [gap] if gap else []
    evidence = [f"领星分类 {ident}，仅含本店唯一匹配的 {len(members)} 个子体。FBA 核查于 {at}（北京时间）。"]
    if ages is not None:
        evidence.append(f"可售 {stock} 件，库龄超过 180 天 {ages[0]} 件，其中超过 365 天 {ages[1]} 件。")
    periods_ok = len(currencies) == 1 and all(periods.get(a) for a in members)
    ccy = next(iter(currencies)) if len(currencies) == 1 else ""
    if partial:
        gaps.append("本店另有商品归属待核，结论仅适用于已匹配成员，不建议扩张或退出")
    blocked = blocked or port.get("revision_gap") or any(port["parents"][p].get("hold") for p in parents)
    if blocked:
        gaps.append("分类覆盖不全或历史盈亏待复核，不据此扩张或退出")
    strategy, why = WATCH, "经营依据尚未核齐，暂不推断产品线前景。"
    profit = units = None
    counter = "缺失数据不等于零，断货和费用回填均可能改变判断。"
    if not periods_ok:
        gaps.append("90 天经营明细、父体关系或币种未核齐，未按部分记录推算")
    else:

        def series(field):
            return [sum(periods[a][field][i] for a in members) for i in range(3)]

        v, p, sales = series("v"), series("p"), series("sales")
        units, profit = sum(v), float(round(sum(p), 2))
        settled = sum(periods[a]["settled"] for a in members)
        ads = sum(periods[a]["ads"] for a in members)
        evidence.extend(
            [
                f"近 90 天销售额 {sum(sales):.2f}、广告费 {ads:.2f}、订单预估毛利 {sum(p):.2f}、结算毛利 {settled:.2f} {ccy}。两种毛利分列，均非净利润。",
                "每 30 天从早到晚的销量与预估毛利为 "
                + "、".join(f"{v[i]} 件 / {p[i]:.2f} {ccy}" for i in range(3))
                + "。",
            ]
        )
        if sum(sales) > 0:
            evidence.append(f"订单预估毛利率 {sum(p) / sum(sales):.2%}，平均每 30 天预估毛利 {sum(p) / 3:.2f} {ccy}。")
        overhang = leader_loss = False
        if qty is not None:
            active = [a for a in members if qty[a] > 0]
            sold = sum(sum(periods[a]["v"]) for a in active)
            recent = sum(periods[a]["v"][-1] for a in active)
            evidence.append(
                f"当前可售的 {len(active)} 款合计 {stock} 件，近 90 天售 {sold} 件，近 30 天售 {recent} 件。当前无货款近 90 天售 {units - sold} 件。"
            )
            idle = [a for a in active if not periods[a]["v"][-1] and periods[a]["in_stock"]]
            if idle:
                evidence.append(
                    f"其中 {len(idle)} 款连续 90 天日末有货、近 30 天零销量，现有 {sum(qty[a] for a in idle)} 件，优先核对滞销原因。"
                )
            comparable = active and all(periods[a]["in_stock"] for a in active)
            if comparable:
                overhang = stock > 4 * sold and stock > 12 * recent
                if sold:
                    evidence.append(
                        f"仅按现存款过去 90 天速度，整体库存约相当于 {stock * 3 / sold:.1f} 个 30 天周期。不同款不可互换，这不是售罄日期。"
                    )
            elif active:
                gaps.append("现存款曾断货或库存记录不完整，未外推消化周期")
            for a in members:
                item = periods[a]
                if not qty[a] and sum(item["v"]) * 2 > units:
                    leader_loss = item["v"][-1] > 0 and item["p"][-1] < 0
                    evidence.append(
                        f"当前无货的主力款近 90 天售 {sum(item['v'])} 件，近 30 天预估毛利 {item['p'][-1]:.2f} {ccy}。"
                    )
        if not blocked:
            strategy, why = _direction(
                {
                    "p": p,
                    "v": v,
                    "sales": sales,
                    "settled": settled,
                    "overhang": overhang,
                    "leader_loss": leader_loss,
                    "aged": ages is not None and ages[0] * 2 > stock,
                    "steady": not gaps
                    and stock
                    and all(qty[a] and periods[a]["in_stock"] and periods[a]["normal"] for a in members),
                },
                _decimal(port["floor"]),
            )
        if partial and strategy in (GROW, EXIT):
            strategy, why = WATCH, "本店还有商品归属待核，暂不作扩张或退出判断。"
        if strategy == EXIT:
            evidence.append(
                f"若仅靠销售消化现有 {stock} 件且无补入、退回或移除，按 6 或 12 个月测算，月均分别需售约 {(stock + 5) // 6} 或 {(stock + 11) // 12} 件（向上取整）。"
            )
        if strategy == EXIT and profit > 0:
            counter = (
                f"近 90 天仍有 {profit:.2f} {ccy} 预估毛利。断货会压低销量，先核实滞销款去化和主力款恢复盈利的可能。"
            )
        elif strategy == REPAIR:
            counter = "结算存在时间差，退款、成本回填和广告归因可能改变近期结果。"
        elif strategy in (GROW, KEEP):
            counter = "历史毛利未证明追加投入仍有回报，需复核固定费用、季节性及增量成本。"
    action, review = _ACTIONS[strategy]
    return {
        "sid": card["sid"],
        "shop": card["name"],
        "end": card["end"],
        "category": path,
        "category_id": ident,
        "currency": ccy,
        "members": len(members),
        "parents": len(parents),
        "units": units,
        "profit": profit,
        "stock": stock,
        "strategy": strategy,
        "source": "rules",
        "rationale": why,
        "counterpoint": counter,
        "next": action,
        "review": review,
        "evidence": evidence,
        "gaps": gaps,
    }


def collect(card, rows, periods, at, prior=None):
    """一条销售记录只归一个分类。保留未归属数，未分配的有效经营记录限制强结论。"""
    groups, index, paths = defaultdict(list), defaultdict(list), defaultdict(set)
    children = card["portfolio"]["children"]
    for row in rows:
        if str(row.get("sid")) != str(card["sid"]):
            raise ValueError
        index[row["asin"]].append(row)
        key = _category(row)
        if key:
            paths[key[0]].add(key[1])
    skipped = active = 0
    uncertain_categories, uncertain_parents = set(), set()
    for asin in set(periods) | set(children) | set(index):
        matches = index[asin]
        row = matches[0] if len(matches) == 1 else {}
        key = _category(row)
        if (
            asin in children
            and key
            and len(paths[key[0]]) == 1
            and row.get("parent_asin") == children[asin]["parent_asin"]
        ):
            groups[key].append(row)
        else:
            skipped += 1
            if not (
                (periods.get(asin) or {}).get("inactive")
                and matches
                and all(inv._quantity(r.get("afn_fulfillable_quantity")) == 0 for r in matches)
            ):
                active += 1
                uncertain_categories.update(k[0] for r in matches if (k := _category(r)))
                uncertain_parents.update(r.get("parent_asin") for r in matches)
                if asin in children:
                    uncertain_parents.add(children[asin]["parent_asin"])
    snapshots = {}
    for key, items in sorted(groups.items()):
        blocked = key[0] in uncertain_categories or any(r["parent_asin"] in uncertain_parents for r in items)
        line = _line(card, key, items, periods, at, blocked, bool(active or card.get("partial_portfolio")))
        membership = {i["asin"]: i["parent_asin"] for i in items}
        old = prior[1] if prior else {}
        before = old.get("line_snapshot", {}).get(key[0], {})
        previous = before.get("line")
        if (
            previous
            and old.get("owner") == card["owner"]
            and before["members"] == membership
            and previous["currency"] == line["currency"]
            and previous["category"] == line["category"]
            and previous["end"] < line["end"]
        ):
            change = ""
            if previous.get("stock") is not None and line["stock"] is not None:
                change = f"可售从 {previous['stock']} 件变为 {line['stock']} 件，变动可能含调拨和退货。"
            line["previous"] = (
                f"上次截至 {previous['end']} 建议「{before.get('reviewed_strategy', previous['strategy'])}」。{change}滚动窗口可能重叠，未推定已执行或产生收益。"
            )
        snapshots[key[0]] = {"line": line, "members": membership}
    card["line_snapshot"] = snapshots
    if skipped:
        card["line_gap"] = f"{skipped} 个商品未唯一匹配领星分类，其中 {active} 个有经营、库存或资料待核，未分摊。"


def publish(cards, brief):
    lines, gaps = [], []
    for card in cards.values():
        if card.get("line_gap"):
            gaps.append(f"{card['name']} · {card['line_gap']}")
        lines.extend(dict(item["line"]) for item in card.get("line_snapshot", {}).values())
    if lines:
        brief["product_lines"] = sorted(
            lines, key=lambda item: (ORDER.index(item["strategy"]), item["shop"], item["category_id"])
        )
    if gaps:
        brief["line_gaps"] = gaps


def link(card, case):
    for entry in card.get("line_snapshot", {}).values():
        if entry["members"].get(case["asin"]) == case["parent"]:
            return entry["line"]
    return None


def constrain(card, case):
    line = link(card, case)
    if not line:
        return
    case["line_context"] = f"本店「{line['category']}」产品线建议{line['strategy']}。{line['next']}"
    if line["strategy"] != EXIT:
        return
    case["next"] = line["next"]
    if "restock" in case:
        assessment = case["restock"]
        assessment["evidence"].append("产品线判断优先。" + line["rationale"])
        assessment["next"] = line["next"]
        assessment["review"] = line["review"]
        assessment["rationale"] = line["rationale"] + " " + line["counterpoint"]
        assessment["verdict"] = "暂缓补货"
        case["review"] = line["review"]
    elif case["title"] == "跟踪增长持续性":
        case["review"] = line["review"]


def signature(card, line):
    entry = card["line_snapshot"][line["category_id"]]
    payload = [card["owner"], entry["members"], line]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()


def options(line):
    choices = [line["strategy"]]
    if line["strategy"] == GROW:
        choices.append(KEEP)
    if line["strategy"] != WATCH:
        choices.append(WATCH)
    return choices


def reviewed(scope, brief, case, result):
    """模型研判只沿用原案件、归属、成员和证据。直接使用枚举对应的只读建议。"""
    card = next((c for c in scope["stores"] if c["sid"] == case["sid"]), None)
    line = card and link(card, case)
    if not line or result["basis"] != signature(card, line) or result["strategy"] not in options(line):
        return False
    target = next((item for item in brief.get("product_lines", []) if item == line), None)
    if not target:
        return False
    strategy = result["strategy"]
    action, review = _ACTIONS[strategy]
    target.update(
        strategy=strategy,
        source="model",
        next=action,
        review=review,
        rationale=result["reason"] + f" 规则初判为「{line['strategy']}」。" + line["rationale"],
    )
    for other in brief["decisions"] + brief["tracking"]:
        if other["sid"] == card["sid"] and link(card, other) is line:
            other["line_context"] = f"本店「{line['category']}」产品线建议{strategy}。{action}"
    return True
