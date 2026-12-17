"""库存页读链。领星外层和单据字段按 OpenAPI 契约构造，不触发正式查询。"""

import asyncio
from types import SimpleNamespace

import pytest

from app.services import inventory_supply as inv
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
    monkeypatch.setattr(inv.store_accounts, "primary", lambda: account)
    monkeypatch.setattr(inv.store_accounts, "is_multi", lambda: False)
    monkeypatch.setattr(stores, "_need_lingxing", lambda: None)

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
        if route == inv._AWD:
            assert params["wids"] == "6"
            return {"code": 0, "total": 0, "data": {"total": len(rows), "list": rows}}
        return {"code": 0, "data": rows, "total": len(rows)}

    monkeypatch.setattr(inv.gw, "call_openapi_read", read)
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
    assert run(inv.snapshot("transfers"))["sources"]["transfers"]["rows"][0]["order"] == "OWS1"


def test_cache_and_account_boundary(sources, monkeypatch):
    run(inv.snapshot())
    sources.calls.clear()
    run(inv.snapshot())
    assert not sources.calls
    sources.account.appid = "two"
    run(inv.snapshot())
    assert inv._PO in sources.calls
    monkeypatch.setattr(inv.store_accounts, "is_multi", lambda: True)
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

    monkeypatch.setattr(inv.gw, "call_openapi_read", read)
    monkeypatch.setattr(inv.store_accounts, "is_multi", lambda: False)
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
    read = inv.gw.call_openapi_read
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

    monkeypatch.setattr(inv.gw, "call_openapi_read", delayed)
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
        if route == inv._LISTING:
            assert params["is_delete"] == 0
            rows = [listing, dict(listing, seller_sku="B", fulfillment_channel_type="FBM")]
            return {"code": 0, "total": len(rows), "data": rows}
        assert route == inv._PERFORMANCE and params["summary_field"] == "msku"
        assert (date.fromisoformat(params["end_date"]) - date.fromisoformat(params["start_date"])).days == 89
        return {"code": 0, "data": {"total": 1, "list": [history]}}

    async def skip_delay(seconds):
        pass

    scope = run(inv.snapshot())["scope"]
    monkeypatch.setattr(inv.gw, "call_openapi_read", read)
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
