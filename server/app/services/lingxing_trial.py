"""限期只读试用。运行时核对历史，回放时只读本次报告保存的事实。"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from decimal import Decimal

from app.services import lingxing_service as gateway


def _same_shop(old, card):
    owner = card.get("owner")
    return bool(
        owner
        and str(owner["sid"]) == str(card["sid"])
        and owner == old.get("owner")
        and card.get("group_key")
        and card["group_key"] == old.get("group_key")
    )


def _valid_family(card, parent):
    port = card["portfolio"]
    p = port["parents"].get(parent)
    if not p or not p.get("members") or p.get("hold") or port.get("revision_gap"):
        return False
    children = [r for r in port["children"].values() if r["parent_asin"] == parent]
    return bool(children and all(r["days"] == port["days"] for r in children))


def _comparable(old, card, parent):
    if not (_valid_family(old, parent) and _valid_family(card, parent)):
        return False
    x, y = old["portfolio"], card["portfolio"]
    a, b = x["parents"][parent], y["parents"][parent]
    return x["days"] == y["days"] and a["members"] == b["members"] and a["currency"] == b["currency"]


def _changes(old, card):
    """滚动变化只用作调查信号，不把重复窗口当作独立复盘。"""
    if old["end"] >= card["end"]:
        return
    port, was = card["portfolio"], old["portfolio"]
    changes = {}
    for parent, p in port["parents"].items():
        if not _comparable(old, card, parent):
            continue
        earlier = was["parents"][parent]["profit"]
        notes = []
        event = False
        signals = []
        if p["profit"] < min(earlier, 0):
            notes.append(f"父体毛利从 {earlier:,.2f} 变为 {p['profit']:,.2f} {p['currency']}")
            previous_ads = was["parents"][parent]["ads"]
            if p["ads"] > previous_ads:
                notes.append(f"广告费从 {previous_ads:,.2f} 变为 {p['ads']:,.2f} {p['currency']}，尚未确认因果")
        for asin, row in port["children"].items():
            if row["parent_asin"] != parent:
                continue
            last = was["children"].get(asin)
            if not last or last["parent_asin"] != parent:
                continue
            if row.get("refunds") is not None and last.get("refunds") is not None and row["refunds"] > last["refunds"]:
                event = True
                notes.append(f"{asin} 退款从 {last['refunds']:g} 件变为 {row['refunds']:g} 件")
                signals.append((asin, "refund"))
            if row["stock"] == 0 and last.get("stock") is not None and last["stock"] > 0:
                event = True
                notes.append(f"{asin} 期末可售由 {last['stock']:g} 件降至零")
                signals.append((asin, "stock"))
        changes[parent] = {"notes": notes, "event": event, "signals": signals}
    card["comparison_end"] = old["end"]
    card["rolling_changes"] = changes


def _value(card, parent):
    p = card["portfolio"]["parents"][parent]
    return f"{card['start']} 至 {card['end']}，父体销量 {p['units']:g} 件，预估毛利 {p['profit']:,.2f} {p['currency']}"


def _outcome(run_id, old, card, parent, memo, feedback):
    asin = memo["asin"]
    prior = old["portfolio"]["parents"].get(parent)
    if not prior or memo["members"] != prior["members"] or memo["currency"] != prior["currency"]:
        return None
    ids = memo["ids"]
    labels = {"correct": "判断合理", "wrong": "判断有误", "pending": "待验证"}
    votes = [
        labels[row["verdict"]]
        for row in feedback
        if row.get("run_id") == run_id
        and row.get("item_id") in ids
        and row.get("sid") == str(card["sid"])
        and row.get("parent") == parent
        and row.get("asin") == asin
        and row.get("verdict") in labels
    ]
    after = ""
    if not _comparable(old, card, parent) or any(
        c["portfolio"]["children"].get(asin, {}).get("parent_asin") != parent for c in (old, card)
    ):
        status = "归属、数据完整性或观察期不可比，保留原建议待核。"
    elif card["start"] <= old["end"]:
        status = "观察期仍重叠，等待不重叠的完整周期。"
    else:
        after = _value(card, parent)
        new = card["portfolio"]["parents"][parent]
        change = Decimal(str(new["profit"])) - Decimal(str(prior["profit"]))
        status = f"两个完整期间父体预估毛利变化 {change:+,.2f} {prior['currency']}，未归因为执行收益。"
    return {
        "run_id": run_id,
        "parent": parent,
        "asin": asin,
        "shop": card["name"],
        "advice": memo["advice"],
        "review": memo.get("review", ""),
        "before": _value(old, parent),
        "after": after,
        "status": status,
        "feedback": "、".join(dict.fromkeys(votes)) or "尚无对应反馈",
        "_ids": ids,
    }


def compare(scope, history, feedback):
    """只跟踪本轮试用内同一归属的重点建议。同期同建议去重，不沿用跨账号结果。"""
    current = {c["sid"]: c for c in scope["stores"] if c.get("portfolio") and c.get("owner")}
    latest = set()
    outcomes = {}
    for rid, old_scope in history:
        if (
            not old_scope
            or old_scope.get("trial") is not True
            or not old_scope.get("diagnostic_only")
            or old_scope.get("trial_until") != scope["trial_until"]
        ):
            continue
        for old in old_scope["stores"]:
            card = current.get(old["sid"])
            if not card or not old.get("portfolio") or not _same_shop(old, card) or old["end"] > card["end"]:
                continue
            if old["sid"] not in latest:
                latest.add(old["sid"])
                _changes(old, card)
            for parent, memo in old.get("inquiry", {}).get("watch", {}).items():
                if memo.get("run") or not memo.get("advice") or not memo.get("ids"):
                    continue
                key = (old["sid"], parent, memo["asin"], old["start"], old["end"], memo["advice"])
                if key in outcomes:
                    continue
                row = _outcome(f"lx:{rid}", old, card, parent, memo, feedback)
                if row:
                    outcomes[key] = row
    scope["outcomes"] = sorted(outcomes.values(), key=lambda row: not row["after"])


def prepare(scope):
    from app.services import lingxing_research

    try:
        _, feedback = lingxing_research._context()
        with closing(gateway.connect()) as db:
            rows = db.execute(
                "SELECT id,scope_json FROM lingxing_auto_runs WHERE status='done' "
                "AND json_extract(scope_json,'$.trial_until')=? ORDER BY started_at DESC",
                (scope["trial_until"],),
            )
            compare(scope, ((rid, json.loads(raw)) for rid, raw in rows), feedback)
    except (OSError, sqlite3.Error, TypeError, KeyError, ValueError, ArithmeticError):
        # 历史不完整不能冒充「没有异动」，也不能阻断本次查证。
        for card in scope["stores"]:
            card.pop("rolling_changes", None)
        scope["review_gap"] = "历史建议或反馈未核齐，暂停跨期比较。"


def rank(entries, cards):
    """同币种按父体亏损优先。不同币种各自排序、轮流展示，原排序用于同额及非亏损项。"""
    losses, rest = defaultdict(list), []
    for entry in entries:
        _, _, sid, parent, _, case, _ = entry
        card = cards[sid]
        p = card["portfolio"]["parents"][parent]
        currency, pnl = p["currency"], p["profit"]
        gross = Decimal(str(pnl)) + Decimal(str(p["ads"]))
        case["impact"] = (
            f"父体 {card['portfolio']['days']} 天预估毛利 {pnl:,.2f} {currency}，加回广告费后 {gross:,.2f} {currency}"
        )
        changes = card.get("rolling_changes", {}).get(parent, {}).get("notes")
        if changes:
            case["change"] = f"对比截至 {card['comparison_end']} 的滚动窗口，" + "，".join(changes)
        if pnl < 0:
            losses[currency].append((pnl, entry))
        else:
            rest.append(entry)
    ordered = []
    for currency, group in losses.items():
        for i, (_, entry) in enumerate(sorted(group, key=lambda pair: pair[0])):
            ordered.append((i, currency, entry))
    return [entry for _, _, entry in sorted(ordered)] + rest


def coverage(scope):
    cards = scope["stores"]
    covered = [c for c in cards if c.get("portfolio") and c.get("owner")]
    partial = sum(bool(c.get("partial_portfolio")) for c in covered)
    rows = [p for c in covered for p in c["portfolio"]["parents"].values()]
    scanned = [c for c in cards if c.get("sp_scanned")]
    lines = [
        f"本轮 {len(cards) + len(scope.get('skipped', []))} 家店铺，完整归属 {len(covered) - partial} 家，"
        f"部分归属 {partial} 家，共核实 {len(rows)} 个店铺父体。"
    ]
    if scanned:
        active = sum(c["active"] for c in scanned)
        mapped = sum(c["mapped"] for c in scanned)
        lines.append(f"已扫描店铺中，{active} 个有花费的 SP 活动有 {mapped} 个唯一匹配父体。未匹配花费不分摊。")
    else:
        lines.append("本次没有可核实的 SP 活动扫描结果。")
    hits = sum(p.get("source") == "父体" for p in rows)
    if scope.get("parent_count"):
        lines.append(f"已设置 {scope['parent_count']} 个父体目标 ACOS，本次匹配 {hits} 个。")
    for c in cards:
        lines.extend(f"{c['name']} · {msg}" for msg in dict.fromkeys(c.get("coverage_notes", [])))
    return lines


def present(scope, brief, cards, freeze, muted):
    cadence = scope["cadence"]
    daily = cadence == "daily"
    cases = brief["decisions"] + brief["tracking"]
    current = [row for row in cases if row["item_ids"]]
    losses = [row for row in current if cards[str(row["sid"])]["portfolio"]["parents"][row["parent"]]["profit"] < 0]
    top = {row["key"] for row in losses[:3]}
    alerts = []
    for row in current:
        if not row.get("change"):
            continue
        c = cards[str(row["sid"])]
        changes = c["rolling_changes"][row["parent"]]
        if row["key"] in top or changes["event"]:
            alerts.append(row["key"])
    selected = [row for row in brief["tracking"] if row["key"] in top]
    priority = selected
    if daily:
        priority = [row for row in brief["tracking"] if row["key"] in alerts]
        priority.extend(row for row in selected if row["key"] not in alerts)
    priority = priority[:3]
    if freeze:
        for row in current:
            card = cards[str(row["sid"])]
            if (
                row not in brief["decisions"]
                and row not in priority
                and not (row.get("restock") and row["asin"] in card.get("supply", {}))
            ):
                continue
            if daily and row["key"] not in alerts:
                continue
            memo = card.get("inquiry", {}).get("watch", {}).get(row["parent"])
            if memo:
                memo.update(advice=row["next"], review=row["review"])
    comparable = sum(row["parent"] in cards[str(row["sid"])].get("rolling_changes", {}) for row in current)
    if daily:
        monitor = (
            f"可与上次比较 {comparable}/{len(current)} 项，重点异动 {len(alerts)} 项。滚动期间可能重叠，仅作调查线索。"
            if comparable
            else "本次缺少可比异动依据，保留当前风险供复核。"
        )
        if not alerts and not scope.get("research", {}).get("analysis", {}).get("calls"):
            monitor += " 本次日巡未请求模型。"
    else:
        monitor = "优先核对同币种父体亏损，金额为预估毛利，不能直接计作可挽回收益。"
    if scope.get("review_gap"):
        brief["gaps"].append(scope["review_gap"])
    brief.update(
        cadence=cadence,
        coverage=coverage(scope),
        monitor=monitor,
        highlights=priority,
        alerts=alerts,
        next_daily=scope.get("next_daily", ""),
        outcomes=[
            {k: v for k, v in row.items() if k != "_ids"}
            for row in scope.get("outcomes", [])
            if not any(i in muted for i in row["_ids"])
        ],
    )
