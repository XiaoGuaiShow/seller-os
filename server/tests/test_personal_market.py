"""Fixed personal data sources. No real provider calls or host settings."""
import asyncio
from contextlib import asynccontextmanager

from app.core import hub_settings, security
from app.services import custom_source_autoconfig, custom_source_registry
from app.services import report_sources, sellersprite_service
import test_account_business

clients = test_account_business.clients
owner = test_account_business.owner
SOURCE = "/api/amazon/source"
CONNECT = SOURCE + "/sif/connect"


def test_private_market_sources(clients, monkeypatch):
    a, b, admin = clients
    hub_settings.save({"sif_key": "host-only", "sellersprite_key": "also-host"})
    for c in (a, b, admin):
        status = c.get(SOURCE, params={"provider": "all"}).json()
        assert not any(status["configured"].values())
        assert status["sif_surfaces"] == []
    for name in ("unknown", "all", "custom:sif-mcp", "mail_password"):
        for method in ("PUT", "DELETE"):
            r = a.request(method, SOURCE, params={"provider": name}, json={"key": "private-new"})
            assert r.status_code == 400 and "private-" not in r.text

    @asynccontextmanager
    async def open_mcp(cfg):
        assert cfg["url"] == "https://mcp.sellersprite.com/v2/mcp"
        assert cfg["auth"]["value"] == f"private-{security.workspace_id()}"
        yield None

    async def sample(*args, **kwargs):
        uid = security.workspace_id()
        return {"data": {"owner": uid, "items": [{"asin": "B001TEST01", "title": f"owner-{uid}"}]}}

    monkeypatch.setattr(sellersprite_service.mcp, "session", open_mcp)
    monkeypatch.setattr(sellersprite_service.mcp, "call_tool", sample)
    for uid, c in enumerate((a, b), 1):
        r = c.put(SOURCE + "?provider=sellersprite", json={"key": f"private-{uid}", "url": "other"})
        assert r.status_code == 400 and "private-" not in r.text
        assert c.put(SOURCE + "?provider=sellersprite", json={"key": f"private-{uid}"}).json() == {"configured": True}
        with owner(uid):
            provider = report_sources.pipeline_for("sellersprite")
            assert asyncio.run(provider._query("asin_detail", "US"))["owner"] == uid
            assert "private-" not in hub_settings._path().read_text(encoding="utf-8")
        dashboard = c.post("/api/home/pulse", json={"asin": "B001TEST01", "data_source": "sellersprite"})
        assert dashboard.json()["current"]["title"] == f"owner-{uid}"
    assert not a.delete(SOURCE + "?provider=sellersprite").json()["configured"]
    assert b.get(SOURCE + "?provider=sellersprite").json()["configured"]
    assert hub_settings.get("sellersprite_key") == "also-host"
    current = a.get("/api/auth/me").json()["permissions"]
    assert admin.put("/api/auth/permissions/1", json={"previous": current, "permissions": ["bi"]}).status_code == 200
    assert a.get(SOURCE + "?provider=all").status_code == 403
    assert a.put(SOURCE + "?provider=sif", json={"key": "key"}).status_code == 403
    assert a.post(CONNECT).status_code == 403


def test_sif_map_install_clear_and_rotate(clients, monkeypatch):
    a, b, _ = clients
    calls = []

    async def discover(cfg, **sample):
        calls.append(cfg["url"])
        assert cfg["url"] == "https://mcp.sif.com/mcp"
        assert cfg["auth"] == {"mode": "header", "name": "secret-key", "value": "private-1"}
        return {"source": {"capabilities": {"keyword_pipeline": {"steps": [
            {"tool": "keyword_lookup", "args": {"kw": "{keyword}"}}]}}}}

    monkeypatch.setattr(custom_source_autoconfig, "autoconfigure", discover)
    assert a.post(CONNECT).status_code == 400
    endpoint = SOURCE + "?provider=sif"
    assert a.put(endpoint, json={"key": "private-1"}).json()["configured"]
    assert calls == []
    result = a.post(CONNECT)
    assert result.status_code == 200 and result.json()["sif_surfaces"] == ["market", "playbook"]
    assert "private-" not in result.text
    assert not b.get(endpoint).json()["configured"]
    @asynccontextmanager
    async def connection(cfg):
        assert cfg["url"] == "https://mcp.sif.com/mcp"
        assert cfg["auth"]["value"] == "private-1"
        yield None

    async def lookup(client, tool, args):
        assert tool == "keyword_lookup" and args["kw"] == "item"
        return {"count": 12}

    async def progress(*args):
        return None

    monkeypatch.setattr(sellersprite_service.mcp, "session", connection)
    monkeypatch.setattr(sellersprite_service.mcp, "call_tool", lookup)
    with owner(1):
        provider = report_sources.pipeline_for("custom:sif-mcp")
        data, errors = asyncio.run(provider.keyword_pipeline("item", "US", progress))
        assert not errors and data == {"keyword_lookup": {"count": 12}}
        assert "private-" not in hub_settings._path().read_text(encoding="utf-8")
        assert report_sources.pipeline_for("custom:sif-mcp").cfg["auth"]["value"] == "private-1"
    with owner(2):
        assert not custom_source_registry.get("custom:sif-mcp")
    assert a.put(endpoint, json={"key": "private-2"}).json()["configured"]
    with owner(1):
        assert not custom_source_registry.get("custom:sif-mcp")

    async def rotate(*args, **kwargs):
        hub_settings.save({"sif_key": "changed"})
        return {"source": {"capabilities": {"keyword_pipeline": {"steps": [{"tool": "test"}]}}}}

    monkeypatch.setattr(custom_source_autoconfig, "autoconfigure", rotate)
    assert a.post(CONNECT).status_code == 409

    async def fail(*args, **kwargs):
        raise RuntimeError("changed secret")

    monkeypatch.setattr(custom_source_autoconfig, "autoconfigure", fail)
    result = a.post(CONNECT)
    assert result.status_code == 502 and "changed secret" not in result.text
    assert not a.delete(endpoint).json()["configured"]
    assert not custom_source_registry.get("custom:sif-mcp")


def test_sif_preserves_other_source_records(clients):
    a, *_ = clients
    with owner(1):
        hub_settings.save({"custom_data_sources": '[{"id":"fixture","extra":"keep"}]'})
    endpoint = SOURCE + "?provider=sif"
    assert a.put(endpoint, json={"key": "key"}).status_code == 200
    with owner(1):
        assert custom_source_registry.get("custom:fixture")["extra"] == "keep"
        hub_settings.save({"custom_data_sources": "unreadable"})
    assert a.delete(endpoint).status_code == 500
    with owner(1):
        assert hub_settings.get("custom_data_sources") == "unreadable"
        assert hub_settings.get("sif_key") == "key"
