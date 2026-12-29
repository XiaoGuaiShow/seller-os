"""Account boundaries for attachments and job recovery. No real generation."""
import asyncio
import base64
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient

from app.core import security, users
from app.core.errors import ServiceError
from app.routers import assistant
from app.services import assistant_media as media
from app.services import schedules
from app.services.capabilities import invoke as inv

PNG = b"\x89PNG\r\n\x1a\nbytes"
URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(security.settings, "data_dir", tmp_path)
    for key in ("_SHOTS_DIR", "_FILES_DIR", "_REFS_DIR", "_JOBS_DIR"):
        monkeypatch.setattr(media, key, tmp_path / getattr(media, key).name)
    monkeypatch.setattr(media, "_USER_JOBS", {})
    monkeypatch.setattr(media, "_EDIT_JOBS", {})


@contextmanager
def account(uid):
    token = security.current_user.set({"role": "admin" if uid == "admin" else "user", "id": uid})
    try:
        yield
    finally:
        security.current_user.reset(token)


@pytest.mark.parametrize("owner,other", [(101, 202), ("admin", 101), (101, "admin")])
def test_files_refs_and_tool_reads_are_private(owner, other, tmp_path):
    with account(owner):
        file = media.store_session_file(b"data", "input.txt")
        image, _ = media.store_session_image(PNG)
        ref = media.store_ref(URL)["ref"].split("://")[-1]
        name, shot = Path(file).name, Path(image).name
        assert inv._read_file(file)[1] == b"data"
        assert inv._read_file(image)[1] == PNG
        assert media.ref_image(ref)[0].read_bytes() == PNG
        assert assistant.session_file_download(name, "input.txt", "test").headers["cache-control"] == "private, no-store"
        assert media.session_image(shot)[0].read_bytes() == PNG
        expected = tmp_path if owner == "admin" else tmp_path / "users" / str(owner)
        assert media.media_dir("file").parent == expected
    with account(other):
        for read, key in [(media.session_file_download, name), (media.session_image, shot), (media.ref_image, ref)]:
            with pytest.raises(ServiceError) as raised:
                read(key)
            assert raised.value.status_code == 404
        for key in (image, file):
            with pytest.raises(inv.InvokeError):
                inv._read_file(key)


def test_unresolved_user_cannot_use_administrator_storage():
    with account(None), pytest.raises(ServiceError) as raised:
        media.store_session_file(b"x", "a.txt")
    assert raised.value.status_code == 403


@pytest.mark.parametrize("actor", [None, {"role": "user", "id": ""}, {"role": "user", "id": "001"}])
def test_no_generation_without_owner(monkeypatch, actor):
    provider = Mock()
    monkeypatch.setattr(media._im, "require", provider)
    token = security.current_user.set(actor)
    try:
        for action in [lambda: asyncio.run(media.submit_image("sample")), lambda: media.store_ref(URL),
                       lambda: asyncio.run(media.image_status("remote_foo"))]:
            with pytest.raises(ServiceError) as denied:
                action()
            assert denied.value.status_code == 403
        provider.assert_not_called()
    finally:
        security.current_user.reset(token)


def test_scheduled_user_keeps_stable_key(monkeypatch):
    row = {"id": 101, "email": "changed@example.test", "role": "user", "auth_source": "tradeos",
               "status": "active", "permissions": ["chat"]}
    monkeypatch.setattr(users, "list_users", lambda: [row])
    principal = schedules._task_principal({"principal": "tradeos:101"})
    assert principal == {"id": 101, "email": "tradeos:101", "role": "user", "permissions": ["chat"]}
    assert not schedules._task_principal({"principal": row["email"]})["id"]
    row["status"] = "suspended"
    assert not schedules._task_principal({"principal": "tradeos:101"})["id"]


def test_agent_upload_uses_invoking_account_and_restores_caller(monkeypatch, tmp_path):
    from conftest import sso_cookie
    from app.core import tradeos

    sso_cookie(monkeypatch, tmp_path, 101, host=False)
    monkeypatch.setattr(tradeos, "task_account_active", lambda subject: True)
    app = FastAPI()

    @app.post("/upload")
    async def upload(file: UploadFile):
        return {"content": (await file.read()).decode()}

    monkeypatch.setattr(inv, "get_app", lambda: app)
    capability = inv.Capability(
        name="upload", board="assistant", title="upload", description="", risk="R0",
        method="POST", path="/upload", files=("file",), parameters={"properties": {"file": {}}},
    )
    with account(101):
        own = media.store_session_file(b"owned", "data.txt")
    with account("admin"):
        legacy = media.store_session_file(b"legacy", "admin.txt")
        actor = {"id": 101, "role": "admin", "email": "tradeos:101"}
        assert asyncio.run(inv.invoke(capability, {"file": own}, actor)) == {"content": "owned"}
        assert security.current_user.get()["id"] == "admin"
        with pytest.raises(inv.InvokeError):
            asyncio.run(inv.invoke(capability, {"file": legacy}, actor))
        assert security.current_user.get()["id"] == "admin"


