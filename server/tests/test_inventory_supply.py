"""库存页读链。领星外层和单据字段按 OpenAPI 契约构造，不触发正式查询。"""

import asyncio
from types import SimpleNamespace

import pytest

from app.services import inventory_data as shared, inventory_supply as inv
from app.services import lingxing_openapi as openapi
from app.services.auto_reports import stores
from app.services.store_insights_service import _inventory_row


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def sources(monkeypatch):
    cache = {}
    calls = []
    account = SimpleNamespace(enabled=True, configured=True, host="example", appid="one")
    monkeypatch.setattr(shared.store_accounts, "primary", lambda: account)
    monkeypatch.setattr(shared.store_accounts, "is_multi", lambda: False)
    monkeypatch.setattr(stores, "_need_lingxing", lambda: None)
    monkeypatch.setattr(shared.gw, "is_master_enabled", lambda: True)

    def save(dataset, key, params, rows):
        cache[dataset, key] = {"synced_at": "2026-12-17T12:00:00Z", "payload": rows}
        return cache[dataset, key]["synced_at"]

    monkeypatch.setattr(inv.data, "_cache_get", lambda dataset, key, ttl: cache.get((dataset, key)))
    monkeypatch.setattr(inv.data, "_cache_put", save)

    async def sellers(dataset, params, **kw):
        assert dataset == "sellers" and kw["force"]
        return {"rows": [{"sid": 10, "name": "US"}], "cached": False}

    monkeypatch.setattr(inv.data, "fetch_dataset", sellers)
    basic = {
        "hash_id": "group",
        "node_type": 3,
        "data_type": 2,
        "sid": "10",
        "asin": "AS",
        "msku_fnsku_list": [{"msku": "A", "fnsku": "F"}],
        "sync_time": "2026-12-17 12:00:00",
    }
    line = {"basic_info": basic, "item_list": [], "scm_quantity_info": {"sc_quantity_purchase_shipping": 60}}
    product = {"sku": "local", "product_id": 7, "fnsku": "F"}
    order = {
        "status": 2,
        "order_sn": "PO1",
        "item_list": [
            dict(
                **product,
                id=5,
                wid=1,
                sid="10",
                quantity_real=90,
                quantity_receive=60,
                quantity_entry=30,
                quantity_return=0,
                quantity_exchange=0,
                is_delete=0,
            )
        ],
    }
    stocks = {1: "甲工厂仓库", 3: "海外", 6: "美国 AWD"}
    stock = dict(**product, product_valid_num=10, product_lock_num=2, quantity_receive="60", seller_id="10")
    awd = dict(
        **product,
        seller_sku="A",
        asin="AS",
        wname=stocks[6],
        sid=10,
        available_distributable_quantity=120,
        reserved_distributable_quantity=13,
        awd_quantity_shipped=300,
        awd_actual_quantity_shipped=80,
        awd_to_fba_quantity_shipped=20,
    )
    po = [order, dict(order, status=9, order_sn="OLD"), dict(order, status=-1, order_sn="VOID")]
    fixtures = {
        inv._PO: po,
        inv._FBA_SHIPMENTS: [
            {
                "sid": 10,
                "shipment_id": "FBA1",
                "shipment_status": "CLOSED",
                "is_awd": 1,
                "is_closed": 0,
                "ship_to_address": "private",
                "item_list": [dict(**product, msku="A", asin="AS", quantity_shipped="40", quantity_received=20)],
            }
        ],
        inv._AWD_PLANS: [
            {
                "sid": 10,
                "orderId": "PLAN",
                "status": "CONFIRMED",
                "awdShipmentVOS": [
                    {
                        "sid": 10,
                        "orderId": "PLAN",
                        "stockOrderId": "OWS1",
                        "stockOrderIdList": ["OWS1"],
                        "shipmentId": "STAR1",
                        "status": "CREATED",
                    }
                ],
            }
        ],
        inv._AWD: [awd],
        stores._RESTOCK_ROUTE: [line],
        inv._OWS: [
            {
                "r_wid": 6,
                "status": 50,
                "is_delete": 0,
                "overseas_order_no": "OWS1",
                "products": [dict(**product, sid="10", stock_num=120, receive_num=40)],
            }
        ],
    }

    async def read(route, params, **kw):
        calls.append(route)
        assert openapi.classify_route(route) == "read" and kw["caller"] == "inventory_supply"
        if route == inv._WAREHOUSES:
            k = params["type"]
            rows = [{"wid": k, "name": stocks[k], "type": k, "is_delete": "0"}]
        elif route == inv._STOCK:
            rows = [dict(stock, wid=int(params["wid"]))]
        else:
            rows = fixtures[route]
        if route == inv._FBA_SHIPMENTS:
            assert params["sid"] == "10" and params["length"] == 100
            return {"code": 0, "total": len(rows), "data": {"list": rows}}
        if route == inv._AWD_PLANS:
            assert params["sidList"] == [10] and params["dateType"] == 2
            if calls.count(route) % 4 != 1:
                rows = []
            return {"code": 0, "data": {"current": params["page"], "total": len(rows), "records": rows}}
        if route == inv._AWD:
            assert params["wids"] == "6"
            return {"code": 0, "total": 0, "data": {"total": len(rows), "list": rows}}
        return {"code": 0, "data": rows, "total": len(rows)}

    monkeypatch.setattr(shared.gw, "call_openapi_read", read)
    return SimpleNamespace(fixtures=fixtures, stock=stock, names=stocks, calls=calls, account=account)


