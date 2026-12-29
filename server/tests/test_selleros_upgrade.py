"""Compatibility tests use only disposable credentials, cookies and paths."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from itsdangerous import URLSafeTimedSerializer

from app.core import brand, security
from app.routers import auth


@pytest.mark.parametrize("prefix", ["IVYEA_OPS_", "SELLER_OS_"])
def test_env_bootstrap_and_child_isolation(tmp_path, prefix):
    (tmp_path / "server").mkdir()
    (tmp_path / "server/.env").write_text(
        f"{prefix}SECRET=fixture-only\n{prefix}PASSWORD_HASH=fixture-hash\n"
        f"{prefix}DATA_DIR={tmp_path}/existing\n{prefix}PORT=8137\n",
        encoding="utf8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SELLER_OS_", "IVYEA_OPS_"))}
    env[prefix + "ROOT"] = str(tmp_path)
    code = """
import os
from app.core.config import settings
assert settings.secret_key == 'fixture-only'
assert not hasattr(settings, 'admin_password_hash')
assert settings.port == 8137
assert settings.data_dir == settings.root_dir / 'existing'
assert not any(p+k in os.environ for p in ('IVYEA_OPS_', 'SELLER_OS_') for k in ('SECRET', 'PASSWORD_HASH'))
"""
    subprocess.run([sys.executable, "-c", code], env=env, check=True, timeout=15)


def test_conflict_fails_without_exposing_values():
    env = {"IVYEA_OPS_SECRET": "legacy-value", "SELLER_OS_SECRET": "new-value"}
    with pytest.raises(RuntimeError, match="SELLER_OS_SECRET") as exc:
        brand.import_legacy_env(env)
    assert "value" not in str(exc.value)
    env = {"IVYEA_OPS_PORT": "9000", "SELLER_OS_PORT": "8100"}
    brand.import_legacy_env(env)
    assert env["SELLER_OS_PORT"] == "8100"


def test_old_sessions_rejected_by_http_and_socket_and_cleared_on_logout(monkeypatch, tmp_path):
    from conftest import sso_cookie

    valid = sso_cookie(monkeypatch, tmp_path, uid=1, host=True)
    app = FastAPI()
    app.include_router(auth.router)
    settings = security.settings

    @app.get("/protected")
    def protected(user: str = Depends(security.require_admin)):
        return user

    token = URLSafeTimedSerializer(settings.secret_key, salt="ivyea-ops.session").dumps(
        {"id": "admin", "r": "admin"}
    )
    old = {brand.LEGACY_COOKIE: token}
    assert security.verify_session(brand.session_token(old, settings.session_cookie_name)) is None
    with TestClient(app) as client:
        client.cookies.update(old)
        assert client.get("/protected").status_code == 401
        for claim in ({"id": "admin", "r": "admin"}, {"id": 1, "r": "user"}):
            legacy = URLSafeTimedSerializer(settings.secret_key, salt="seller-os.session").dumps(claim)
            client.cookies.set(settings.session_cookie_name, legacy)
            assert client.get("/protected").status_code == 401
            assert security.verify_session(legacy, module="agents") is None
        client.cookies.set(settings.session_cookie_name, valid)
        assert client.get("/protected").status_code == 200
        assert security.verify_session(valid, module="agents") == settings.admin_user
        removed = client.post("/logout").headers.get_list("set-cookie")
        for key in (settings.session_cookie_name, brand.LEGACY_COOKIE):
            assert any(h.startswith(key + "=") and "Max-Age=0" in h for h in removed)


def test_existing_shared_registration_is_not_duplicated(monkeypatch):
    from types import SimpleNamespace
    from app.services.shared_layer import connect, endpoint

    class PreviouslyConnected:
        def capabilities(self):
            return SimpleNamespace(builtin_shared=False)

        def shared_status(self, server):
            return {"connected": server.name == endpoint.LEGACY_SERVER_NAME}

        def shared_status_quick(self, server):
            return self.shared_status(server)["connected"]

        def shared_connect(self, server, skills):
            raise AssertionError("must not write a second registration")

        def shared_disconnect(self, name):
            raise AssertionError("read-only check")

    monkeypatch.setattr(connect, "_backend", lambda name: PreviouslyConnected())
    assert connect.status("existing").get("legacy")
    assert connect.is_connected_quick("existing")
