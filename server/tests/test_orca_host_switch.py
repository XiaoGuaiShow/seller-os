"""只使用虚构数据和内存中的命令桩，绝不调用宿主机程序。"""
import copy
import json
import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from app.core import audit, security
from app.core.config import settings
from app.core.errors import ServiceError
from app.services.quota import orca, orca_host, service

UID = "23456789-aaaa-bbbb-cccc-123456789012"
SYSTEM = "codex-system-default"


def listing(active=UID):
    def limits(uid, plan, used):
        return {"status": "ok", "planType": plan, "updatedAt": int(time.time()*1000),
                "usageMetadata": {"readingAccount": {"accountId": uid, "runtime": "host"}},
                "weekly": {"usedPercent": used}}
    q = {UID: limits(UID, "pro", 45), None: limits(None, "promax", 79)}
    other = None if active else UID
    return {"ok": True, "result": {
        "codex": {"accounts": [{"id": UID, "managedHomeRuntime": "host",
                                 "email": "private@example.invalid", "providerAccountId": "managed-user"}],
                  "activeAccountId": active, "activeAccountIdsByRuntime": {"host": active},
                  "systemDefault": {"hasAuth": True, "providerAccountId": "system-user"}},
        "rateLimits": {"codex": q[active], "inactiveCodexAccounts": [
            {"accountId": other or SYSTEM, "rateLimits": q[other]}]}}}


@pytest.fixture
def host(monkeypatch):
    h = orca_host.Host()
    h.current = listing()
    h.commands = []

    def command(*args):
        if args == ("list",):
            return copy.deepcopy(h.current)
        assert args[:-1] == ("select", "--agent", "codex", "--account")
        h.commands.append(args[-1])
        h.current = listing(None if args[-1] == "system" else UID)
        return {"ok": True}
    monkeypatch.setattr(orca_host, "_account", command)
    return h


def test_roundtrip_replay_and_privacy(host):
    before = host.handle("sync")["rows"]
    assert all(x not in json.dumps(before) for x in (UID, "@", "system-user", "managed-user", "accountId"))
    token = before["codex:system"]["switch"]
    assert "switch" not in before["codex:current"]
    assert token == host.handle("sync")["rows"]["codex:system"]["switch"]
    after = host.handle(token)
    assert after["result"] == "ok"
    assert after["rows"]["codex:current"]["system"] is True
    assert after["rows"]["codex:current"]["plan"] == "Pro Max"
    assert host.handle(token)["result"] == "stale"
    back = host.handle(after["rows"]["codex:1"]["switch"])
    assert back["result"] == "ok" and back["rows"]["codex:current"]["plan"] == "Pro"
    assert host.handle(token)["result"] == "stale"
    assert host.commands == ["system", UID]


def test_lagging_quota_does_not_hide_return_action(host):
    host.current = listing(None)
    host.current["result"]["rateLimits"] = listing()["result"]["rateLimits"]
    rows = host.handle("sync")["rows"]
    assert not rows["codex:current"]["windows"]
    assert "switch" in rows["codex:1"]
    assert not rows["codex:1"]["windows"]
    assert host.handle(rows["codex:1"]["switch"])["result"] == "ok"


@pytest.mark.parametrize("change", ["removed", "runtime", "source", "replaced", "unapproved", "duplicate"])
def test_never_select_stale_or_unknown(host, change):
    token = host.handle("sync")["rows"]["codex:system"]["switch"]
    cfg = host.current["result"]["codex"]
    if change == "removed":
        cfg["systemDefault"]["hasAuth"] = False
    elif change == "runtime":
        cfg["accounts"][0]["managedHomeRuntime"] = "wsl"
    elif change == "source":
        host.current = listing(None)
    elif change == "replaced":
        cfg["systemDefault"]["providerAccountId"] = "different-user"
    elif change == "duplicate":
        cfg["systemDefault"]["providerAccountId"] = "managed-user"
    else:
        token = "system"
    assert host.handle(token)["result"] == "stale"
    assert host.commands == []


def test_timeout_only_rechecks(host, monkeypatch):
    token = host.handle("sync")["rows"]["codex:system"]["switch"]
    def fail(*args):
        if args == ("list",):
            return host.current
        host.commands.append(args[-1])
        raise subprocess.TimeoutExpired("select", 5)
    monkeypatch.setattr(orca_host, "_account", fail)
    result = host.handle(token)
    assert result["result"] == "unconfirmed"
    assert token != result["rows"]["codex:system"]["switch"]
    assert host.commands == ["system"]


def test_delayed_request_is_not_replayed(host):
    token = host.handle("sync")["rows"]["codex:system"]["switch"]
    assert host.handle(token, int(time.time()) - 60)["result"] == "stale"
    assert host.commands == []


def test_offline_expired_and_busy(monkeypatch, tmp_path, host):
    monkeypatch.setattr(orca, "_path", lambda: tmp_path/"orca.json")
    rows = host.handle("sync")["rows"]
    orca.store(rows)
    token = rows["codex:system"]["switch"]
    assert not any(c.get("host_switch") for c in orca.with_orca({"providers": []})["providers"])
    with pytest.raises(ServiceError, match="断开"):
        orca.switch_host(token)
    with orca._switch_lock, pytest.raises(ServiceError, match="已有"):
        orca.switch_host(token)
    card = orca._card("codex:system", rows["codex:system"], time.time(), True)
    assert "host_switch" not in card


def test_admin_only_and_audit(monkeypatch):
    from app.main import app
    log = []
    monkeypatch.setattr(service, "view", lambda: {"providers": []})
    monkeypatch.setattr(orca, "switch_host", lambda target: "system")
    monkeypatch.setattr(audit, "record", lambda *args, **kw: log.append((args, kw)))
    client = TestClient(app)
    path = "/api/monitor/quota/host-switch"
    body = {"target": "1"*32}
    args = {"json": body, "headers": {"Origin": next(iter(settings.allowed_origins), "http://localhost")}}
    assert client.post(path, **args).status_code == 401
    client.cookies.set(settings.session_cookie_name, "test")
    for role, status in (("user", 403), ("admin", 200)):
        user = {"role": role, "id": 7, "email": "test@example.org", "permissions": ["servmon"]}
        monkeypatch.setattr(security, "_resolve_session_principal", lambda session: user)
        assert client.post(path, **args).status_code == status
    events = [kw for (args, kw) in log if args == ("servmon", "host_codex_switch")]
    assert events == [{"target": "system", "outcome": "ok"}]