def test_separate_sources_and_direction(sources):
    batch = run(inv.snapshot())
    assert not batch["warnings"]
    src = batch["sources"]
    assert inv._OWS not in sources.calls
    assert sources.calls.count(inv._WAREHOUSES) == 3
    assert src["local"]["rows"][0]["factory"] and src["local"]["rows"][0]["available"] == 10
    assert not src["overseas"]["rows"][0]["factory"]
    (awd,) = src["awd"]["rows"]
    assert [awd[k] for k in ("available", "inbound", "marked", "reserved", "to_fba")] == [120, 80, 300, 13, 20]
    (po,) = src["orders"]["rows"]
    assert (po["order"], po["ordered"], po["received"], po["pending"]) == ("PO1", 90, 30, 60)
    (main,) = src["restock"]["rows"]
    assert main["ordered"] == 60 and not main["trusted"]
    assert all(x["quantity"] is None for x in main["directions"])
    batch = run(inv.snapshot("transfers"))
    assert not batch["warnings"]
    (transfer,) = batch["sources"]["transfers"]["rows"]
    assert (transfer["order"], transfer["shipment"], transfer["status"]) == ("OWS1", "STAR1", "CREATED")
    (ship,) = batch["sources"]["shipments"]["rows"]
    assert ship == {
        "sid": 10,
        "msku": "A",
        "asin": "AS",
        "fnsku": "F",
        "sku": "local",
        "sent": 40,
        "received": 20,
        "shipment": "FBA1",
        "status": "CLOSED",
        "from_awd": True,
    }
    sources.calls.clear()
    assert run(inv.snapshot("transfers")) == batch
    assert not sources.calls


def test_cache_and_account_boundary(sources, monkeypatch):
    run(inv.snapshot())
    sources.calls.clear()
    run(inv.snapshot())
    assert not sources.calls
    sources.account.appid = "two"
    run(inv.snapshot())
    assert inv._PO in sources.calls
    monkeypatch.setattr(shared.store_accounts, "is_multi", lambda: True)
    with pytest.raises(ValueError):
        run(inv.snapshot())


def test_duplicate_page_never_replaces_verified_snapshot(sources):
    run(inv.snapshot())
    sources.fixtures[inv._PO].append(sources.fixtures[inv._PO][0])
    result = run(inv.snapshot(force=True))
    assert result["sources"]["orders"]["stale"] and len(result["sources"]["orders"]["rows"]) == 1
    assert not result["sources"]["awd"]["stale"]
    assert "旧记录" in result["warnings"][0]


def test_unknown_never_zero_or_factory(sources):
    sources.names[1] = "销售退货仓"
    sources.stock["product_valid_num"] = None
    sources.fixtures[inv._AWD][0]["sid"] = 11
    line = sources.fixtures[inv._PO][0]["item_list"][0]
    line.pop("quantity_receive")
    result = run(inv.snapshot())["sources"]
    assert not result["awd"]["rows"]
    (local,) = result["local"]["rows"]
    assert not local["factory"] and local["available"] is None
    assert result["orders"]["rows"][0]["pending"] is None


