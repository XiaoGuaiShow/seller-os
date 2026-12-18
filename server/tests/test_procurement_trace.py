"""Offline contract tests for the admin task tool and inventory isolation."""

from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.core.security import require_admin
from app.routers.store_insights import router
from app.services import procurement_trace as trace
from app.services.capabilities import table

PATH = "/api/store/inventory/procurement-trace"
BODY = {"sid": 101, "procurement_order_no": "PO-001"}
TOOL = "procurement_shipping_query"


@pytest.fixture()
def bridge(monkeypatch):
    monkeypatch.setenv("SELLER_OS_SUITE_MCP_URL", "https://suite.example/api/enterprise-assistant/mcp")
    monkeypatch.setitem(trace.secret_env._STORE, "SELLER_OS_SUITE_MCP_TOKEN", "ats_mcp_" + "a" * 32 + "." + "b" * 43)
    monkeypatch.setattr(trace.inventory_supply, "_connection", lambda: "primary")
    monkeypatch.setattr(trace.store_accounts, "is_multi", lambda: False)
    ctx = {
        "rows": [{"sid": 101, "name": "demo", "seller_id": "SELLER", "marketplace_id": "SITE"}],
        "tools": [{"name": TOOL, "annotations": {"readOnlyHint": True}}],
        "calls": [],
        "result": {},
    }

    async def directory(dataset, params, **kw):
        assert dataset == "sellers" and kw["cache_only"] and not kw.get("force")
        if ctx.get("expired"):
            raise trace.lingxing_data.CacheMiss
        return {"rows": ctx["rows"], "cached": True}

    @asynccontextmanager
    async def session(config):
        assert config["auth"]["mode"] == "bearer" and config["strict_handshake"]
        ctx["calls"].append("connect")
        yield {}

    async def tools(_state):
        return ctx["tools"]

    async def call(_state, name, args):
        ctx["calls"].append((name, args))
        if ctx.get("changed"):
            ctx["rows"][0]["seller_id"] = "OTHER"
        if ctx.get("failed"):
            raise trace.mcp.CustomSourceError("private response with credential")
        return {
            "status": "succeeded", "source": "persisted_system_data", "summary": "一票货件",
            "request_id": str(uuid4()), "queried_at": "2026-12-18T01:00:00Z",
            "facts": [{"label": k, "value": str(v)} for k, v in args.items()],
            "sections": [{"title": "FH000002 · FBA001", "lines": ["当前阶段：干线运输"]}],
            "warnings": ["未刷新货代"], "audit_metadata": {"private": "secret"},
            **ctx["result"],
        }

    monkeypatch.setattr(trace.lingxing_data, "fetch_dataset", directory)
    monkeypatch.setattr(trace.mcp, "session", session)
    monkeypatch.setattr(trace.mcp, "list_tools", tools)
    monkeypatch.setattr(trace.mcp, "call_tool", call)
    app = FastAPI()
    app.include_router(router, prefix="/api/store")
    with TestClient(app) as client:
        yield app, client, ctx


def test_admin_and_task_receipt(bridge):
    app, client, ctx = bridge
    note = table.NOTES["POST", PATH]
    assert note.risk == "R0" and note.name == "store.procurement_trace"
    assert client.post(PATH, json=BODY).status_code in (401, 403)
    assert not ctx["calls"]
    app.dependency_overrides[require_admin] = lambda: "admin"
    response = client.post(PATH, json=BODY)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "FBA001" in response.text and "SELLER" not in response.text and "secret" not in response.text
    assert ctx["calls"] == ["connect", (TOOL, {**BODY, "seller_id": "SELLER", "marketplace_id": "SITE"})]


def test_inventory_supply_is_unchanged_when_suite_is_configured(bridge, monkeypatch):
    app, client, ctx = bridge
    app.dependency_overrides[require_admin] = lambda: "admin"

    async def snapshot(part, *, force):
        assert part == "stock" and not force
        return {"scope": "demo", "sources": {}, "stores": {}, "warnings": []}

    monkeypatch.setattr(trace.inventory_supply, "snapshot", snapshot)
    response = client.get("/api/store/inventory/supply")
    assert response.status_code == 200
    assert response.json() == {"scope": "demo", "sources": {}, "stores": {}, "warnings": []}
    assert not ctx["calls"]


@pytest.mark.parametrize("bad", [
    {"scope": "old"},
    {"sid": 0}, {"sid": True}, {"sid": "101"}, {"sid": 100000001}, {"seller_id": "other"},
    {"url": "https://example.invalid"}, {"procurement_order_no": "PO-001,PO-002"}, {"tool": "anything"},
])
def test_no_identity_or_tool_overrides(bridge, bad):
    app, client, ctx = bridge
    app.dependency_overrides[require_admin] = lambda: "admin"
    assert client.post(PATH, json={**BODY, **bad}).status_code == 422
    assert not ctx["calls"]


