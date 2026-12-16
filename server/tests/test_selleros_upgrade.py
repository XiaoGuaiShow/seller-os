"""Compatibility tests use only disposable credentials, cookies and paths."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from itsdangerous import URLSafeTimedSerializer

from app.core import brand, security
from app.core.errors import ServiceError
from app.routers import auth
from app.services import setup_service as setup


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
assert settings.admin_password_hash == 'fixture-hash'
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


def test_old_session_http_and_socket_and_logout():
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
    assert security.verify_session(brand.session_token(old, settings.session_cookie_name))
    with TestClient(app) as client:
        client.cookies.update(old)
        assert client.get("/protected").status_code == 200
        client.cookies.set(settings.session_cookie_name, "bad")
        assert client.get("/protected").status_code == 401
        client.cookies.set(settings.session_cookie_name, security.issue_session("admin", "admin"))
        assert client.get("/protected").status_code == 200
        removed = client.post("/logout").headers.get_list("set-cookie")
        for key in (settings.session_cookie_name, brand.LEGACY_COOKIE):
            assert any(h.startswith(key + "=") and "Max-Age=0" in h for h in removed)


def test_updates_only_from_own_release(monkeypatch):
    monkeypatch.setattr(setup, "_windows_update_supported", lambda root: True)
    monkeypatch.setattr(setup, "app_version", lambda: "v1.0.0")
    entry = {"tag_name": "v2.0.0", "html_url": brand.RELEASES + "/tag/v2.0.0",
             "assets": [{"name": brand.WINDOWS_ASSET}]}

    def fake(req, **kw):
        assert req.full_url == "https://api.github.com/repos/XiaoGuaiShow/seller-os/releases/latest"
        return io.BytesIO(json.dumps(entry).encode())

    monkeypatch.setattr(setup.urllib.request, "urlopen", fake)
    assert setup.update_info()["update_available"]
    assert setup._UPDATE_ZIP_URL == brand.RELEASES + "/latest/download/SellerOS-Windows-x64.zip"
    entry["html_url"] = "https://github.com/other/project/releases/latest"
    assert not setup.update_info()["update_available"]
    entry.pop("html_url")
    entry["assets"] = []
    with pytest.raises(ServiceError, match="发布包"):
        setup.update_download()


def test_unpublished_channel_has_no_fallback(monkeypatch):
    def no_release(req, **kw):
        raise setup.urllib.error.HTTPError(req.full_url, 404, "missing", {}, None)

    monkeypatch.setattr(setup.urllib.request, "urlopen", no_release)
    data = setup.update_info()
    assert not data["update_available"]
    assert data["release_url"] == brand.RELEASES + "/latest"
    assert "暂无" in data["detail"]


def test_release_artifacts_and_installer_paths():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    workflow = root / ".github/workflows/release.yml"
    if not workflow.exists():
        pytest.skip("standalone backend checkout")
    workflow_text = workflow.read_text(encoding="utf-8")
    for path in ("server/selleros_server.py", "client/public/selleros.icns",
                 "client/public/favicon.ico", "停止 SellerOS.bat", "更新 SellerOS Windows x64.bat"):
        assert path in workflow_text
        assert (root / path).is_file()
    for artifact in ("SellerOS.exe", "SellerOS.app", "SellerOS.zip",
                     brand.WINDOWS_ASSET, "SellerOS-macOS.zip"):
        assert artifact in workflow_text
    ps = (root / "scripts/update-exe.ps1").read_text(encoding="utf-8")
    assert setup._UPDATE_ZIP_URL in ps
    assert ps.index("$PackageRoot = Find-PackageRoot") < ps.index("\n    Stop-SellerOS")
    for installer in ("setup.ps1", "setup.sh"):
        assert f"github.com/{brand.REPOSITORY}.git" in (root / installer).read_text(encoding="utf-8")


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
