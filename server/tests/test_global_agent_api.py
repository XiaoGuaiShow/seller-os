"""系统配置 → 智能体 的接口：列出本机智能体、切全局、选模型。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app  # 先于任何 asyncio.run 导入（模块级 asyncio.Lock）


@pytest.fixture
def admin_client(monkeypatch, tmp_path):
    from app.core import hub_settings
    from app.core import security as sec
    from app.services.agent_backends import registry
    from app.services.agent_backends.protocol import Capabilities, Detection
    from app.services.shared_layer import connect

    store: dict = {}
    monkeypatch.setattr(hub_settings, "save", lambda patch: store.update(patch))
    real_get = hub_settings.get
    monkeypatch.setattr(hub_settings, "get", lambda k, d=None: store[k] if k in store else
                        ("" if k in ("global_agent", "agent_models") else real_get(k, d)))
    dets = [Detection(id=i, label=registry.get(i).label, installed=i != "hermes", ready=i != "hermes",
                      capabilities=Capabilities(text=True, vision=i != "hermes"))
            for i in registry.ids()]
    monkeypatch.setattr(registry, "detect_all", lambda fresh=False: dets)
    monkeypatch.setattr(connect, "is_connected_quick", lambda agent_id: agent_id == "ivyea")
    monkeypatch.setattr(connect, "connect", lambda agent_id: {"connected": True})
    monkeypatch.setattr("app.core.audit.record", lambda *a, **k: None)
    app.dependency_overrides[sec.require_admin] = lambda: "admin"
    try:
        yield TestClient(app), store
    finally:
        app.dependency_overrides.pop(sec.require_admin, None)


def test_requires_admin():
    assert TestClient(app).get("/api/global-agent").status_code in (401, 403)


def test_overview_lists_every_agent_and_marks_the_default(admin_client):
    c, _ = admin_client
    data = c.get("/api/global-agent").json()
    assert data["current"] == "ivyea"
    assert data["items"][0]["label"] == "SellerAgent"
    assert [r["id"] for r in data["items"]] == ["ivyea", "claude", "codex", "antigravity", "hermes"]
    assert [r["selected"] for r in data["items"]].count(True) == 1
    assert data["vision"]["kind"] in ("agent", "ivyea", "slot", "none")


def test_select_switches_and_connects_the_shared_layer(admin_client):
    c, store = admin_client
    r = c.post("/api/global-agent/select", json={"agent": "claude"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert store["global_agent"] == "claude" and body["shared_layer"] == {"connected": True}
    assert body["overview"]["current"] == "claude"


def test_select_rejects_missing_or_unknown(admin_client):
    c, store = admin_client
    r = c.post("/api/global-agent/select", json={"agent": "hermes"})
    assert r.status_code == 400 and "没装" in r.json()["detail"]
    assert c.post("/api/global-agent/select", json={"agent": "gemini"}).status_code == 404
    assert "global_agent" not in store


def test_model_override_round_trip(admin_client):
    c, store = admin_client
    assert c.post("/api/global-agent/claude/model", json={"model": "opus"}).status_code == 200
    assert '"claude": "opus"' in store["agent_models"]
    row = next(r for r in c.get("/api/global-agent").json()["items"] if r["id"] == "claude")
    assert row["model_override"] == "opus"
    c.post("/api/global-agent/claude/model", json={"model": ""})
    assert store["agent_models"] == ""


def test_slow_probe_heartbeats_without_duplicate_call(admin_client, monkeypatch):
    import asyncio
    from app.routers import global_agent as route

    calls = []

    async def answer(agent_id, vision=False):
        calls.append(agent_id)
        await asyncio.sleep(0.04)
        return {"text": {"ok": True, "reply": "模拟回复"}}

    monkeypatch.setattr(route, "_HEARTBEAT_SECONDS", 0.005)
    monkeypatch.setattr(route.svc, "probe", answer)
    client, _ = admin_client
    result = client.post("/api/global-agent/test/probe?stream=true", json={})
    assert result.headers["content-type"].startswith("text/event-stream")
    assert result.text.count(":hb") >= 2 and result.text.count("data: ") == 1
    assert "模拟回复" in result.text and calls == ["test"]


def test_local_text_stream_errors_and_json_compatibility(admin_client, monkeypatch):
    from app.core.errors import ServiceError
    from app.routers import global_agent as route

    async def fail(agent_id, prompt, model):
        raise ServiceError(409, "模型已失效")

    monkeypatch.setattr(route.svc, "local_text", fail)
    client, _ = admin_client
    path = "/api/global-agent/test/text"
    assert client.post(path, json={"prompt": "test"}).status_code == 409
    res = client.post(path + "?stream=true", json={"prompt": "test"})
    assert "模型已失效" in res.text and res.text.count("data: ") == 1


def test_abandoning_stream_stops_slow_operation(monkeypatch):
    import asyncio
    from app.routers import global_agent as route

    async def check():
        cancelled = asyncio.Event()

        async def run():
            try:
                await asyncio.sleep(60)
            finally:
                cancelled.set()

        monkeypatch.setattr(route, "_HEARTBEAT_SECONDS", 0.005)
        events = route._waiting(run).body_iterator
        assert await anext(events) == route.SSE_HEARTBEAT
        assert await anext(events) == route.SSE_HEARTBEAT
        await events.aclose()
        assert cancelled.is_set()

    asyncio.run(check())
