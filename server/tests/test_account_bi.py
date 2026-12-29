"""同一进程、同一店铺号和同一 ASIN，所有账号只用临时目录和模拟领星。"""
import asyncio
import secrets
from contextlib import contextmanager
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import audit, config, hub_settings, security, tradeos, users
from app.services import lingxing_openapi as api, lingxing_service as gateway, store_accounts
from app.services.bi import source, sync, warehouse

SITE = "https://seller.test"
ISSUER = "https://trade.test"
DAY = (date.today() - timedelta(days=4)).isoformat()
SCOPE = {"sids": [11], "start": DAY, "end": DAY}


@contextmanager
def owner(uid):
    token = security.current_user.set({"id": uid, "role": "user", "email": f"tradeos:{uid}"})
    try:
        yield
    finally:
        security.current_user.reset(token)


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    from app import main
    from app.core.config import settings

    # 其他模块的登录测试会重载 config。让已加载的模块也使用该临时环境。
    monkeypatch.setattr(users, "settings", settings)
    monkeypatch.setattr(security, "settings", settings)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "tradeos_enabled", True)
    monkeypatch.setattr(settings, "tradeos_issuer", ISSUER)
    monkeypatch.setattr(main, "_ALLOWED", {SITE})
    monkeypatch.setattr(users, "_DB", tmp_path / "users.sqlite3")
    monkeypatch.setattr(tradeos, "check_session", lambda identity: None)
    monkeypatch.setattr(sync, "_states", {})
    monkeypatch.setattr(api, "_conn_states", {})
    monkeypatch.setattr(gateway, "_openapi_limiters", {})
    users.init_db()
    gateway.init_db()
    audit.init_db()
    hub_settings.save({"lingxing_openapi_appid": "admin-app", "lingxing_openapi_secret": "local-only",
                       "lingxing_enabled": True, "bi_currency": "CNY"})
    warehouse.save_stores([{"sid": 11, "name": "historical"}])
    cookies = {}
    for uid in (1, 2):
        sub = secrets.token_urlsafe(32)
        user = users.tradeos_user(ISSUER, sub, f"test{uid}@example.test")
        assert user["id"] == uid
        who = {"iss": ISSUER, "sid": secrets.token_urlsafe(32), "sub": sub}
        cookies[uid] = security.issue_session(uid, "user", tradeos=who)
    from app.core import host_access
    monkeypatch.setattr(host_access, "settings", settings)
    subject = secrets.token_urlsafe(32)
    admin = users.tradeos_user(ISSUER, subject, "host@example.test")
    monkeypatch.setattr(settings, "host_admin", host_access.binding(admin["id"], ISSUER, subject))
    cookies["admin"] = security.issue_session(admin["id"], "user", tradeos={
        "iss": ISSUER, "sid": secrets.token_urlsafe(32), "sub": subject})

    def login(uid):
        client = TestClient(main.app, base_url=SITE, headers={"origin": SITE})
        if uid in cookies:
            client.cookies.set(settings.session_cookie_name, cookies[uid])
        return client

    return login, cookies


def test_boundaries(accounts, tmp_path):
    login, _ = accounts
    admin, first, other = login("admin"), login(1), login(2)
    assert login(None).get("/api/bi/status").status_code == 401
    invalid = login(None)
    invalid.cookies.set(config.settings.session_cookie_name, security._serializer.dumps({"id": 1, "r": "user"}))
    assert invalid.get("/api/bi/status").status_code == 401
    assert "bi" in first.get("/api/auth/me").json()["permissions"]
    for url in ["/api/settings", "/api/lingxing/status", "/api/auth/permissions", "/api/store/inventory"]:
        assert first.get(url).status_code == 403
    assert admin.get("/api/bi/status").json()["stores"] == []
    assert admin.patch("/api/bi/currency", json={"currency": "USD"}).status_code == 200
    before = hub_settings._path().read_bytes()
    url = "/api/bi/connection"
    setup = {"enabled": True, "appid": "test-app", "secret": "private-secret"}
    for extra in ("host", "owner", "lingxing_operate_enabled"):
        res = first.put(url, json={**setup, extra: "bad"})
        assert res.status_code == 400 and "private-secret" not in res.text
    assert first.put(url, json=setup).json() == {"enabled": True}
    assert first.patch("/api/bi/currency", json={"currency": "CNY"}).json() == {"currency": "CNY"}
    assert hub_settings._path().read_bytes() == before
    assert b"private-secret" not in (tmp_path / "users/1/hub_settings.json").read_bytes()
    with owner(1):
        assert store_accounts.primary().secret == setup["secret"]
        api._save_token({"access_token": "token-1"})
        api._mark_connection(False, "mock failed")
        gateway._audit("bi", "account-one", "read", {}, True, "ok")
        warehouse.save_stores([{"sid": 11, "name": "first"}])
        with warehouse.snapshot(), owner(2):
            assert not warehouse.stores()
            assert not api._load_token() and api.connection_state()["ok"] is None
            assert not gateway.recent_audit()
            assert not store_accounts.primary().secret
    assert first.put(url, json={**setup, "appid": "different"}).status_code == 400
    assert first.put(url, json={"enabled": False}).json() == {"enabled": False}
    assert first.post("/api/bi/catalog").status_code == 400
    res = other.get("/api/bi/status?owner=1")
    assert "no-store" in res.headers["cache-control"]
    assert not res.json()["lingxing_configured"] and res.json()["currency"] == "USD"
    assert res.json()["stores"] == [] and res.json()["personal"]["appid"] == ""
    assert warehouse.stores()[11]["name"] == "historical"
    assert not api._load_token() and not gateway.recent_audit()
    users.set_linked_access(ISSUER, users.linked_subject(1, ISSUER), False)
    assert first.get("/api/bi/status").status_code == 403


