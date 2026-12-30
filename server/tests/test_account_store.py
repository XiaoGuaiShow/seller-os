"""同号店铺和活动在同一进程中并存。模拟上游，不连接真实领星。"""
import os
from datetime import datetime, timedelta, timezone

import pytest

from app.core import hub_settings
from app.core.security import workspace_id
from app.services import ads_board_service as ads, inventory_supply, lingxing_data, promotions_service
from app.services import store_insights_service as insights
from app.services.bi import connection, scope, warehouse
import test_account_bi
from test_account_bi import api, owner

accounts = test_account_bi.accounts

ROOT = "/api/bi/store"


@pytest.fixture
def stores(accounts, monkeypatch):
    login, _ = accounts
    clients = [login(i) for i in (1, 2)]
    sellers = {}
    for uid in (1, 2):
        sellers[uid] = {"sid": 11, "name": f"店铺{uid}", "seller_id": f"seller-{uid}",
                        "marketplace_id": "ATVPDKIKX0DER", "has_ads_setting": True}

    async def provider(route, params, *, method, acct):
        uid = workspace_id()
        assert uid in sellers and acct.secret == f"secret-{uid}"
        assert method == "GET" and route == "/erp/sc/data/seller/lists"
        api._mark_connection(True)
        return {"code": 0, "data": [sellers[uid]]}

    monkeypatch.setattr(api, "call", provider)
    for uid, client in enumerate(clients, 1):
        saved = client.put("/api/bi/connection", json={"enabled": True, "appid": f"app{uid}",
                                                        "secret": f"secret-{uid}"})
        assert saved.status_code == 200
        assert client.post("/api/bi/catalog").json() == {"verified": 1}
    return clients, sellers


def test_catalog_survives_other_personal_settings(stores, monkeypatch):
    (a, b), _ = stores

    async def read(ids, **kwargs):
        assert ids == [11]
        return {"uid": workspace_id()}

    monkeypatch.setattr(ads, "board", read)
    with owner(1):
        stamp = scope.catalog()["stamp"]
        for key in ("mail_password", "personal_text_api_key", "image_api_key", "sorftime_key"):
            hub_settings.save({key: "new-" + key})
            assert scope.catalog()["stamp"] == stamp
    assert a.get(ROOT + "/ads").json() == {"uid": 1}
    assert b.get(ROOT + "/ads").json() == {"uid": 2}


def test_catalog_requires_reverification_after_credential_changes(stores):
    (a, _), _ = stores
    original = {"enabled": True, "appid": "app1", "secret": "secret-1"}
    for change in ({"enabled": False}, {**original, "secret": "rotated"}):
        for body in (change, original):
            assert a.put("/api/bi/connection", json=body).status_code == 200
            with owner(1), pytest.raises(ValueError):
                connection.personal_stores()
            with owner(2):
                assert connection.personal_stores()[11]["seller_id"] == "seller-2"
        assert a.post("/api/bi/catalog").json() == {"verified": 1}


def test_catalog_does_not_bind_an_inflight_result_to_a_new_connection(stores, monkeypatch):
    (a, _), sellers = stores

    async def change_during_fetch(*args, **kwargs):
        hub_settings.save({"lingxing_openapi_secret": "rotated"})
        return {"code": 0, "data": [sellers[1]]}

    monkeypatch.setattr(api, "call", change_during_fetch)
    assert a.post("/api/bi/catalog").status_code == 400
    with owner(1), pytest.raises(ValueError):
        connection.personal_stores()


def test_catalog_rejects_stale_legacy_or_invalid_times(stores, monkeypatch):
    with owner(1):
        stamp = datetime.now(timezone.utc)
        ph = lingxing_data._params_hash("sellers", {})
        hit = lingxing_data._cache_get("sellers", ph, 1800)
        with pytest.raises(ValueError):
            scope.catalog(fresh_for=1800)
        monkeypatch.setattr(lingxing_data, "_cache_get", lambda *args: hit)
        with owner(2), pytest.raises(ValueError):
            scope.catalog()
        hit["synced_at"] = (stamp + timedelta(days=1)).isoformat()
        with pytest.raises(ValueError):
            scope.catalog()
        # 旧目录没有连接标记，只能沿用配置文件时间门禁。
        hit["payload"] = {"data": hit["payload"]["data"]}
        hit["synced_at"] = stamp.isoformat()
        assert scope.catalog()["stores"][11]["seller_id"] == "seller-1"
        later = stamp.timestamp() + 10
        os.utime(hub_settings._path(), (later, later))
        with pytest.raises(ValueError):
            scope.catalog()


