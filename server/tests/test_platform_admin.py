"""Only synthetic identities, temporary SQLite files and mock issuer replies."""
import json
import secrets
import socket
import time
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from app.core import account_access, secret_env, tradeos, users
from app.core.config import settings
from app.core.errors import ServiceError
from app.routers.auth import router
from app.services import schedules
from app.services.agent_backends import host_link


ISSUER = "https://trade.test"
SELLER = "https://seller.trade.test"
BASE = "/api/auth/tradeos/admin/"


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(users, "_DB", tmp_path / "users.sqlite3")
    monkeypatch.setattr(schedules, "_db_path", lambda: tmp_path / "jobs.sqlite3")
    monkeypatch.setattr(host_link, "root", lambda: tmp_path)
    for key, value in {"tradeos_enabled": True, "tradeos_issuer": ISSUER, "tradeos_origin": SELLER,
                       "cookie_domain": "", "allowed_origins": [SELLER]}.items():
        monkeypatch.setattr(settings, key, value)
    keys = {key: secrets.token_urlsafe(32) for key in ("TRADEOS_SSO_SECRET", "SELLER_OS_ADMIN_BRIDGE_SECRET")}
    monkeypatch.setattr(secret_env, "get", lambda name, default="": keys.get(name, default))
    users.init_db()
    schedules.init_db()
    sub = secrets.token_urlsafe(32)
    account = users.tradeos_user(ISSUER, sub, "owner@example.test")
    app = FastAPI()
    app.add_exception_handler(ServiceError, lambda _, exc: JSONResponse(
        status_code=exc.status_code, content={"detail": exc.detail},
    ))
    app.include_router(router, prefix="/api/auth")
    with TestClient(app, base_url=SELLER) as client:
        client.headers["Authorization"] = "Bearer " + keys["SELLER_OS_ADMIN_BRIDGE_SECRET"]
        yield client, sub, account, keys


def test_platform_key_is_separate_and_bound_to_origin(setup):
    client, sub, _, keys = setup
    payload = {"subject": sub, "active": False}
    for headers in ({"authorization": ""}, {"authorization": "Bearer " + keys["TRADEOS_SSO_SECRET"]},
                    {"host": "other.test"}):
        assert client.post(BASE + "access", headers=headers, json=payload).status_code in (403, 503)
    assert client.post(BASE + "access", json={"subject": sub, "active": "false"}).status_code == 400
    keys["SELLER_OS_ADMIN_BRIDGE_SECRET"] = keys["TRADEOS_SSO_SECRET"]
    assert client.post(BASE + "accounts", json={"subjects": [sub]}).status_code == 503
    assert users.linked_accounts(ISSUER, [sub])[sub]["status"] == "active"


def test_lookup_has_no_side_effects_or_personal_data(setup):
    client, sub, account, _ = setup
    missing = secrets.token_urlsafe(32)
    for invalid in ([sub, sub], [], [1], [missing] * 101, ["bad"]):
        assert client.post(BASE + "accounts", json={"subjects": invalid}).status_code == 400
    result = client.post(BASE + "accounts", json={"subjects": [sub, missing]})
    assert "no-store" in result.headers["cache-control"]
    assert result.json() == {"accounts": {
        sub: {"status": "active", "created_at": account["created_at"]}, missing: {"status": "unopened"},
    }}
    assert client.post(BASE + "access", json={"subject": missing, "active": True}).status_code == 409
    assert len(users.list_users()) == 1


