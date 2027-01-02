"""只读补货跟进。贯通历史窗口、查证、模型结果与回放。"""

from datetime import timedelta
import json
from copy import deepcopy

import pytest

from app.core import hub_settings
from app.services import lingxing_restock as rs, lingxing_brief as brief
from app.services.bi import warehouse
from test_ad_profit_specialist import product, analyze, store as _store
from test_lingxing_research import enabled as _enabled
from test_lingxing_brief import sample, stock_line

store = _store
enabled = _enabled
A, P = "EXAMPLE001", "EXAMPLE000"


@pytest.mark.parametrize("recent", [0, 1])
def test_sibling_stockout_prioritizes_demand_and_preserves_old_snapshot(recent):
    card = sample()
    children = card["portfolio"]["children"]
    other = "EXAMPLE002"
    children[A].update(units=recent, shortage=True, profit=3)
    children[other] = dict(children[A], units=0, profit=20)
    card["restock_history"] = {A: {"90": {"units": 92}}, other: {"90": {"units": 11}}}
    empty = {"identity": True, "available": 0, "shipped": 0, "receiving": 0, "share": 0, "total": 0, "working": 0}
    card["inquiry"] = {"stock": {A: dict(empty), other: dict(empty)}}

    def chosen():
        items = []
        brief.goods._card_items(card, items, set())
        assert len(items) == 1
        return next(f["value"] for f in items[0]["facts"] if f["label"] == "ASIN")

    assert chosen() == other
    card["restock_ranking"] = 2
    assert chosen() == A
    card["inquiry"]["stock"][A]["working"] = 5
    assert chosen() == other


def purchase():
    return {
        "purchase_currency": "CNY",
        "order_time": "2026-02-01 11:20:30",
        "status": 9,
        "item_list": [
            {
                "sku": "LOCAL",
                "fnsku": "SECRET",
                "msku": ["TEST-A"],
                "sid": 101,
                "is_delete": 0,
                "product_id": 7,
                "price": "15.2500",
                "quantity_entry": 45,
                "quantity_receive": 0,
            }
        ],
    }


@pytest.fixture
def scenario(store, enabled, monkeypatch):
    hub_settings.save({"lingxing_auto_report_days": 7, "lingxing_target_acos_override": 0})
    for offset in range(90):
        row = product(A, P, 6 if offset >= 30 else 2 if offset < 7 else -1)
        row.update(
            afn_fulfillable_quantity=0 if offset < 6 else 30,
            volume=0 if offset < 6 or offset == 12 else 2,
            amount=0 if offset < 6 or offset == 12 else 40,
            spend=1,
            promotion_discount=1 if offset == 15 else 0,
            promotion_amount=0,
        )
        warehouse.replace_day(101, str(store.day - timedelta(days=offset)), "USD", [row])
    snap = dict(
        stock_line(A), sku="LOCAL", msku="TEST-A", fnsku="SECRET", parent_asin=P, afn_inbound_working_quantity=0
    )
    po = purchase()
    other = deepcopy(po)
    other["order_time"] = ""
    other["status"] = -1
    other["item_list"][0].update(price="93.4567", quantity_entry=0, quantity_receive=88)
    db = {"stock": snap, "orders": [po, other]}

    async def req(route, params, **kw):
        if route == brief._STOCK:
            return {"code": 0, "data": {"list": [snap], "total": 1}}
        assert route == rs.lingxing_data.READ_DATASETS["asin_profit"]["route"]
        return {
            "code": 0,
            "data": {
                "records": [
                    {
                        "asin": A,
                        "sid": 101,
                        "currencyCode": "USD",
                        "dataDate": str(store.day),
                        "cgPrice": -15,
                        "cgTransportCosts": -1.45,
                    }
                ],
                "total": 1,
            },
        }

    async def orders(today):
        return db["orders"]

    async def directory(kind):
        return {4: "demo"}

    async def inventory(catalog, kind, names):
        assert catalog == {"101"}
        if kind != 1:
            return []
        return [
            {"sid": 101, "sku": "LOCAL", "fnsku": "SECRET", "product": 7, "available": 0, "transfer": 0, "pending": 0}
        ]

    async def awd(*args):
        return []

    monkeypatch.setattr(rs.lingxing_service, "call_openapi_read", req)
    monkeypatch.setattr(rs.inv, "purchase_rows", orders)
    monkeypatch.setattr(rs.inv, "_directory", directory)
    monkeypatch.setattr(rs.inv, "_inventory", inventory)
    monkeypatch.setattr(rs.inv, "_awd", awd)
    enabled.replies[0]["plan"][0]["tools"] = ["trend", "stock"]
    enabled.replies[1]["judgments"][0].update(
        verdict=rs.SMALL,
        sources=["supply", "trend"],
        finding="长期仍有需求但近期毛利承压。",
        advice="结合下一批同站货物评估小批量补货。",
    )
    return db


