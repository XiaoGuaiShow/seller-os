"""Host actor only exists inside privileged endpoints, even across thread hops."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    from app import main
    from app.core import security
    from app.routers import auth
    from conftest import sso_cookie

    monkeypatch.setattr(security.settings, "data_dir", tmp_path)
    monkeypatch.setattr(auth, "settings", security.settings)
    token = sso_cookie(monkeypatch, tmp_path)
    c = TestClient(main.app)
    c.cookies.set(security.settings.session_cookie_name, token)
    return c


def test_admin_is_a_personal_user_on_regular_routes(client):
    body = client.get("/api/auth/me").json()
    assert body["host_admin"] is True and body["personal_workspace"] is True
    assert body["role"] == "user" and body["account_id"] == "1"


def test_admin_can_access_host_routes_only_with_tradeos(client):
    assert client.get("/api/agents/health").status_code == 200
    assert client.get("/api/auth/permissions").json()["accounts"][0]["host_admin"]
    client.cookies.clear()
    assert client.get("/api/agents/health").status_code == 401
