"""Exercise both generations of console APIs without a live Agent or provider."""
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.core import security, users
from app.routers import ivyea_agent as agent
from app.services import console_sessions as sessions


@pytest.fixture
def console(tmp_path, monkeypatch):
    from app.main import app

    monkeypatch.setattr(security.settings, "data_dir", tmp_path)
    monkeypatch.setattr(sessions, "_db_path", lambda: tmp_path / "console.sqlite3")
    sessions.init_db()
    sessions.register_session("mine", "tradeos:2")
    sessions.register_session("other", "tradeos:3")
    from conftest import sso_cookie
    from app.core.account_access import MODULES

    cookies = {i: sso_cookie(monkeypatch, tmp_path, i, host=i == 1) for i in range(1, 5)}
    users.update_grants(4, list(MODULES), [])
    sessions.register_session("old", security.settings.admin_user)
    origin = "https://example.test"
    monkeypatch.setattr("app.main._ALLOWED", {origin})
    client = TestClient(app, base_url=origin, headers={"origin": origin})
    def login(uid):
        client.cookies.set(security.settings.session_cookie_name,
                           cookies[1 if uid == "admin" else uid])
        return client
    return login


BASE = "/api/ivyea-agent"


def test_old_list_and_detail_obey_index(console, monkeypatch):
    rows = [{"id": k} for k in ["other", "unowned", "mine", "old"]]
    monkeypatch.setattr(agent.svc, "chat_sessions", lambda limit: {"ok": True, "sessions": rows[:limit]})
    monkeypatch.setattr(agent.svc, "chat_session", lambda sid, *_: {"session": {"id": sid}})
    url = BASE + "/chat/sessions"
    me = console(2).get("/api/auth/me")
    assert me.json()["account_id"] == "2" and me.headers["cache-control"] == "private, no-store"
    assert console("admin").get("/api/auth/me").json()["account_id"] == "1"
    assert console(4).get(url).status_code == 403
    for uid in (2, 3):
        assert console(uid).get(url).status_code == 403
    host = console("admin")
    assert host.get(url).json()["sessions"] == [{"id": "unowned"}, {"id": "old"}]
    assert host.get(url + "/old").json()["session"]["id"] == "old"
    for sid in ("mine", "other"):
        assert host.get(url + "/" + sid).status_code == 403


@pytest.mark.parametrize("sid", ["other", "unowned"])
def test_foreign_requests_do_not_reach_agent(console, monkeypatch, sid):
    stop = Mock(side_effect=AssertionError("other account reached agent"))
    for name in ("chat", "chat_stream", "ensure_available", "chat_session", "chat_session_delete"):
        monkeypatch.setattr(agent.svc, name, stop)
    client = console(2)
    detail = BASE + "/chat/sessions/" + sid
    assert client.get(detail).status_code == 403
    assert client.delete(detail).status_code == 403
    assert client.get(BASE + "/console/agent", params={"session_id": sid}).status_code == 403
    for endpoint in ("/chat", "/chat/stream"):
        assert client.post(BASE + endpoint, json={"session_id": sid, "message": "continue"}).status_code == 403
    stop.assert_not_called()
    assert sessions.can_access("other", "tradeos:3", False)


def test_register_new_chat_and_delete_only_owned(console, monkeypatch):
    monkeypatch.setattr(agent.svc, "chat_create", lambda payload: {"ok": True, "session": {"id": "new"}})
    monkeypatch.setattr(agent.svc, "chat", lambda payload: {"ok": True, "session_id": "once"})
    delete = Mock(return_value={"ok": True})
    monkeypatch.setattr(agent.svc, "chat_session_delete", delete)
    url = BASE + "/chat/sessions"
    assert console(2).post(url, json={"title": "new"}).status_code == 403
    assert console(1).post(url, json={"title": "new"}).status_code == 200
    assert console(1).post(BASE + "/chat", json={"message": "test"}).status_code == 200
    for sid in ["new", "once"]:
        assert sessions.can_access(sid, security.settings.admin_user, False)
        assert console(3).delete(url + "/" + sid).status_code == 403
        assert console(1).delete(url + "/" + sid).status_code == 200
        assert sessions.session_row(sid) is None
    assert delete.call_count == 2


