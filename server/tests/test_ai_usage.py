"""网页运维下线后，AI 用量、账号权限与智能体终端应独立工作。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core import permissions, security
from app.core.config import settings


def test_only_ai_management_remains():
    from app.main import app
    from app.services import seller_os_tools

    paths = {route.path for route in app.routes}
    assert not any(path.startswith("/api/terminal") for path in paths)
    assert "/api/agents/shell" in paths
    assert not any(path.startswith(("/api/monitor/snapshot", "/api/monitor/logs",
                                    "/api/monitor/processes", "/api/monitor/services")) for path in paths)
    assert {
        "/api/monitor/token-usage", "/api/monitor/quota/settings",
        "/api/monitor/accounts/{provider}/{account_id}/switch",
        "/api/monitor/accounts/{provider}/terminal-hook", "/api/settings/ai-log",
    } <= paths
    tools = {tool.name for tool in seller_os_tools.TOOLS}
    assert "monitor_token_usage" in tools
    assert not tools.intersection({"monitor_services", "monitor_snapshot"})
    assert "terminal" not in permissions.GRANTABLE_KEYS
    assert permissions.sanitize_permissions(["terminal", "servmon"]) == ["servmon"]
    tech = permissions.POSITION_PRESETS["技术助理"]
    assert "servmon" in tech and "terminal" not in tech


@pytest.mark.parametrize(("role", "grants", "expected"), [
    ("admin", [], [200, 200, 200, 200]),
    ("user", ["servmon"], [200, 200, 403, 403]),
    ("user", ["terminal"], [403, 403, 403, 403]),
])
def test_ai_usage_access(monkeypatch, role, grants, expected):
    from app.main import app
    from app.routers import hub_settings, monitor

    principal = {"role": role, "id": 7, "email": "test@example.org", "permissions": grants}
    monkeypatch.setattr(security, "_resolve_session_principal", lambda session: principal)
    monkeypatch.setattr(monitor.quota, "view", lambda: {"providers": []})
    monkeypatch.setattr(monitor.token_report, "summary", lambda: {})
    monkeypatch.setattr(monitor.accounts, "view", lambda: {"providers": []})
    monkeypatch.setattr(hub_settings._svc, "ai_call_log", lambda: {"calls": []})
    client = TestClient(app)
    client.cookies.set(settings.session_cookie_name, "test")
    paths = ["monitor/quota", "monitor/token-usage", "monitor/accounts", "settings/ai-log"]
    assert [client.get("/api/" + path).status_code for path in paths] == expected
