"""只读经营简报：原报告、网关边界和下一次周检。"""

import asyncio
import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from app.core import hub_settings
from app.services import lingxing_brief as brief, lingxing_service as gateway
from app.services import lingxing_products as goods
from app.services.bi import warehouse
from test_ad_profit_specialist import analyze, product, store as _store

store = _store


def sale_line(a, d, qty, kind="退款"):
    return {
        "asin": a,
        "after_time": d + " 09:00:00",
        "item_identifier": "detail-1",
        "after_type": kind,
        "after_quantity": qty,
        "refund_amount_number": "-22.00",
        "buyers_note": "private-note",
    }


def stock_line(a, sid=101):
    return {
        "asin": a,
        "sid": sid,
        "afn_fulfillable_quantity": 0,
        "afn_inbound_shipped_quantity": 0,
        "afn_inbound_receiving_quantity": 0,
        "total_fulfillable_quantity": 0,
        "share_type": 0,
    }


def test_real_report_order_dedup_read_only(store, monkeypatch):
    hub_settings.save({"lingxing_profit_trial": True, "lingxing_target_acos_override": 0})
    a = "EXAMPLE001"
    row = product(a, "EXAMPLE000", -64)
    row.update(return_count=10, return_goods_count=2, afn_fulfillable_quantity=19)
    day = str(store.day)
    warehouse.replace_day(101, day, "USD", [row])
    refund = sale_line(a, day, 10)
    ret = sale_line(a, day, 1, "退货")
    ret.update(md5_v3="line_a", after_reason="UNDELIVERABLE_UNKNOWN")
    rows = [
        {
            "sid": 101,
            "amazon_order_id": "sensitive-order",
            "total_refund_amount_currency_code": "$",
            "item_list": [
                refund,
                ret,
                {**ret, "md5_v3": "line_b"},
                sale_line(a, str(store.day + timedelta(days=1)), 5),
                sale_line("EXAMPLE888", day, 3),
            ],
        }
    ]
    calls = []

    async def read(route, params, **kwargs):
        assert route == brief._AFTER and kwargs == {"caller": "profit_brief"}
        assert (
            params["sid"] == "101"
            and params["start_date"] == day
            and params["end_date"] == str(store.day + timedelta(days=1))
        )
        calls.append(route)
        return {"code": 0, "total": 1, "data": rows}

    monkeypatch.setattr(gateway, "call_openapi_read", read)
    run, report, url = analyze(store)
    snap = report["brief"]
    assert report["verdict"] == "ok" and not snap["decisions"] and snap["checked"] == 1
    case = snap["tracking"][0]
    assert "1 笔订单退款 10 件" in case["summary"] and "2 件标为无法配送" in case["summary"]
    assert store.host.get(url).json()["decision_count"] == 0
    assert store.host.get(url).json()["report"]["brief"] == snap
    assert len(calls) == 1 and not run["proposals"] and not store.prompts and not store.writes
    assert "private-note" not in json.dumps(run) and "sensitive-order" not in json.dumps(run)


def sample(sid=101):
    asin, parent = "EXAMPLE001", "EXAMPLE000"
    row = {
        "profit": 19,
        "amount": 50,
        "ads": 3,
        "stock": 0,
        "units": 5,
        "days": 7,
        "refunds": 0,
        "returns_n": 0,
        "parent_asin": parent,
        "kind": "",
    }
    group = {
        "parent": parent,
        "profit": 19,
        "currency": "USD",
        "members": "test",
        "old": {"profit": 10},
        "ads": 3,
        "margin": 0.38,
    }
    return {
        "sid": sid,
        "owner": {"seller": str(sid)},
        "start": "2026-11-03",
        "end": "2026-11-09",
        "currency": "CAD",
        "name": "demo",
        "portfolio": {"parents": {parent: group}, "children": {asin: row}, "floor": 0, "days": 7},
        "active": 0,
    }


def render(cards, freeze=False, muted=None):
    items = []
    for card in cards:
        goods._card_items(card, items, set())
    return brief.build(
        {"stores": cards}, [i for i in items if i["id"] not in (muted or {})], freeze=freeze, muted=muted
    )


@pytest.fixture
def inventory(monkeypatch):
    row = stock_line("EXAMPLE001")

    async def read(route, params, **kwargs):
        assert route == brief._STOCK
        return {"code": 0, "total": 0, "data": {"total": 1, "list": [{**row, "sid": params["sid"]}]}}

    monkeypatch.setattr(gateway, "call_openapi_read", read)
    return row


def run(card, last=None):
    if last:
        start = datetime.fromisoformat(last["end"]) + timedelta(days=1)
        card.update(start=str(start.date()), end=str((start + timedelta(days=6)).date()))
    asyncio.run(brief.investigate(card, ("prev", last) if last else None, 0))
    return render([card], True)


def test_priority_and_no_stale_repeats(inventory):
    cards = [sample(s) for s in range(101, 106)]
    for c in cards:
        run(c)
    digest = render(cards, True)
    assert len(digest["decisions"]) == 3 and len(digest["tracking"]) == 2
    prev = cards[0]
    repeat = sample()
    assert run(repeat, prev)["tracking"][0]["repeat"]
    assert not render([repeat])["decisions"]
    worsening = sample()
    worsening["portfolio"]["parents"]["EXAMPLE000"]["profit"] = 12
    assert len(run(worsening, repeat)["decisions"]) == 1
    assert not run(sample(102), prev)["decisions"][0]["repeat"]
    changed = sample()
    changed["portfolio"]["parents"]["EXAMPLE000"]["members"] = "split"
    assert not run(changed, prev)["tracking"][0]["repeat"]
    inventory["afn_inbound_shipped_quantity"] = 12
    assert "在途" in run(sample(), prev)["tracking"][0]["title"]