def test_personal_read_only(stores, accounts, monkeypatch):
    (a, b), sellers = stores
    login, _ = accounts
    calls = []

    async def read(ids, **kwargs):
        assert ids == [11]
        calls.append(workspace_id())
        return {"store": sellers[workspace_id()]["name"]}

    async def supply(part, *, allowed_sids, **kwargs):
        assert allowed_sids == {11}
        return await read(list(allowed_sids))

    for svc, func in [(ads, "board"), (insights, "profit"), (insights, "inventory"), (promotions_service, "board")]:
        monkeypatch.setattr(svc, func, read)
    monkeypatch.setattr(inventory_supply, "snapshot", supply)
    for path in ("/profit", "/inventory", "/ads", "/promotions", "/inventory/supply"):
        assert login("admin").get(ROOT + path).status_code == 400
        assert login(None).get(ROOT + path).status_code == 401
        for uid, client in enumerate((a, b), 1):
            r = client.get(ROOT + path, params={"owner": 3 - uid})
            assert r.json() == {"store": f"店铺{uid}"}
            assert "no-store" in r.headers["cache-control"]
    assert calls == [1, 2] * 5
    for invalid in ["11,12", "12", "x", "11,11", "-1", "11,"]:
        assert a.get(ROOT + "/ads", params={"sids": invalid}).status_code == 400
    assert len(calls) == 10
    for url in ["/api/cockpit/ads/adjust", "/api/store/inventory/procurement-trace", "/api/cockpit/sync"]:
        assert a.post(url, json={}).status_code == 403
    assert a.put("/api/bi/connection", json={"enabled": True, "appid": "other", "secret": "change"}).status_code == 400
    with owner(2):
        assert warehouse.stores()[11]["name"] == "店铺2"
    assert warehouse.stores()[11]["name"] == "historical"


def test_hourly_requires_campaign_membership(stores, monkeypatch):
    (a, b), sellers = stores

    async def config(store, dataset, caller, **kw):
        assert store["seller_id"] == sellers[workspace_id()]["seller_id"]
        assert dataset == "sp_campaigns"
        return {str(100 + workspace_id()): {}}

    async def hours(sid, ids, **kw):
        assert ids == [str(100 + workspace_id())] and sid == 11
        return {"campaign": ids[0]}

    monkeypatch.setattr(lingxing_data, "ad_config", config)
    monkeypatch.setattr(ads, "hourly", hours)
    url = ROOT + "/ads/hourly?sid=11&campaign_ids="
    assert a.get(url + "101").json() == {"campaign": "101"}
    assert b.get(url + "101").status_code == 400
    assert a.get(url + "101,102").status_code == 400
    assert b.get(url + "102").json() == {"campaign": "102"}

def test_keyword_strategy_accepts_only_verified_site_and_private_source(stores):
    (first, second), _ = stores
    for client in (first, second):
        options = client.get("/api/insight/options").json()
        assert [s["id"] for s in options["sources"]] == ["sorftime"]
        assert not options["extra_sources"] and not options["cross_sources"]
        stores = client.get("/api/bi/status").json()["stores"]
        assert len(stores) == 1 and stores[0]["has_ads"] and stores[0]["code"] == "US"
        report = {"mode": "keyword", "query": "lamp", "site": "US", "sid": "11"}
        for extra in ({}, {"sid": 12}, {"sid": True}, {"sid": 11.2}, {"site": "UK"},
                      {"site": ""}, {"source": "all"}, {"cross_sources": ["other"]}):
            res = client.post("/api/insight/estimate", json={
                "kind": "keyword_strategy", "params": {**report, **extra}})
            assert res.status_code == (400 if extra else 200), res.text