def test_priority_across_stores_uses_demand_before_sid(store, scenario):
    run, _, _ = analyze(store)
    card = run["scope"]["stores"][0]
    assert card["restock_ranking"] == 2
    lower_sid = deepcopy(card)
    lower_sid["sid"] = 10
    lower_sid["restock_history"][A]["90"]["units"] -= 1
    items = []
    for c in (lower_sid, card):
        brief.goods._card_items(c, items, set())
    b = brief.build({"stores": [lower_sid, card]}, items)
    assert [c["sid"] for c in b["tracking"]] == [101, 10]


def test_verified_supply_model_and_replay(store, scenario, enabled):
    run, rep, path = analyze(store)
    scope = run["scope"]
    b = rep["brief"]
    assert not b["decisions"] and store.host.get(path).json()["decision_count"] == 0
    assert b["analysis"]["status"] == "complete", b["analysis"]
    case = b["tracking"][0]
    r = case["restock"]
    assert r["source"] == "model" and r["verdict"] == rs.SMALL and r["product"] == "TEST-A"
    assert r["simulation"] and r["gaps"] and not run["proposals"] and not store.writes
    assert "15.2500" in str(r) and "93.4567" not in str(r)
    card = scope["stores"][0]
    w = card["restock_history"][A]
    assert w["90"]["days"] == 83 and w["90"]["regular"] == 164 and w["7"]["zero"] == 6
    assert card["supply"][A]["orders"]["pending"] == 0 and card["supply"][A]["costs"]["transport"] == "-1.45"
    assert card["inquiry"]["watch"][P]["restock"] == rs.SMALL
    assert (
        len(enabled.requests) == 2 and "SECRET" not in str(enabled.requests) and "TEST-A" not in str(enabled.requests)
    )
    assert json.loads(enabled.requests[0].prompt.splitlines()[-1])["required"] == ["C1"]
    assert "补货选项" in enabled.requests[1].prompt
    assert store.host.get(path).json()["report"]["brief"] == b
    _, latest, _ = analyze(store)
    r2 = latest["brief"]["tracking"][0]["restock"]
    assert r2["source"] == "rules" and r2["verdict"] == rs.SMALL and len(enabled.requests) == 2
    assert latest["brief"]["analysis"]["calls"] == 0


@pytest.mark.parametrize(
    "fault", ["mismatch", "double", "po", "cross", "forged", "no_ref", "missing", "wrong_parent", "claim", "working"]
)
def test_reject_unverified_or_overclaimed(store, scenario, enabled, fault):
    if fault == "mismatch":
        scenario["stock"]["fnsku"] = "different"
    if fault == "double":
        scenario["stock"]["share_type"] = 1
    if fault == "po":
        po = scenario["orders"][0]
        po["status"] = 2
        po["item_list"][0]["quantity_receive"] = 77
    if fault == "working":
        scenario["stock"]["afn_inbound_working_quantity"] = 5
    if fault == "cross":
        scenario["orders"][0]["item_list"][0]["sid"] = 0
    if fault == "forged":
        enabled.replies[1]["judgments"][0]["verdict"] = rs.NORMAL
    if fault == "no_ref":
        enabled.replies[1]["judgments"][0]["sources"] = ["stock"]
    if fault == "claim":
        enabled.replies[1]["judgments"][0]["advice"] = "建议下单 7 件"
    if fault in ("missing", "wrong_parent"):
        day = store.day - timedelta(days=69)
        warehouse.replace_day(101, str(day), "USD", [] if fault == "missing" else [product(A, "EXAMPLE009", 3)])
    run, rep, _ = analyze(store)
    b = rep["brief"]
    case = b["tracking"][0]
    assert not b["decisions"] and case["restock"]["source"] == "rules" and not run["proposals"] and not store.writes
    expected = (
        rs.SMALL if fault in ("forged", "no_ref", "claim") else rs.WAIT if fault in ("po", "working") else rs.UNKNOWN
    )
    assert case["restock"]["verdict"] == expected
    assert not case.get("judgment")


def test_out_of_stock_week_remains_visible(store, scenario, enabled):
    row = product(A, P, 0)
    row.update(afn_fulfillable_quantity=0, volume=0, spend=0, amount=0)
    warehouse.replace_day(101, str(store.day - timedelta(days=6)), "USD", [row])
    _, rep, _ = analyze(store)
    b = rep["brief"]
    assert not b["decisions"] and b["tracking"][0]["restock"]["product"] == "TEST-A"


def test_directions_and_previous(store, scenario, enabled):
    run, _, _ = analyze(store)
    card = run["scope"]["stores"][0]
    outcomes = card["restock_history"][A]
    card["supply"][A]["orders"]["unplaced"] = 0
    prior = {"restock": rs.SMALL, "end": "2026-01-02", "asin": A}
    for w in outcomes.values():
        w["profit"] = 100
    item = rs.evaluate(card, A, prior)
    assert item["verdict"] == rs.NORMAL and "小批量" in item["previous"]
    for w in outcomes.values():
        w["profit"] = -500
    assert rs.evaluate(card, A, prior)["verdict"] == rs.STOP
    outcomes["90"]["ads"] = 501
    assert rs.evaluate(card, A, prior)["verdict"] == rs.WAIT