def test_recheck_missing_resolved_and_mute(inventory):
    prev = sample()
    d = run(prev)
    ids = d["decisions"][0]["item_ids"]
    c = sample()
    c["portfolio"]["children"]["EXAMPLE001"]["stock"] = 9
    assert run(c, prev)["tracking"]
    inventory.update(afn_fulfillable_quantity=10, total_fulfillable_quantity=10)
    assert run(c, prev)["archived"]
    assert not render([c], muted=ids)["archived"]
    c["portfolio"]["children"]["EXAMPLE001"]["days"] = 5
    assert run(c, prev)["tracking"]
    inventory["afn_fulfillable_quantity"] = None
    assert run(sample(), prev)["tracking"]


@pytest.mark.parametrize("bad", ["sid", "total", "duplicate", "empty", "late", "service", "field", "account"])
def test_incomplete_cannot_force_decision_or_archive(monkeypatch, bad):
    async def read(route, params, **kw):
        if bad == "late":
            pytest.fail("截止后不得读明细")
        if bad == "service":
            raise gateway.LingXingError("internal")
        row = stock_line("EXAMPLE001", 102 if bad == "sid" else 101)
        if bad == "field":
            row.pop("afn_inbound_shipped_quantity")
        rows = [row, row] if bad == "duplicate" else [] if bad == "empty" else [row]
        return {
            "code": 0,
            "_account_errors": bad == "account",
            "data": {"total": 0 if bad == "total" else len(rows), "list": rows},
        }

    monkeypatch.setattr(gateway, "call_openapi_read", read)
    c = sample()
    asyncio.run(brief.investigate(c, None, 1 if bad == "late" else 0))
    result = render([c])
    assert result["gaps"] and result["tracking"] and not result["decisions"] and not result["archived"]
    assert "internal" not in str(result)


def test_after_quantity_mismatch_and_duplicate():
    c = sample()
    a = "EXAMPLE001"
    c["portfolio"]["children"][a]["refunds"] = 2
    line = sale_line(a, c["end"], 1)
    order = {"amazon_order_id": "test", "total_refund_amount_currency_code": "$", "item_list": [line]}
    assert "gap" in brief._returns(c, [order], {a})[a]
    assert "gap" in brief._returns(c, [order, order], {a})[a]


def test_old_snapshot_and_tracked_parent_with_multiple_signals(inventory):
    c = sample()
    assert render([c])["gaps"] and not render([c])["decisions"]
    v = deepcopy(c["portfolio"]["children"]["EXAMPLE001"])
    v.update(profit=-25, kind=goods.COST)
    c["portfolio"]["children"]["EXAMPLE002"] = v
    case = run(c)
    assert case["checked"] == 1 and case["total"] == 2
    assert len((case["tracking"] + case["decisions"])[0]["item_ids"]) == 2


def test_ad_decision_requires_target_and_persistent_loss(inventory):
    c = sample()
    v = c["portfolio"]["children"]["EXAMPLE001"]
    v.update(profit=-5, ads=18, kind=goods.AD, stock=18)
    p = c["portfolio"]["parents"]["EXAMPLE000"]
    p.update(profit=-5, ads=18, sp={"count": 1, "spend": 15, "sales": 20}, target=0.30, old={"profit": -9})
    c["risks"] = [{"tier": "优先复核", "parent": "EXAMPLE000"}]
    inventory.update(afn_fulfillable_quantity=11, total_fulfillable_quantity=11)
    assert "广告" in run(c)["decisions"][0]["title"]
    p["target"] = None
    assert not run(c)["decisions"]
    p.update(target=0.30, profit=35)
    v["kind"] = goods.HALO
    assert run(c)["archived"]


def test_next_check_is_limited():
    now = datetime(2026, 11, 3, 9, tzinfo=timezone.utc)
    assert not brief.next_check(now, (0, 9, 0), 0, False)
    assert "无后续" in brief.next_check(now, (0, 9, 0), int(now.timestamp()) + 1, True)
    assert "北京时间" in brief.next_check(now, (0, 9, 0), 0, True)


def test_same_window_rechecks_without_suppressing_decision(inventory):
    first = sample()
    run(first)
    current = sample()
    asyncio.run(brief.investigate(current, ("prev", first), 0))
    assert not render([current])["decisions"][0]["repeat"]


def test_missing_item_list_isolated_by_exact_asin():
    c = sample()
    a, b = "EXAMPLE001", "EXAMPLE002"
    children = c["portfolio"]["children"]
    children[a]["refunds"] = 2
    children[b] = deepcopy(children[a])
    row = {
        "amazon_order_id": "demo",
        "total_refund_amount_currency_code": "$",
        "item_list": [sale_line(a, c["end"], 2)],
    }
    failed = {"asin": b, "item_list": []}
    results = brief._returns(c, [failed, row], {a, b})
    assert results[a]["orders"] == 1 and results[a]["refunds"] == 2 and "gap" in results[b]
    assert "gap" in brief._returns(c, [row, {"asin": a, "item_list": []}], {a})[a]
    with pytest.raises(ValueError):
        brief._returns(c, [row, {"item_list": []}], {a})