@pytest.mark.parametrize("fault", ["missing", "count", "duplicate", "account"])
def test_incomplete_or_mixed_pages_are_rejected(monkeypatch, fault):
    async def read(route, params, **kw):
        off = params["offset"]
        if off == 0:
            return {"code": 0, "data": [{"key": "a"}], "total": 2}
        return {
            "code": 0,
            "data": [] if fault == "missing" else [{"key": "a" if fault == "duplicate" else "b"}],
            "total": 3 if fault == "count" else 2,
            "_account_errors": ["x"] if fault == "account" else [],
        }

    monkeypatch.setattr(shared.gw, "call_openapi_read", read)
    monkeypatch.setattr(shared.store_accounts, "is_multi", lambda: False)
    with pytest.raises(ValueError):
        run(inv._pages(inv._PO, {}, lambda r: r["key"], size=1))


def test_fba_identity_and_inbound():
    r = _inventory_row(
        {
            "msku": "Y",
            "fnsku": "A",
            "sku": "S",
            "afn_fulfillable_quantity": 0,
            "fulfillment_channel_name": "fba",
            "reserved_customerorders": "5",
            "reserved_fc_transfers": 13,
            "reserved_fc_processing": 1,
            "afn_researching_quantity": None,
            "afn_inbound_shipped_quantity": 120,
            "afn_inbound_receiving_quantity": 0,
            "afn_inbound_working_quantity": 0,
        },
        {"sid": 9, "name": "US", "currency": "USD"},
        target_days=60,
        warn_days=21,
    )
    assert r["status"] == "out" and r["restock"] is None
    assert [r[k] for k in ("channel", "customer_orders", "transferring", "processing", "researching")] == [
        "FBA",
        5,
        13,
        1,
        None,
    ]
    assert (r["fnsku"], r["sku"], r["inbound_parts"]["shipped"], r["inbound"]) == ("A", "S", 120, 120)


def test_admin_only_and_no_tool_invocation(sources):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.core.security import require_admin
    from app.routers.store_insights import router
    from app.services.capabilities import table

    app = FastAPI()
    app.include_router(router, prefix="/api/store")
    path = "/api/store/inventory/supply"
    assert table.NOTES["GET", path].risk == "R4"
    with TestClient(app) as client:
        assert client.get(path).status_code in (401, 403)
        assert not sources.calls
        app.dependency_overrides[require_admin] = lambda: "test"
        assert client.get(path, params={"part": "write"}).status_code == 422
        assert client.get(path).json()["sources"]["orders"]["rows"][0]["pending"] == 60


def test_unassigned_and_out_of_scope(sources):
    sources.stock["seller_id"] = "0"
    result = run(inv.snapshot())
    assert result["sources"]["local"]["rows"][0]["sid"] == 0
    sources.stock["seller_id"] = "999"
    assert not run(inv.snapshot(force=True))["sources"]["local"]["rows"]


def test_shared_inventory_endpoint_waits_for_previous_response(sources, monkeypatch):
    # 同一次页面加载会分别查本地、海外和 AWD 仓。同一路由未返回时再请求会触发限流。
    read = shared.gw.call_openapi_read
    active = set()
    overlaps = []
    kinds = []

    async def delayed(route, params, **kw):
        if route in active:
            overlaps.append(route)
        active.add(route)
        if route == inv._STOCK:
            kinds.append(params["wid"])
        try:
            await asyncio.sleep(0.001)
            return await read(route, params, **kw)
        finally:
            active.discard(route)

    monkeypatch.setattr(shared.gw, "call_openapi_read", delayed)
    result = run(inv.snapshot())
    assert not overlaps
    assert sorted(kinds) == ["1", "3", "6"]
    assert not result["warnings"]
    assert result["sources"]["locks"]["rows"][0]["locked"] == 2


