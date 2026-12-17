"""仅使用虚构账号，不启动任何宿主机程序。"""
import copy
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.core import security
from app.core.config import settings
from app.services.quota import orca, service

NOW = 1_800_000_000
RESET = (NOW + 3000) * 1000


@pytest.fixture
def source(monkeypatch, tmp_path):
    monkeypatch.setattr(orca, "_path", lambda: tmp_path / "orca.json")
    monkeypatch.setattr(orca.time, "time", lambda: NOW)
    current = {"accountId": "secret-id"}
    weekly = {"usedPercent": 45, "resetsAt": RESET}
    quota = {"status": "ok", "planType": "pro", "updatedAt": NOW * 1000, "weekly": weekly,
             "usageMetadata": {"readingAccount": current}, "error": "private-note"}
    other = {**quota, "usageMetadata": {"readingAccount": {"accountId": None}},
             "weekly": {**weekly, "usedPercent": 73}, "planType": "promax"}
    limits = {
        "codex": quota,
        "inactiveCodexAccounts": [{"accountId": "codex-system-default", "rateLimits": other}],
        "antigravity": {**quota, "buckets": [
            {**weekly, "windowMinutes": 10080, "group": "Gemini Models", "usedPercent": 100},
            {**weekly, "windowMinutes": 10080, "group": "Claude and GPT models",
             "resetsAt": RESET + 60000, "usedPercent": 0},
        ]},
        "claude": {"status": "error", "updatedAt": NOW * 1000, "usageMetadata": {"apiKeyBilling": True}},
    }
    return {"ok": True, "result": {"rateLimits": limits, "codex": {
        "activeAccountId": current["accountId"], "accounts": [{"email": "private@example.net"}]}}}


def cards(source):
    orca.store(orca.export(source))
    return orca.with_orca({"providers": []})["providers"]


def test_two_codex_accounts_and_two_model_groups(source):
    a, b, g, c = cards(source)
    assert (a["id"], a["left_pct"], b["id"], b["left_pct"]) == ("orca:codex:current", 55, "orca:codex:system", 27)
    assert [p["label"] for p in (a, b, g, c)] == ["Codex · 当前", "Codex · 系统默认", "Antigravity", "Claude Code"]
    assert a["fetched_at"] == NOW and a["windows"][0]["resets_at"] == RESET / 1000
    assert [(w["left_pct"], w["resets_at"]) for w in g["windows"]] == [(0, RESET / 1000), (100, RESET / 1000 + 60)]
    assert c["status"] == "no_quota" and c["left_pct"] is None and not c["windows"]
    raw = orca._path().read_text()
    assert all(key not in raw for key in ("secret-id", "private", "@", "accountId", "credential"))
    assert orca._path().stat().st_mode & 0o077 == 0


def test_roles_and_separation(source, monkeypatch):
    from app.main import app
    from app.routers import monitor

    orca.store(orca.export(source))
    local = {"providers": [{"id": "codex", "status": "error", "error_kind": "not_logged_in"},
                           {"id": "antigravity", "status": "ok"}, {"id": "grok", "status": "pending"}]}
    before = copy.deepcopy(local)
    monkeypatch.setattr(service, "view", lambda: local)

    async def refresh(**kwargs):
        return local

    monkeypatch.setattr(service, "refresh", refresh)
    monkeypatch.setattr(monitor.quota, "save_settings", lambda **kwargs: local)
    client = TestClient(app)
    client.cookies.set(settings.session_cookie_name, "test")
    for role in ("admin", "user"):
        user = {"role": role, "id": 7, "email": "test@example.org", "permissions": ["servmon"]}
        monkeypatch.setattr(security, "_resolve_session_principal", lambda session: user)
        for res in (client.get("/api/monitor/quota"), client.post("/api/monitor/quota/refresh")):
            assert res.status_code == 200
            ids = [p["id"] for p in res.json()["providers"]]
            if role == "admin":
                assert len(ids) == 6 and "codex" not in ids and "antigravity" in ids and "orca:codex:current" in ids
                assert res.json()["providers"][ids.index("antigravity")]["label"] == "Antigravity · 服务端"
            else:
                assert res.json() == before
        res = client.post("/api/monitor/quota/settings", json={"auto": True})
        if role == "admin":
            assert res.json()["providers"][0]["id"] == "orca:codex:current"
        else:
            assert res.status_code == 403
    assert local == before


def test_unavailable_or_changed_account_never_borrows_quota(source):
    limits = source["result"]["rateLimits"]
    limits["codex"]["usageMetadata"]["readingAccount"]["accountId"] = "wrong"
    limits["inactiveCodexAccounts"].append({"accountId": "secret-id", "rateLimits": limits["codex"]})
    a, b, g, c = cards(source)
    assert a["status"] == "error" and a["left_pct"] is None and b["left_pct"] == 27
    limits["codex"]["usageMetadata"]["readingAccount"]["accountId"] = "secret-id"
    limits["codex"]["weekly"]["resetsAt"] = NOW * 1000
    assert cards(source)[0]["left_pct"] is None


@pytest.mark.parametrize("invalid", [-1, 101, True, None, "90", float("nan")])
def test_bad_numbers_never_turn_into_available_quota(source, invalid):
    source["result"]["rateLimits"]["codex"]["weekly"]["usedPercent"] = invalid
    assert cards(source)[0]["left_pct"] is None


def test_expiry_missing_and_bad_file(source, monkeypatch):
    local = {"providers": [{"id": "codex", "status": "ok"}]}
    assert orca.with_orca(local) is local
    source["result"]["rateLimits"]["codex"]["updatedAt"] = (NOW - orca.READ_TTL - 1) * 1000
    assert cards(source)[0]["error_kind"] == "stale"
    monkeypatch.setattr(time, "time", lambda: NOW + orca.SYNC_TTL + 1)
    stale = orca.with_orca({"providers": []})["providers"]
    assert all(c["left_pct"] is None and "Orca" not in str(c) for c in stale)
    orca._path().write_text("private error")
    view = orca.with_orca(local)
    assert "Orca" not in str(view)
    assert view["providers"][-1] == local["providers"][0] and "private" not in str(view)
    with pytest.raises(ValueError):
        orca.export({"ok": False, "result": {}})
