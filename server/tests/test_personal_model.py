"""Personal model configuration + scoped text generation, with no external traffic."""
import asyncio
import json
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import account_access, audit, config, hub_settings, security, users
from app.services import ai_synthesis_service as ai
from app.services.agent_backends import registry
from conftest import sso_cookie

PATH = "/api/personal-model"
A = {"provider": "deepseek", "model": "account-a", "api_key": "key-for-a-only"}
B = {"provider": "openai", "model": "account-b", "api_key": "key-for-b-only"}


@contextmanager
def owner(uid):
    ctx = security.current_user.set({"role": "user", "id": uid, "email": f"tradeos:{uid}"})
    try:
        yield
    finally:
        security.current_user.reset(ctx)


@pytest.fixture
def accounts(tmp_path, monkeypatch):
    from app import main
    origin = "https://seller.test"
    monkeypatch.setattr(main, "_ALLOWED", {origin})
    monkeypatch.setattr(security, "settings", config.settings)
    monkeypatch.setattr(config.settings, "data_dir", tmp_path)
    audit.init_db()

    def client(uid):
        c = TestClient(main.app, base_url=origin, headers={"origin": origin})
        c.cookies.set(config.settings.session_cookie_name, sso_cookie(monkeypatch, tmp_path, uid, host=uid == 3))
        return c

    return client(1), client(2), client(3)


def test_users_store_only_private_encrypted_credentials(accounts, tmp_path):
    a, b, host = accounts
    initial = a.get(PATH).json()
    assert initial["configured"] is False and initial["invalid"] is False
    assert any(item["id"] == "deepseek" for item in initial["providers"])
    for user, body in ((a, A), (b, B), (host, B)):
        response = user.put(PATH, json=body)
        assert response.status_code == 200 and response.json()["configured"]
        assert response.json()["model"] == body["model"]
        assert "no-store" in response.headers["cache-control"]
        assert "api_key" not in response.text and body["api_key"] not in response.text
    disk = (tmp_path / "users/1/hub_settings.json").read_text("utf-8")
    assert json.loads(disk)["personal_text_api_key"].startswith("enc:v1:")
    assert A["api_key"] not in disk
    assert a.get(PATH).json()["provider"] == A["provider"]
    assert b.get(PATH).json()["provider"] == B["provider"]
    assert a.get("/api/settings").status_code == 403
    assert "personal_text_" not in host.get("/api/settings").text
    with owner(1):
        assert not any(k.startswith("personal_text_") for k in hub_settings.visible())
    assert host.delete(PATH).json() == initial
    assert a.get(PATH).json()["configured"] and b.get(PATH).json()["configured"]


def test_grants_and_bad_inputs(accounts):
    a, b, _ = accounts
    b.cookies.clear()
    assert b.get(PATH).status_code == 401 and b.put(PATH, json=A).status_code == 401
    users.update_grants(1, list(account_access.MODULES), ["bi"])
    assert all(r.status_code == 403 for r in (a.get(PATH), a.put(PATH, json=A), a.delete(PATH)))
    users.update_grants(1, ["bi"], ["chat"])
    assert a.get(PATH).status_code == 200
    for change in ({"provider": "http://localhost"}, {"base_url": "https://invalid.test"},
                   {"api_key": "bad\nkey"}, {"api_key": "enc:v1:invalid"}, {"api_key": []},
                   {"model": ""}, {"uid": 1}, {"provider": ""}):
        response = a.put(PATH, json={**A, **change})
        assert response.status_code == 400 and A["api_key"] not in response.text
    assert not a.get(PATH).json()["configured"]


def mock_text(monkeypatch, handle):
    client = httpx.AsyncClient

    def offline(**kwargs):
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        return client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(ai.httpx, "AsyncClient", offline)
    monkeypatch.setattr(registry, "current", lambda: pytest.fail("must not fall back to a host service"))


def test_text_generation_uses_own_key_and_endpoint(accounts, monkeypatch):
    a, b, _ = accounts
    assert a.put(PATH, json=A).is_success and b.put(PATH, json=B).is_success

    def answer(request):
        body = json.loads(request.content)
        uid = security.workspace_id()
        target = {1: A, 2: B}[uid]
        assert request.headers["Authorization"] == "Bearer " + target["api_key"]
        assert str(request.url) == {1: "https://api.deepseek.com", 2: "https://api.openai.com/v1"}[uid] + "/chat/completions"
        assert body["messages"] == [{"role": "user", "content": f"question-{uid}"}]
        assert body["model"] == target["model"] and "tools" not in body
        msg = json.dumps({"choices": [{"delta": {"content": f"answer-{uid}"}}]})
        return httpx.Response(200, text=f"data: {msg}\n\ndata: [DONE]\n\n")

    mock_text(monkeypatch, answer)

    async def run(uid):
        with owner(uid):
            assert ai.has_text_provider()
            assert ai.generate_text_sync(f"question-{uid}") == f"answer-{uid}"
            assert await ai.run_text_chain(f"question-{uid}") == ("personal", f"answer-{uid}")
            return [part async for part in ai.stream_text(f"question-{uid}")]

    async def both():
        return await asyncio.gather(run(1), run(2))

    assert asyncio.run(both()) == [[("personal", "answer-1")], [("personal", "answer-2")]]