def test_suspension_blocks_login_and_jobs_and_preserves_other_identities(setup, monkeypatch):
    client, sub, account, _ = setup
    other = users.tradeos_user("https://other.test", sub, "other@example.test")
    users.update_grants(account["id"], list(account_access.MODULES), ["schedules"])
    task = schedules.create_task(name="test", cron="0 9 * * *", prompt="test",
                                 principal=users.identity_key(account), role="user")
    network = Mock(side_effect=AssertionError("must not call issuer for locally suspended account"))
    monkeypatch.setattr(tradeos.httpx, "post", network)
    body = {"subject": sub, "active": False}
    for _ in range(2):
        assert client.post(BASE + "access", json=body).json() == body
    assert users.get_by_id(other["id"])["status"] == "active"
    with pytest.raises(ValueError):
        users.tradeos_user(ISSUER, sub, account["email"])
    assert schedules.run_task_now(task, "scheduled")["status"] == "stopped"
    assert not network.called
    body["active"] = True
    assert client.post(BASE + "access", json=body).json() == body
    restored = users.tradeos_user(ISSUER, sub, account["email"])
    assert restored["id"] == account["id"] and restored["permissions"] == ["schedules"]
    # Deleted account fixture. Keep the link tombstone to prevent reactivation.
    with users._connect() as conn:
        conn.execute("DELETE FROM users WHERE id=?", (account["id"],))
    assert client.post(BASE + "access", json=body).status_code == 409
    assert users.linked_accounts(ISSUER, [sub])[sub]["status"] == "deleted"
    assert schedules.run_task_now(task)["status"] == "stopped"


def test_task_checks_owner_fresh_without_a_browser_session(setup, monkeypatch):
    _, sub, user, keys = setup
    from app.services import automation_steps

    task = schedules.create_task(name="test", cron="0 9 * * *", prompt="test",
                                 principal=users.identity_key(user), role="user")
    owner = schedules._task_principal(task)
    data = {"iss": ISSUER, "aud": "selleros", "sub": sub, "active": True}

    def post(url, **kwargs):
        assert url == ISSUER + "/api/auth/selleros/account"
        assert kwargs["json"] == {"sub": sub}
        assert kwargs["auth"] == ("selleros", keys["TRADEOS_SSO_SECRET"])
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return httpx.Response(200, json=data, request=httpx.Request("POST", url))

    monkeypatch.setattr(tradeos.httpx, "post", post)
    assert not schedules._check_linked_owner(task, owner)
    engine = Mock(side_effect=AssertionError("no business execution"))
    monkeypatch.setattr(automation_steps, "engine_for", engine)
    run = schedules.run_task_now(task, "scheduled")
    assert run["status"] == "stopped" and "共享自动化" in run["error"]
    data["active"] = False
    run = schedules.run_task_now(task, "scheduled")
    assert run["status"] == "stopped" and "跳过" in run["error"]
    data.update(active=True, sub=secrets.token_urlsafe(32))
    assert schedules.run_task_now(task)["status"] == "stopped"
    monkeypatch.setattr(tradeos.httpx, "post", Mock(side_effect=httpx.ReadTimeout("unavailable")))
    run = schedules.run_task_now(task)
    assert run["status"] == "stopped" and "无法核验" in run["error"]
    assert not engine.called and schedules.get_task(task["id"])["enabled"]


def test_worker_uses_snapshot_no_sync_and_no_model_data(setup):
    client, _, _, _ = setup
    result = client.post(BASE + "health").json()
    assert result["worker"] == "unknown"
    assert set(result) == {"service", "version", "worker", "scheduler", "tasks"}
    assert result["tasks"] == {"enabled": 0, "running": 0}
    with socket.socket(socket.AF_UNIX) as sock:
        sock.bind(str(host_link.endpoint()))
        for age, expected in [(0, "online"), (host_link.FRESH + 5, "offline")]:
            host_link.snapshot().write_text(json.dumps({"items": {"private": {}}, "at": time.time() - age}))
            result = client.post(BASE + "health")
            assert result.json()["worker"] == expected and "private" not in result.text


def test_real_middleware_accepts_only_service_requests(setup, monkeypatch):
    from app import main

    _, sub, _, keys = setup
    monkeypatch.setattr(main, "_ALLOWED", {SELLER})
    # No lifespan. Exercise the deployed middleware and router, never background jobs.
    client = TestClient(main.app, base_url=SELLER)
    client.headers["Authorization"] = "Bearer " + keys["SELLER_OS_ADMIN_BRIDGE_SECRET"]
    body = {"subjects": [sub]}
    assert client.post(BASE + "accounts", json=body).status_code == 200
    assert client.post(BASE + "health", json={}).status_code == 200
    assert client.post(BASE + "access", json={"subject": sub, "active": False}).status_code == 200
    for headers in ({"authorization": "Bearer wrong"}, {"origin": ISSUER}, {"cookie": "fake=1"}):
        assert client.post(BASE + "accounts", json=body, headers=headers).status_code == 403
    assert client.post("/api/auth/logout").status_code == 403