def test_demand_by_seller_msku_and_cache(sources, monkeypatch):
    from datetime import date

    listing = {
        "sid": 10,
        "is_delete": 0,
        "asin": "AS",
        "fnsku": "FX",
        "seller_sku": "A",
        "fulfillment_channel_type": "FBA",
        "afn_fulfillable_quantity": 0,
        "status": 0,
        "thirty_volume": "4",
    }
    history = {
        "sids": [10],
        "asins": [{"sid": 10, "asin": "AS"}],
        "price_list": [{"sid": 10, "seller_sku": "A", "volume": "7"}],
        "volume": 7,
    }
    calls = []

    async def read(route, params, **kw):
        assert openapi.classify_route(route) == "read" and kw["caller"] == "inventory_supply"
        assert params["sid"] == "10" and params["offset"] == 0
        calls.append(route)
        if route == shared._LISTING:
            assert params["is_delete"] == 0
            rows = [listing, dict(listing, seller_sku="B", fulfillment_channel_type="FBM")]
            return {"code": 0, "total": len(rows), "data": rows}
        assert route == inv._PERFORMANCE and params["summary_field"] == "msku"
        assert (date.fromisoformat(params["end_date"]) - date.fromisoformat(params["start_date"])).days == 89
        return {"code": 0, "data": {"total": 1, "list": [history]}}

    async def skip_delay(seconds):
        pass

    scope = run(inv.snapshot())["scope"]
    monkeypatch.setattr(shared.gw, "call_openapi_read", read)
    monkeypatch.setattr(inv.asyncio, "sleep", skip_delay)
    batch = run(inv.snapshot("demand"))
    assert batch["scope"] == scope and not batch["warnings"]
    (link,) = batch["sources"]["listings"]["rows"]
    assert (link["status"], link["sales30"], link["condition"], link["available"]) == (0, 4, None, 0)
    assert batch["sources"]["history"]["rows"] == [{"sid": 10, "msku": "A", "asin": "AS", "sales90": 7}]
    assert run(inv.snapshot("demand")) == batch and len(calls) == 2

    # 跨店混入、合并销量都不能冒充该 MSKU 的新结果。
    history["sids"] = [11]
    listing["sid"] = 11
    stale = run(inv.snapshot("demand", force=True))
    assert len(stale["warnings"]) == 2 and all(s["stale"] for s in stale["sources"].values())
    assert stale["sources"]["history"]["rows"] == batch["sources"]["history"]["rows"]
    history["sids"] = [10]
    history["price_list"].append({"sid": 10, "seller_sku": "B", "volume": "0"})
    listing.update(sid=10, thirty_volume=None)
    mixed = run(inv.snapshot("demand", force=True))["sources"]
    assert mixed["history"]["stale"] and not mixed["listings"]["stale"]
    assert mixed["listings"]["rows"][0]["sales30"] is None


@pytest.mark.parametrize("fault", ["duplicate", "scope", "bad_total", "unavailable", "missing_status", "bad_awd"])
def test_shipment_sources_fail_independently(sources, monkeypatch, fault):
    original = shared.gw.call_openapi_read

    async def fast(_):
        pass

    async def read(route, params, **kw):
        body = await original(route, params, **kw)
        if route == inv._FBA_SHIPMENTS and fault == "bad_total":
            body["total"] += 1
        if route == inv._AWD_PLANS and fault == "unavailable":
            raise shared.gw.LingXingError("offline")
        return body

    monkeypatch.setattr(inv.asyncio, "sleep", fast)
    monkeypatch.setattr(shared.gw, "call_openapi_read", read)
    shipment = sources.fixtures[inv._FBA_SHIPMENTS][0]
    leg = sources.fixtures[inv._AWD_PLANS][0]["awdShipmentVOS"][0]
    if fault == "duplicate":
        shipment["item_list"] *= 2
    if fault == "scope":
        shipment["sid"] = 999
    if fault == "missing_status":
        leg.pop("status")
    if fault == "bad_awd":
        leg["sid"] = 999
    result = run(inv.snapshot("transfers"))
    fba, awd = (result["sources"][k] for k in ("shipments", "transfers"))
    assert fba["stale"] == (fault in ("duplicate", "scope", "bad_total"))
    assert bool(fba["rows"]) != fba["stale"]
    assert awd["status_stale"] == (fault in ("unavailable", "bad_awd"))
    assert awd["rows"][0]["sent"] == 120
    if fault in ("missing_status", "bad_awd", "unavailable"):
        assert not awd["rows"][0].get("status")


def test_cancelled_shipments_without_lines_do_not_block_other_shipments(sources, monkeypatch):
    async def fast(_):
        pass

    monkeypatch.setattr(inv.asyncio, "sleep", fast)
    rows = sources.fixtures[inv._FBA_SHIPMENTS]
    rows.append({"shipment_id": "FBA2", "sid": rows[0]["sid"], "shipment_status": "CANCELLED"})
    fba = run(inv.snapshot("transfers"))["sources"]["shipments"]
    assert not fba["stale"]
    assert [r["shipment"] for r in fba["rows"]] == ["FBA1"]