def test_personal_config_is_not_inherited(accounts, monkeypatch):
    from app.core import secret_env
    from app.services import connections

    monkeypatch.setattr(secret_env, "get", lambda key, default="": "env-credential")
    assert hub_settings.get("sorftime_key") == "env-credential"
    connections._save_result("lingxing", {"ok": True, "summary": "platform"})
    with owner(1):
        assert not hub_settings.get("sorftime_key")
        assert not connections._load_state()
        connections._save_result("lingxing", {"ok": False, "summary": "private"})
        assert not gateway.is_operate_active()
    with owner(2):
        assert not connections._load_state()
    assert connections._load_state()["lingxing"]["summary"] == "platform"

    malformed = security.current_user.set({"role": "user", "id": 1, "email": "tradeos:2"})
    try:
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as exc:
            warehouse.db_path()
        assert exc.value.status_code == 403
    finally:
        security.current_user.reset(malformed)


def test_parallel_sync_and_export(accounts, monkeypatch):
    from app.main import app

    _, cookies = accounts

    async def scenario():
        waiting = asyncio.Event()
        release = asyncio.Event()

        async def provider(route, params, *, method, acct):
            uid = security.workspace_id()
            assert acct.secret == f"owner-{uid}" and acct.host == store_accounts.DEFAULT_HOST
            api._mark_connection(True)
            if route == "/erp/sc/data/seller/lists":
                assert method == "GET"
                return {"code": 0, "data": [{"sid": 11, "name": "shared-name", "seller_id": "seller",
                                             "marketplace_id": "ATVPDKIKX0DER"}]}
            assert method == "POST" and route == source.ROUTE and str(params["sid"]) == "11"
            if uid == 1:
                waiting.set()
                await asyncio.wait_for(release.wait(), 8)
            row = {**dict.fromkeys(warehouse.SUM_METRICS, 0), "sid": "11", "currency_code": "USD",
                   "asin": "B000000001", "item_name": f"only-{uid}", "amount": 100 * uid}
            return {"code": 0, "data": {"total": 1, "list": [row]}}

        monkeypatch.setattr(api, "call", provider)

        async def request(uid, method, path, **kw):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE,
                                         headers={"origin": SITE},
                                         cookies={config.settings.session_cookie_name: cookies[uid]}) as client:
                return await client.request(method, "/api/bi/" + path, **kw)

        previews = {}
        for uid in (1, 2):
            setup = {"enabled": True, "appid": "same", "secret": f"owner-{uid}"}
            assert (await request(uid, "PUT", "connection", json=setup)).status_code == 200
            response = await request(uid, "POST", "catalog")
            assert response.json() == {"verified": 1}, response.text
            preview = await request(uid, "POST", "sync", json=SCOPE)
            assert preview.json()["total"] == 1
            previews[uid] = {**SCOPE, "preview_id": preview.json()["preview_id"]}
        assert (await request(2, "POST", "sync", json=previews[1])).status_code == 400
        assert (await request(1, "POST", "sync", json=previews[1])).status_code == 200
        await asyncio.wait_for(waiting.wait(), 4)
        assert (await request(1, "PUT", "connection", json={"enabled": False})).status_code == 409
        assert (await request(1, "GET", "status")).json()["progress"]["running"]
        assert not (await request(2, "GET", "status")).json()["progress"]["running"]
        assert (await request(2, "POST", "sync", json=previews[2])).status_code == 200
        with owner(2):
            await sync.current_state().manual_task
        release.set()
        with owner(1):
            await sync.current_state().manual_task
        for uid in (1, 2):
            status = (await request(uid, "GET", "status")).json()
            assert status["progress"]["failed"] == [] and status["coverage"]["rows"] == 1, status
            query = {**SCOPE, "sids": "11", "dim": "asin"}
            for path in ("table", "export"):
                res = await request(uid, "GET", path, params=query)
                assert res.status_code == 200 and f"only-{uid}" in res.text, res.text[:300]
                assert f"only-{3-uid}" not in res.text
        assert not warehouse.coverage("USD")["rows"]

    asyncio.run(scenario())