def test_monitor_reads_only_counts_and_does_not_create_a_missing_database(setup, tmp_path, monkeypatch):
    task = schedules.create_task(name="secret", cron="0 9 * * *", prompt="secret",
                                 principal="user", role="user")
    schedules._start_run(task["id"], "scheduled")
    assert schedules.platform_summary() == {"enabled": 1, "running": 1}
    path = tmp_path / "absent.sqlite3"
    monkeypatch.setattr(schedules, "_db_path", lambda: path)
    assert schedules.platform_summary() is None and not path.exists()


@pytest.fixture()
def maintenance(setup, tmp_path, monkeypatch):
    from app.core import audit, config, jobs
    from app.services import ivyea_agent_service, skill_repo

    # Earlier tests may reload config after the auth router has been imported.
    monkeypatch.setattr(config.settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(skill_repo, "SKILLS_ROOT", tmp_path / "skills")
    monkeypatch.setattr(ivyea_agent_service, "availability", lambda: {
        "available": True, "health": {"model": {"model": "private-model", "key_status": "ok"}},
    })
    monkeypatch.setattr(ivyea_agent_service, "ensure_available", Mock(side_effect=AssertionError))
    jobs.init_db()
    audit.init_db()
    return setup[0]


OPS = BASE + "maintenance"
ARCHIVES = OPS + "/backups"
SUBMIT = OPS + "/backup"


def test_maintenance_host_scope_and_partial_update(maintenance, tmp_path):
    from app.core import audit, security

    client = maintenance
    raw = {"global_agent": "", "future": 123, "bi_sync_enabled": False,
           "password_hash": "private-password", "lingxing_accounts": "private-account"}
    cfg = tmp_path / "hub_settings.json"
    cfg.write_text(json.dumps(raw))
    private = tmp_path / "users/1/hub_settings.json"
    private.parent.mkdir(parents=True)
    private.write_text('{"global_agent":"codex","bi_sync_enabled":true}')
    original = private.read_bytes()
    skill = tmp_path / "skills/demo/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("private-code")
    snapshot = client.post(OPS, json={"actor": 4})
    assert snapshot.status_code == 200 and "private" not in snapshot.text
    body = snapshot.json()
    assert body["skills"] == ["demo"] and body["config"]["global_agent"] == "ivyea"
    assert body["agents"][0]["ready"] and not (tmp_path / ".master.key").exists()
    update = {"actor": 4, "revision": body["revision"], "changes": {"agent_cli_concurrency": 6}}
    for change in ({"password_hash": "x"}, {"bi_sync_enabled": True}, {"alert_threshold": True},
                   {"global_agent": "local-codex"}, {"ivyea_agent_auto_start": "true"},
                   {"agent_cli_concurrency": 17}, {"skill_market_allow_class_b": True}):
        assert client.post(OPS + "/settings", json={**update, "changes": change}).status_code in (400, 409)
    assert json.loads(cfg.read_bytes()) == raw
    token = security.current_user.set({"role": "user", "email": "tradeos:1", "id": 1})
    try:
        assert client.post(OPS + "/settings", json=update).status_code == 400
    finally:
        security.current_user.reset(token)
    response = client.post(OPS + "/settings", json=update)
    assert response.status_code == 200 and response.json()["config"]["agent_cli_concurrency"] == 6
    assert client.post(OPS + "/settings", json=update).status_code == 409
    assert json.loads(cfg.read_bytes()) == {**raw, **update["changes"]}
    assert private.read_bytes() == original
    with audit._connect() as conn:
        assert conn.execute("SELECT actor_id, target FROM audit_log WHERE module='tradeos'").fetchall()[0][:] == (
            "tradeos:4", "agent_cli_concurrency",
        )
    cfg.write_text("{")
    assert client.post(OPS + "/settings", json=update).status_code == 409 and cfg.read_text() == "{"
    cfg.write_text('{"api_key":"enc:v1:AAAAAAAAAAAAAAAAAAAAAAAAAAAA"}')
    assert client.post(OPS, json={"actor": 4}).status_code == 409
    assert not (tmp_path / ".master.key").exists()


def test_deployed_maintenance_allowlist(maintenance, setup, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "_ALLOWED", {SELLER})
    client = TestClient(main.app, base_url=SELLER)
    client.headers["Authorization"] = "Bearer " + setup[3]["SELLER_OS_ADMIN_BRIDGE_SECRET"]
    for route in (OPS, OPS + "/settings", ARCHIVES, SUBMIT):
        for headers in ({"origin": SELLER}, {"cookie": "x=y"}, {"referer": SELLER},
                        {"authorization": "Bearer fake"}):
            assert client.post(route, json={"actor": 1}, headers=headers).status_code == 403
        assert client.post(route, json={"actor": True}).status_code == 400
        assert client.post(route, json={"actor": 1, "url": "file:///etc"}).status_code == 400
    assert client.post(OPS, json={"actor": 1}).status_code == 200
    assert client.post(ARCHIVES, json={"actor": 1}).status_code == 200
    assert client.post(OPS + "/arbitrary", json={}).status_code == 403


def _command(action, item=None, previous="", actor=1):
    name = item["name"] if item else ""
    return {"actor": actor, "action": action, "previous": previous,
            "name": name, "version": item["version"] if item else "",
            "confirm": {"create": "创建备份", "preview": "", "restore": "恢复 " + name}[action]}


def test_isolated_restore_pins_operator_preview_and_archive(maintenance, tmp_path):
    from app.core import jobs

    client = maintenance
    source = tmp_path / "internal.txt"
    source.write_text("private-backup-data")
    daily = jobs.create_daily_backup("2025-01-01")
    jobs.fail(daily, "数据库快照失败 db/private-name")
    first = client.post(ARCHIVES, json={"actor": 1})
    assert "private" not in first.text and first.json()["daily"]["reason"] == "database"
    assert not (tmp_path / "backups").exists()
    create = _command("create")
    assert client.post(SUBMIT, json={**create, "confirm": ""}).status_code == 400
    jid = client.post(SUBMIT, json=create).json()["id"]
    assert client.post(SUBMIT, json=create).status_code == 409
    receipt = client.post(ARCHIVES, json={"actor": 1}).json()
    assert receipt["job"]["status"] == "succeeded"
    item, = receipt["archives"]
    assert client.post(SUBMIT, json=_command("restore", item, jid)).status_code == 409
    for name in ("../" + item["name"], "/etc/passwd", item["name"].replace("manual", "manual-key")):
        assert client.post(SUBMIT, json=_command("preview", {**item, "name": name}, jid)).status_code == 400
    preview = client.post(SUBMIT, json=_command("preview", item, jid)).json()["id"]
    target = tmp_path / "backups" / f"restored-{preview}"
    receipt = client.post(ARCHIVES, json={"actor": 1})
    assert not target.exists() and "private" not in receipt.text and str(tmp_path) not in receipt.text
    assert receipt.json()["job"]["expires"] > time.time()
    assert client.post(ARCHIVES, json={"actor": 2}).json()["job"]["expires"] == 0
    command = _command("restore", item, preview)
    for invalid in ({"actor": 2}, {"confirm": True}, {"confirm": "恢复"}, {"path": str(tmp_path)}):
        assert client.post(SUBMIT, json={**command, **invalid}).status_code in (400, 409)
    source.write_text("changed after preview")
    assert client.post(SUBMIT, json=command).status_code == 200
    result = client.post(ARCHIVES, json={"actor": 1}).json()
    assert result["job"]["status"] == "succeeded" and result["restored"] == [preview]
    assert (target / source.name).read_text() == "private-backup-data"
    assert source.read_text() == "changed after preview"
    assert client.post(SUBMIT, json=command).status_code == 409


def test_expired_changed_linked_and_broken_archive(maintenance, tmp_path):
    from app.core import backup, jobs

    archive = backup.create(daily=True)
    link = archive.with_name(archive.name.replace("daily", "manual"))
    link.symlink_to(archive)
    client = maintenance
    item, = client.post(ARCHIVES, json={"actor": 1}).json()["archives"]
    preview = client.post(SUBMIT, json=_command("preview", item)).json()["id"]
    with jobs._connect() as conn:
        conn.execute("UPDATE jobs SET finished_at=finished_at-901 WHERE id=?", (preview,))
    assert client.post(SUBMIT, json=_command("restore", item, preview)).status_code == 409
    latest = client.post(SUBMIT, json=_command("preview", item, preview)).json()["id"]
    archive.write_bytes(b"invalid")
    assert client.post(SUBMIT, json=_command("restore", item, latest)).status_code == 409
    changed, = client.post(ARCHIVES, json={"actor": 1}).json()["archives"]
    client.post(SUBMIT, json=_command("preview", changed, latest))
    job = client.post(ARCHIVES, json={"actor": 1}).json()["job"]
    assert job["status"] == "failed" and job["expires"] == 0
    assert not list(archive.parent.glob("restored-*"))


def test_delayed_or_repeated_claim_never_replays_a_backup(maintenance, monkeypatch):
    import threading

    from app.core import jobs
    from app.services import platform_backups as ops

    work = Mock(return_value={"name": "dummy"})
    monkeypatch.setattr(ops, "_work", work)
    stale = ops.submit({"actor": 1, **_command("create")})["id"]
    with jobs._connect() as conn:
        conn.execute("UPDATE jobs SET created_at=created_at-121 WHERE id=?", (stale,))
    ops.execute(stale, 1, "create")
    assert ops.overview({"actor": 1})["job"]["status"] == "orphaned"
    assert not work.called
    first = ops.submit({"actor": 1, **_command("create", previous=stale)})["id"]
    ops.execute(first, 2, "create")
    assert not work.called
    ops.execute(first, 1, "create")
    with jobs._connect() as conn:
        conn.execute("UPDATE jobs SET created_at=created_at+3600 WHERE id=?", (first,))
    second = ops.submit({"actor": 1, **_command("create", previous=first)})["id"]
    assert ops.overview({"actor": 1})["job"]["id"] == second
    with pytest.raises(ServiceError):
        ops.submit({"actor": 1, **_command("create", previous=first)})

    started, unblock = threading.Event(), threading.Event()

    def pending(jid):
        started.set()
        assert unblock.wait(5)
        return {"name": "dummy"}

    work.side_effect = pending
    worker = threading.Thread(target=ops.execute, args=(second, 1, "create"))
    worker.start()
    try:
        assert started.wait(3)
        with jobs._connect() as conn:
            conn.execute("UPDATE jobs SET lease_until=0 WHERE id=?", (second,))
        ops.execute(second, 1, "create")
        assert work.call_count == 2
        jobs.recover_orphans()
    finally:
        unblock.set()
        worker.join(5)
    assert not worker.is_alive()
    assert jobs.get(second)["status"] == "orphaned" and jobs.get(second)["result"] is None


def test_cancelled_http_wait_does_not_cancel_the_disk_receipt(maintenance, monkeypatch):
    import asyncio
    import threading

    from app.core import jobs
    from app.services import platform_backups as ops

    started, finish, ended = threading.Event(), threading.Event(), threading.Event()

    def work(jid):
        started.set()
        assert finish.wait(5)
        return {"bytes": 5}

    monkeypatch.setattr(ops, "_work", work)
    jid = ops.submit({"actor": 1, **_command("create")})["id"]

    def write():
        try:
            ops.execute(jid, 1, "create")
        finally:
            ended.set()

    async def disconnect():
        waiter = asyncio.create_task(asyncio.to_thread(write))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            assert jobs.get(jid)["status"] == "running"
        finally:
            finish.set()
        assert await asyncio.to_thread(ended.wait, 3)

    asyncio.run(disconnect())
    assert jobs.get(jid)["result"] == {"bytes": 5} and jobs.get(jid)["status"] == "succeeded"