@pytest.mark.parametrize("board", ["market", "playbook"])
def test_history_write_delete_and_clear_are_per_account(console, board):
    path = f"/api/{board}/history"
    data = {"id": "same", "mode": "keyword", "query": "test", "marketplace": "US", "ts": 100}
    for uid in (2, 3):
        assert console(uid).post(path, json={**data, "report": f"private-{uid}"}).status_code == 200
    assert console(2).get(path).json()[0]["report"] == "private-2"
    assert console(2).delete(path + "/same").status_code == 200
    assert console(2).delete(path).status_code == 200
    assert console(3).get(path).json()[0]["report"] == "private-3"


def test_brain_transcripts_and_import_markers_are_private(console, tmp_path, monkeypatch):
    from app.services import brain_chat_service as chat, brain_front as brain

    monkeypatch.setattr(chat, "DB_PATH", tmp_path / "legacy.sqlite3")
    root = "/api/brain/chat/sessions"
    assert console(4).get(root).status_code == 403
    ids = {}
    for uid in (1, 2, 3):
        client = console(uid)
        assert client.get(root).json()["sessions"] == []
        sid = client.post(root, json={"title": f"chat-{uid}"}).json()["session"]["id"]
        ids[uid] = sid
        token = security.current_user.set({"id": uid, "role": "user", "email": f"tradeos:{uid}"})
        try:
            brain._save_migration_map({sid: f"agent-{uid}"})
            item = chat.commit_chat_answer(sid, "my private note", [])
        finally:
            security.current_user.reset(token)
    assert not (tmp_path / "legacy.sqlite3").exists()
    assert len(set(ids.values())) == 3
    for uid in (1, 2, 3):
        client = console(uid)
        assert [s["id"] for s in client.get(root).json()["sessions"]] == [ids[uid]]
        for other, sid in ids.items():
            if uid == other:
                assert client.get(root + "/" + sid).json()["messages"][0]["content"] == "my private note"
                continue
            assert client.get(root + "/" + sid).status_code == 400
            assert client.patch(root + "/" + sid, json={"title": "changed"}).status_code == 400
        token = security.current_user.set({"id": uid, "role": "user", "email": f"tradeos:{uid}"})
        try:
            assert brain._load_migration_map() == {ids[uid]: f"agent-{uid}"}
        finally:
            security.current_user.reset(token)
    assert console(2).delete("/api/brain/chat/messages/" + item["id"]).json()["deleted"] is False
    assert console(3).get(root + "/" + ids[3]).json()["messages"][0]["id"] == item["id"]


def test_report_cancellation_uses_both_user_and_job(tmp_path, monkeypatch):
    from app.services.insight import jobs

    monkeypatch.setattr(security.settings, "data_dir", tmp_path)
    monkeypatch.setattr(jobs, "_tasks", {})
    tasks = {2: Mock(), 3: Mock()}
    for uid, task in tasks.items():
        task.done.return_value = False
        token = security.current_user.set({"role": "user", "id": uid})
        try:
            jobs._tasks[jobs.root_dir() / "abc123"] = task
        finally:
            security.current_user.reset(token)
    token = security.current_user.set({"role": "user", "id": 2})
    try:
        assert jobs.cancel("abc123")
        tasks[2].cancel.assert_called_once()
        tasks[3].cancel.assert_not_called()
    finally:
        security.current_user.reset(token)


def test_only_admin_reads_or_refreshes_service_diagnostics(console, monkeypatch):
    from app.services import connections, inbox_service

    row = {"id": "mail", "name": "mail", "state": "error", "pitch": "mail", "detail": "private",
               "sources": [{"detail": "private"}], "summary": "private", "steps": [{"hint": "private"}]}
    monkeypatch.setattr(connections, "snapshot", lambda: {"items": [row], "stale": ["mail"]})
    refresh = Mock()
    monkeypatch.setattr(connections, "start_background_refresh", refresh)
    res = console(4).get("/api/connections")
    assert res.status_code == 403 and "private" not in res.text
    assert console(4).get("/api/connections/source-health").status_code == 403
    refresh.assert_not_called()
    assert console("admin").get("/api/connections").json()["items"] == [row]
    refresh.assert_called_once_with(["mail"])
    monkeypatch.setattr(agent.svc, "availability", lambda: {"available": False, "error": "private"})
    assert "private" not in str(inbox_service._connections(False))