def test_http_cookie_selects_own_files_and_status(monkeypatch, tmp_path):
    from conftest import sso_cookie
    from app.main import app

    job = "sync_" + "a" * 16
    with account(101):
        path = media.store_session_file(b"private", "test.txt")
        image, _ = media.store_session_image(PNG)
        ref = media.store_ref(URL)["ref"].split("://")[-1]
        media._jobs()[job] = {"status": "completed", "images": ["mine"], "error": None, "ts": 1}
    client = TestClient(app, base_url="https://example.test")
    assert client.get(path).status_code == 401
    for uid in (101, 202, 101):
        client.cookies.set(security.settings.session_cookie_name, sso_cookie(monkeypatch, tmp_path, uid, host=False))
        for url in (path, image, f"/api/assistant/image/ref/{ref}"):
            response = client.get(url)
            assert response.status_code == (200 if uid == 101 else 404)
            if uid == 101:
                assert response.headers["cache-control"] == "private, no-store"
                assert response.content == (b"private" if url == path else PNG)
        status = client.get("/api/assistant/image/status", params={"task_id": job})
        assert status.headers["cache-control"] == "private, no-store"
        assert status.json()["images"] == (["mine"] if uid == 101 else [])


def test_pruning_only_applies_to_current_owner(monkeypatch):
    monkeypatch.setattr(media, "_KEEP_SESSION_FILES", 1)
    with account(101):
        mine = Path(media.store_session_file(b"first", "book.xls")).name
    with account(202):
        old = Path(media.store_session_file(b"old", "old.xls")).name
        media.store_session_file(b"new", "new.xls")
        with pytest.raises(ServiceError):
            media.session_file_download(old)
    with account(101):
        assert media.session_file_download(mine)[0].read_bytes() == b"first"


def test_job_cache_and_restart_are_scoped():
    job = "sync_" + "1" * 16
    for uid in (101, 202, "admin"):
        with account(uid):
            assert asyncio.run(media.image_status(job))["status"] == "failed"
            media._jobs()[job] = {"status": "completed", "images": [str(uid)], "error": None, "ts": 1}
            media._persist_job(job)
    for uid in (101, 202, "admin"):
        with account(uid):
            assert asyncio.run(media.image_status(job))["images"] == [str(uid)]
            media._jobs().clear()
            assert asyncio.run(media.image_status(job))["images"] == [str(uid)]
            assert asyncio.run(media.image_status("sync_invalid"))["status"] == "failed"


def test_remote_status_requires_local_owner_even_after_restart(monkeypatch):
    config = {"api_key": "test", "model": "example", "base_url": "https://example.test"}
    monkeypatch.setattr(media._im, "require", lambda: config)
    monkeypatch.setattr(media._im, "is_local", lambda _: False)
    async_client = AsyncMock()
    async_client.__aenter__.return_value = async_client
    async_client.post.return_value = httpx.Response(200, json={"data": [{"task_id": "provider-id"}]})
    async_client.get.return_value = httpx.Response(200, json={"data": {"status": "completed"}})
    monkeypatch.setattr(media.httpx, "AsyncClient", lambda **kwargs: async_client)
    with account(101):
        job = asyncio.run(media.submit_image("test"))["task_id"]
        assert job.startswith("remote_")
        media._jobs().clear()
    with account(202):
        for key in [job, "provider-id"]:
            assert asyncio.run(media.image_status(key))["status"] == "failed"
        async_client.get.assert_not_called()
    with account(101):
        assert asyncio.run(media.image_status(job))["status"] == "completed"
        assert async_client.get.call_args.args[0] == "https://example.test/tasks/provider-id"
        config["base_url"] = "https://other.test"
        with pytest.raises(ServiceError):
            asyncio.run(media.image_status(job))
        async_client.get.assert_called_once()
    with account("admin"):
        async_client.post.return_value = httpx.Response(200, json={"data": [{"task_id": "remote_legacy"}]})
        legacy = asyncio.run(media.submit_image("test"))["task_id"]
        assert legacy == "remote_legacy"
        assert asyncio.run(media.image_status(legacy))["status"] == "completed"
        assert async_client.get.call_args.args[0].endswith("/tasks/remote_legacy")


def test_task_owner_survives_switch(monkeypatch):
    monkeypatch.setattr(media._im, "require", lambda: {})
    monkeypatch.setattr(media._im, "is_local", lambda _: True)
    monkeypatch.setattr(media._im, "local_png", AsyncMock(return_value=PNG))

    async def run():
        with account(101):
            job = (await media.submit_image("test"))["task_id"]
        with account(202):
            await asyncio.sleep(0)
            assert (await media.image_status(job))["status"] == "failed"
        with account(101):
            result = await media.image_status(job)
            assert result["status"] == "completed"
            assert media.session_image(Path(result["images"][0]).name)[0].read_bytes() == PNG
    asyncio.run(run())