def test_ambiguous_awd_links_and_failed_refresh_do_not_reuse_old_confirmation(sources, monkeypatch):
    async def fast(_):
        pass

    monkeypatch.setattr(inv.asyncio, "sleep", fast)
    legs = sources.fixtures[inv._AWD_PLANS][0]["awdShipmentVOS"]
    legs[0]["status"] = "CLOSED"
    first = run(inv.snapshot("transfers"))
    assert first["sources"]["transfers"]["rows"][0]["status"] == "CLOSED"
    legs.append(dict(legs[0], shipmentId="STAR2"))
    second = run(inv.snapshot("transfers", force=True))
    assert not second["sources"]["transfers"]["rows"][0].get("status")
    legs.pop()
    legs[0]["stockOrderIdList"].append("OWS2")
    assert not run(inv.snapshot("transfers", force=True))["sources"]["transfers"]["rows"][0].get("status")
    legs[0]["stockOrderIdList"].pop()
    run(inv.snapshot("transfers", force=True))
    legs[0]["sid"] = 11
    result = run(inv.snapshot("transfers", force=True))
    assert result["warnings"] and result["sources"]["transfers"]["status_stale"]
    assert not result["sources"]["transfers"]["rows"][0].get("status")


def test_coverage_shares_demand_and_matches_exact_station(sources, monkeypatch):
    """并发请求只翻一遍 Listing。即使同名跨站、旧缓存或 FNSKU 不符也不能套销量。"""
    from datetime import datetime, timezone
    from app.services import store_insights_service as si

    sample = {
        "sid": 10, "msku": "A", "asin": "AS", "fnsku": "FX", "fulfillment_channel_name": "FBA",
        "afn_fulfillable_quantity": 7, "afn_inbound_shipped_quantity": 0, "afn_inbound_receiving_quantity": 0,
        "afn_inbound_working_quantity": 0, "afn_reserved_quantity": 0, "afn_unsellable_quantity": 0,
        "historical_days_of_supply": "53",
    }
    listing = {"sid": 10, "seller_sku": "A", "asin": "AS", "fnsku": "FX", "is_delete": 0,
               "fulfillment_channel_type": "FBA", "thirty_volume": 42}
    calls = []

    async def fetch(dataset, params, **kwargs):
        if dataset == "sellers":
            return {"rows": [{"sid": 10, "name": "US"}]}
        assert dataset == "fba_stock" and params["sid"] == "10"
        return {"rows": [sample], "synced_at": datetime.now(timezone.utc).isoformat()}

    async def read(route, params, **kwargs):
        if route == inv._PERFORMANCE:
            return {"code": 0, "data": {"list": [], "total": 0}}
        assert route == shared._LISTING and params["sid"] == "10"
        calls.append(route)
        return {"code": 0, "data": [listing], "total": 1}

    async def concurrent():
        return await asyncio.gather(si.inventory(force=True), inv.snapshot("demand", force=True))

    async def skip_delay(_):
        pass

    monkeypatch.setattr(inv.data, "fetch_dataset", fetch)
    monkeypatch.setattr(inv.data, "_cache_put", lambda *a: datetime.now(timezone.utc).isoformat())
    monkeypatch.setattr(shared.gw, "call_openapi_read", read)
    monkeypatch.setattr(inv.asyncio, "sleep", skip_delay)
    batch, demand = run(concurrent())
    assert len(calls) == 1 and demand["sources"]["listings"]["rows"][0]["sales30"] == 42
    row = batch["rows"][0]
    assert (row["daily_sales"], row["cover_days"], row["restock"], row["status"]) == (1.4, 5, 77, "low")
    assert batch["summary"]["low"] == batch["stores"][0]["low"] == 1
    for field, wrong in (("sid", 11), ("seller_sku", "a"), ("asin", "AS2"), ("fnsku", "FY"),
                         ("fulfillment_channel_type", "FBM"), ("thirty_volume", None)):
        original, listing[field] = listing[field], wrong
        row = run(si.inventory(force=True))["rows"][0]
        assert row["cover_days"] is None and row["status"] == "unknown" and row["restock"] is None
        listing[field] = original

    for stale, stamp in ((True, datetime.now(timezone.utc).isoformat()), (False, "2020-01-01T00:00:00Z")):
        async def prior(*args, _bad=stale, _ts=stamp, **kw):
            return {**demand["sources"]["listings"], "stale": _bad, "synced_at": _ts}

        monkeypatch.setattr(shared, "listing_source", prior)
        row = run(si.inventory(force=True))["rows"][0]
        assert row["daily_sales"] is None and row["cover_days"] is None and row["restock"] is None
