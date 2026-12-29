"""Exercise the real app using a temporary database, isolated files and no remote calls."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.core import account_access, audit, host_access, hub_settings, security, tradeos, users
from app.services import assistant_media, schedules
from conftest import sso_cookie


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    from app import main
    from app.core import config
    from app.routers import auth

    settings = config.settings
    for mod in (auth, security, host_access, users):
        monkeypatch.setattr(mod, "settings", settings)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    origin = "https://seller.example.test"
    monkeypatch.setattr(main, "_ALLOWED", {origin})
    monkeypatch.setattr(schedules, "_db_path", lambda: tmp_path / "schedules.sqlite3")
    monkeypatch.setattr(schedules, "_main_loop", None)
    monkeypatch.setattr(assistant_media, "_FILES_DIR", tmp_path / "files")
    monkeypatch.setattr(tradeos, "task_account_active", lambda subject: True)
    schedules.init_db()
    audit.init_db()

    def signed(uid):
        client = TestClient(main.app, base_url=origin, headers={"origin": origin})
        client.cookies.set(settings.session_cookie_name, sso_cookie(monkeypatch, tmp_path, uid, host=uid == 3))
        return client

    return signed(1), signed(2), signed(3)


def test_only_sso_and_exact_subject_can_open_host(workspace, monkeypatch):
    one, other, host = workspace
    path = "/api/agents/health"
    assert host.get(path).status_code == 200
    assert host.get("/api/auth/me").json()["role"] == "user"
    for client in (one, other):
        assert client.get(path, headers={"selleros.internal_actor": "admin"}).status_code == 403
        assert client.get("/api/auth/permissions").status_code == 403
        assert client.get("/api/host/schedules").status_code == 403
        assert client.get("/api/host/brain/company").status_code == 403
        assert client.get("/api/brain/company").status_code == 403
    with users._connect() as conn:
        conn.execute("UPDATE users SET permissions=? WHERE id=1", (json.dumps(["agents", "servmon"]),))
    assert not one.get("/api/auth/me").json()["permissions"]
    assert one.get(path).status_code == 403
    monkeypatch.setattr(security.settings, "host_admin", host_access.binding(3, security.settings.tradeos_issuer, "other"))
    assert host.get(path).status_code == 403
    assert host.get("/api/auth/me").json()["host_admin"] is False
    host.cookies.clear()
    host.cookies.set(security.settings.session_cookie_name, security._serializer.dumps({"r": "admin", "id": "admin"}))
    assert host.get(path).status_code == 401
    assert host.get("/api/auth/me").status_code == 401
    paths = {r.path for r in host.app.routes}
    assert paths.isdisjoint({"/api/auth/login", "/api/auth/register", "/api/auth/change-password",
                             "/api/auth/admin/users", "/api/agents/auth/user", "/api/agents/auth/logout"})


def test_account_grants_revoke_without_new_login_and_no_implicit_host_right(workspace):
    one, other, host = workspace
    catalog = host.get("/api/auth/permissions").json()
    assert catalog["modules"] == account_access.MODULES
    assert [r["id"] for r in catalog["accounts"] if r["host_admin"]] == [3]
    path = "/api/auth/permissions/1"
    body = {"previous": list(account_access.MODULES), "permissions": []}
    assert one.put(path, json=body).status_code == 403
    assert host.put("/api/auth/permissions/3", json=body).status_code == 409
    for invalid in (["agents"], ["host_admin"], ["store"], ["mail", "mail"]):
        assert host.put(path, json={**body, "permissions": invalid}).status_code == 409
    assert host.put(path, json={**body, "host_admin": True}).status_code == 422
    assert host.put(path, json=body).status_code == 200
    assert host.put(path, json=body).status_code == 409
    assert one.get("/api/auth/me").json()["permissions"] == []
    assert other.get("/api/auth/me").json()["permissions"] == body["previous"]
    for url in ("/api/bi/status", "/api/bi/store/inventory", "/api/schedules", "/api/amazon/source",
                "/api/brain/chat/sessions", "/api/brain/files", "/api/assistant/status",
                "/api/image-translate/langs", "/api/mail/connection", "/api/listing/projects"):
        assert one.get(url).status_code == 403, url
    assert host.put(path, json={"previous": [], "permissions": ["chat"]}).status_code == 200
    chat = "/api/brain/chat/sessions"
    assert one.post(chat, json={"mode": "knowledge"}).status_code == 403
    sid = one.post(chat, json={"mode": "general"}).json()["session"]["id"]
    assert one.post(f"{chat}/{sid}/messages", json={"content": "check", "semantic": True}).status_code == 403
    assert host.get(f"{chat}/{sid}").status_code == 400
    assert one.get("/api/agents/health").status_code == 403
    with users._connect() as conn:
        conn.execute("UPDATE users SET permissions=? WHERE id=3", (json.dumps([account_access.NONE]),))
    assert host.get("/api/agents/health").status_code == 200
    assert host.get("/api/bi/status").status_code == 403


def test_host_and_personal_jobs_and_files_remain_separate(workspace):
    one, other, host = workspace
    job = {"name": "archived", "cron": "0 8 * * *", "prompt": "history", "enabled": False}
    old = schedules.create_task(**job, principal=security.settings.admin_user, role="admin")
    mine = host.post("/api/schedules", json=job).json()["task"]
    theirs = one.post("/api/schedules", json=job).json()["task"]
    assert not schedules.get_task(old["id"])["enabled"]
    for client, path, ids in [(host, "/api/host/schedules", [old["id"]]),
                              (host, "/api/schedules", [mine["id"]]),
                              (one, "/api/schedules", [theirs["id"]]), (other, "/api/schedules", [])]:
        assert [r["id"] for r in client.get(path).json()["tasks"]] == ids
    assert host.delete("/api/host/schedules/" + theirs["id"]).status_code == 404
    users.update_grants(1, list(account_access.MODULES), ["chat"])
    assert schedules.run_task_now(theirs)["status"] == "stopped"
    assert not schedules.get_task(old["id"])["enabled"]
    token = security.current_user.set({"id": "admin", "role": "admin"})
    try:
        url = assistant_media.store_session_file(b"archived", "owner.txt")
    finally:
        security.current_user.reset(token)
    assert url.startswith("/api/host/assistant/")
    assert host.get(url).content == b"archived"
    assert one.get(url).status_code == 403
    assert host.get(url.replace("/host/", "/")).status_code == 404

    def read(i):
        path = "/api/host/schedules" if i % 2 else "/api/schedules"
        return host.get(path).json()["tasks"][0]["id"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(read, range(8))) == [mine["id"], old["id"]] * 4


def test_original_settings_roundtrip_without_login_or_password_updates(workspace):
    path = hub_settings._path()
    path.write_text(json.dumps({"password_hash": "inactive", "setup_done": True}))
    result = hub_settings.save({"password_hash": "discarded", "setup_done": False})
    assert "password_hash" not in result and "password_hash" not in hub_settings.visible()
    assert json.loads(path.read_text())["password_hash"] == "inactive"


def test_deployment_binding_checks_existing_owner_only(workspace, monkeypatch, capsys):
    import sys
    from app import host_binding

    monkeypatch.setattr(host_binding, "settings", security.settings)
    monkeypatch.setattr(tradeos, "configured", lambda: True)
    monkeypatch.setattr(sys, "argv", ["host_binding", "3"])
    host_binding.main()
    assert capsys.readouterr().out.strip() == security.settings.host_admin
    for argument in ("42", "0"):
        monkeypatch.setattr(sys, "argv", ["host_binding", argument])
        with pytest.raises(SystemExit):
            host_binding.main()
    monkeypatch.setattr(sys, "argv", ["host_binding", "3"])
    monkeypatch.setattr(tradeos, "task_account_active", lambda subject: False)
    with pytest.raises(SystemExit):
        host_binding.main()
    assert capsys.readouterr().out == ""
    assert len(users.list_users()) == 3


def test_personal_connections_use_product_grants_and_never_host_access(workspace):
    one, other, host = workspace
    path = "/api/auth/permissions/1"
    image = "/api/image-translate/connection"
    model = "/api/personal-model"
    enabled = list(account_access.MODULES)

    def allow(grants):
        nonlocal enabled
        response = host.put(path, json={"previous": enabled, "permissions": grants})
        assert response.status_code == 200
        enabled = grants

    allow(["listing"])
    assert one.get("/api/settings").status_code == 403
    assert one.get("/api/image-translate/langs").status_code == 403
    assert one.get("/api/image-translate/workspace").status_code == 403
    assert one.get("/api/mail/connection").status_code == 403
    assert one.get("/api/amazon/source?provider=all").status_code == 403
    assert one.get(model).status_code == 200
    value = {"api_key": "image-account-one", "model": "example"}
    assert one.put(image, json=value).json()["image_ready"]
    assert value["api_key"] not in one.get(image).text
    assert not other.get(image).json()["image_ready"]
    assert not host.get(image).json()["image_ready"]
    allow(["bi"])
    for url in (image, model):
        assert one.get(url).status_code == 403
        assert one.delete(url).status_code == 403
        assert one.put(url, json=value).status_code == 403
    assert one.get("/api/bi/status").json()["personal"]["appid"] == ""
    allow(["image-translate"])
    assert one.get(image).json()["image_model"] == "example"
    assert one.get(model).status_code == 403
    assert not one.delete(image).json()["image_ready"]


def test_editing_another_connection_preserves_existing_personal_settings(workspace, tmp_path):
    one, _, _ = workspace
    url = "/api/image-translate/connection"
    path = tmp_path / "users" / "1" / "hub_settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    original = {"mail_password": "enc:v1:unreadable", "unknown_legacy_key": "legacy", "bi_sync_enabled": True}
    path.write_text(json.dumps(original), encoding="utf-8")
    value = {"api_key": "private-account-one", "model": "example"}
    assert one.put(url, json=value).status_code == 200
    after = json.loads(path.read_text(encoding="utf-8"))
    assert all(after[k] == v for k, v in original.items())
    assert value["api_key"] not in path.read_text(encoding="utf-8")
    path.write_text("{broken", encoding="utf-8")
    assert one.delete(url).status_code == 500
    assert path.read_text(encoding="utf-8") == "{broken"