def test_upstream_errors_never_leak_or_fall_back(accounts, monkeypatch):
    a, _, _ = accounts
    assert a.put(PATH, json=A).is_success
    mock_text(monkeypatch, lambda _: httpx.Response(401, text=A["api_key"]))
    with owner(1):
        with pytest.raises(RuntimeError, match="401") as exc:
            asyncio.run(ai.generate_text("question"))
        assert A["api_key"] not in str(exc.value)
        hub_settings.save({"personal_text_api_key": ""})
        assert a.get(PATH).json()["invalid"]
        with pytest.raises(RuntimeError, match="不完整"):
            asyncio.run(ai.generate_text("question"))
        assert a.delete(PATH).is_success
        fallback = object()
        monkeypatch.setattr(registry, "current", lambda: fallback)
        assert ai._backend() is fallback


def test_console_generation_and_lookup_use_current_account(accounts, monkeypatch):
    a, b, _ = accounts
    assert a.put(PATH, json=A).is_success and b.put(PATH, json=B).is_success

    def answer(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        uid = security.workspace_id()
        assert f"question-{uid}" in prompt and f"question-{3-uid}" not in prompt
        assert request.headers["Authorization"] == "Bearer " + {1: A, 2: B}[uid]["api_key"]
        msg = json.dumps({"choices": [{"delta": {"content": f"answer-{uid}"}}]})
        return httpx.Response(200, text=f"data: {msg}\n\ndata: [DONE]\n\n")

    mock_text(monkeypatch, answer)
    sessions = "/api/brain/chat/sessions"
    for uid, user in enumerate([a, b], 1):
        sid = user.post(sessions, json={"mode": "general"}).json()["session"]["id"]
        response = user.post(f"{sessions}/{sid}/messages", json={"content": f"question-{uid}"})
        assert response.status_code == 200 and f"answer-{uid}" in response.text
        assert A["api_key"] not in response.text and B["api_key"] not in response.text


@pytest.mark.parametrize(("status", "hint"), [
    (400, "模型名称"), (401, "API 密钥"), (403, "模型使用权限"),
    (404, "模型名称"), (422, "输入长度"), (429, None), (503, None),
])
def test_console_model_failure_keeps_question_and_session(accounts, monkeypatch, status, hint):
    user, _, _ = accounts
    assert user.put(PATH, json=A).is_success
    sessions = "/api/brain/chat/sessions"
    sid = user.post(sessions, json={"mode": "general"}).json()["session"]["id"]
    url = f"{sessions}/{sid}"
    calls = []

    def reject(request):
        calls.append(request.url.host)
        return httpx.Response(status, text="private-provider-body " + A["api_key"])

    mock_text(monkeypatch, reject)
    response = user.post(url + "/messages", json={"content": "test-question"})
    assert calls == ["api.deepseek.com"]
    assert response.status_code == (424 if hint else 400)
    assert "private-provider-body" not in response.text and A["api_key"] not in response.text
    detail = response.json()["detail"]
    assert "问题已保留" in detail and (hint or "稍后再试") in detail
    assert user.get(PATH).json()["configured"]
    saved = user.get(url).json()["messages"]
    assert [(m["role"], m["content"]) for m in saved] == [("user", "test-question")]


def test_reject_incomplete_response_and_bad_settings(accounts, monkeypatch, tmp_path):
    from app.core.errors import ServiceError

    a, _, _ = accounts
    assert a.put(PATH, json=A).is_success
    partial = 'data: {"choices":[{"delta":{"content":"unfinished"}}]}\n'
    mock_text(monkeypatch, lambda _: httpx.Response(200, text=partial))
    with owner(1):
        with pytest.raises(RuntimeError, match="完整文本"):
            asyncio.run(ai.generate_text("question"))
        path = tmp_path / "users/1/hub_settings.json"
        path.write_text("{", encoding="utf-8")
        with pytest.raises(ServiceError, match="无法读取"):
            asyncio.run(ai.generate_text("question"))
        assert a.put(PATH, json=B).status_code == 500
        assert path.read_text("utf-8") == "{"