@pytest.mark.parametrize("reason", ["duplicate", "expired", "wrong_sid", "wrong_erp", "missing_site"])
def test_unverified_scope_never_connects(bridge, reason):
    app, client, ctx = bridge
    app.dependency_overrides[require_admin] = lambda: "admin"
    body = dict(BODY)
    if reason == "duplicate":
        ctx["rows"] *= 2
    elif reason == "expired":
        ctx["expired"] = True
    elif reason == "wrong_sid":
        body.update(sid=102)
    elif reason == "wrong_erp":
        ctx["rows"][0]["erp_account"] = "other"
    else:
        del ctx["rows"][0]["marketplace_id"]
    assert client.post(PATH, json=body).status_code == 409
    assert not ctx["calls"]


@pytest.mark.parametrize("reason", ["source", "facts", "id", "wide", "write", "failed", "changed", "empty"])
def test_fail_closed_receipts_and_reauthorization(bridge, reason):
    app, client, ctx = bridge
    app.dependency_overrides[require_admin] = lambda: "admin"
    if reason == "source":
        ctx["result"]["source"] = "unverified"
    elif reason == "facts":
        ctx["result"]["facts"] = [{"label": "sid", "value": "102"}] * 4
    elif reason == "id":
        ctx["result"]["request_id"] = "unknown"
    elif reason == "wide":
        ctx["tools"].append({"name": "shipping_status_query"})
    elif reason == "write":
        ctx["tools"][0]["annotations"]["readOnlyHint"] = False
    elif reason == "empty":
        ctx["result"]["sections"] = []
    else:
        ctx[reason] = True
    response = client.post(PATH, json=BODY)
    assert response.status_code == (409 if reason == "changed" else 503)
    assert "FBA001" not in response.text and "credential" not in response.text
    if reason in ("wide", "write"):
        assert ctx["calls"] == ["connect"]


def test_unsafe_endpoint_is_rejected(bridge, monkeypatch):
    app, client, ctx = bridge
    app.dependency_overrides[require_admin] = lambda: "admin"
    monkeypatch.setenv("SELLER_OS_SUITE_MCP_URL", "http://suite.example/api/enterprise-assistant/mcp?token=x")
    assert client.post(PATH, json=BODY).status_code == 503
    assert not ctx["calls"]


@pytest.fixture()
def market(bridge, monkeypatch):
    from app.core import security
    from app.routers import ivyea_agent

    app, client, ctx = bridge
    app.include_router(ivyea_agent.router, prefix="/api/ivyea-agent")
    monkeypatch.setattr(ivyea_agent.agent_mcp, "list_servers", lambda: [{"name": "sellersprite"}])
    monkeypatch.setattr(ivyea_agent.agent_mcp, "claude_servers", lambda: [])

    def sign_in(role):
        app.dependency_overrides[security._session_cookie] = lambda: "test"
        monkeypatch.setattr(security, "_resolve_session_principal",
                            lambda session: {"email": "test", "role": role})

    return client, ctx, sign_in


SERVERS = "/api/ivyea-agent/mcp/servers"
CHECK = "/api/ivyea-agent/mcp/suite/check"


def test_market_only_admin_can_see_and_check_suite(market, monkeypatch):
    client, ctx, sign_in = market
    assert client.post(CHECK).status_code == 401
    sign_in("user")
    assert client.get(SERVERS).json()["suite_managed"] is False
    assert client.post(CHECK).status_code == 403
    sign_in("admin")
    data = client.get(SERVERS).json()
    assert data["suite_managed"] is True
    assert data["servers"] == [{"name": "sellersprite"}] and data["claude_servers"] == []
    assert "suite.example" not in str(data) and "ats_mcp_" not in str(data)
    assert not ctx["calls"]

    async def forbidden(*args, **kwargs):
        pytest.fail("a connection check must not read business data")

    monkeypatch.setattr(trace.lingxing_data, "fetch_dataset", forbidden)
    monkeypatch.setattr(trace.mcp, "call_tool", forbidden)
    assert client.post(CHECK).json() == {"status": "connected"}
    assert ctx["calls"] == ["connect"]


def test_market_no_or_partial_config(market, monkeypatch):
    client, ctx, sign_in = market
    sign_in("admin")
    monkeypatch.setitem(trace.secret_env._STORE, "SELLER_OS_SUITE_MCP_TOKEN", "")
    assert client.get(SERVERS).json()["suite_managed"] is True
    assert client.post(CHECK).json() == {"status": "invalid"}
    monkeypatch.delenv("SELLER_OS_SUITE_MCP_URL")
    assert client.get(SERVERS).json()["suite_managed"] is False
    assert not ctx["calls"]


def test_market_rejects_wrong_tools_and_redacts_errors(market, monkeypatch):
    client, ctx, sign_in = market
    sign_in("admin")
    ctx["tools"].append({"name": "other"})
    assert client.post(CHECK).json() == {"status": "invalid"}
    ctx["tools"].pop()
    ctx["tools"][0]["annotations"]["readOnlyHint"] = False
    assert client.post(CHECK).json() == {"status": "invalid"}

    async def failure(state):
        raise TimeoutError("private upstream response")

    monkeypatch.setattr(trace.mcp, "list_tools", failure)
    assert client.post(CHECK).json() == {"status": "unavailable"}
    assert ctx["calls"] == ["connect"] * 3
