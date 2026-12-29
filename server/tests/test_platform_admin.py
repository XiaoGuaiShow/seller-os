"""Only synthetic identities, temporary SQLite files and mock issuer replies."""
import json
import secrets
import socket
import time
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import secret_env, tradeos, users
from app.core.config import settings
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
    for key, value in dict(tradeos_enabled=True, tradeos_issuer=ISSUER, tradeos_origin=SELLER,
                           cookie_domain="", allowed_origins=[SELLER]).items():
        monkeypatch.setattr(settings, key, value)
    keys = {key: secrets.token_urlsafe(32) for key in ("TRADEOS_SSO_SECRET", "SELLER_OS_ADMIN_BRIDGE_SECRET")}
    monkeypatch.setattr(secret_env, "get", lambda name, default="": keys.get(name, default))
    users.init_db()
    schedules.init_db()
    sub = secrets.token_urlsafe(32)
    account = users.tradeos_user(ISSUER, sub, "owner@example.test")
    app = FastAPI()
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
    users.set_permissions(account["id"], "owner", ["agents"])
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
    assert restored["id"] == account["id"] and restored["permissions"] == ["agents"]
    users.delete_user(account["id"])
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
