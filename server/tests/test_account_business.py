"""两个统一账号共用一个服务。只操作临时目录，不连接智能体、邮箱或外部 API。"""
import asyncio
import secrets
import time
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core import audit, hub_settings, security, tradeos, users
from app.core.errors import ServiceError
from app.services import agent_session_service as native, brain_chat_service as chat
from app.services import brain_front, image_model, image_translate, ivyea_agent_service as agent
from app.services import mail_service as mail, sorftime_service
from app.services.agent_backends import ivyea, registry
from app.services.listing import common, copywriting, jobs

BASE = "https://seller.test"


@contextmanager
def owner(uid):
    ctx = security.current_user.set({"role": "user", "id": uid, "email": f"tradeos:{uid}"})
    try:
        yield
    finally:
        security.current_user.reset(ctx)


@pytest.fixture
def clients(tmp_path, monkeypatch):
    from app import main
    from app.core.config import settings

    monkeypatch.setattr(security, "settings", settings)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "tradeos_enabled", True)
    monkeypatch.setattr(main, "_ALLOWED", {BASE})
    monkeypatch.setattr(tradeos, "check_session", lambda identity: None)
    monkeypatch.setattr(users, "get_by_id", lambda uid: {
        "id": uid, "role": "user", "status": "active", "email": f"account{uid}@example.test",
        "permissions": ["servmon", "agents", "skill-hub", "tools"], "auth_source": "tradeos",
    })
    for module, name in [(native, "DB_PATH"), (common, "DB_PATH"), (common, "IMAGES_DIR"),
                         (image_translate, "WORKSPACE_DIR"), (image_translate, "DB_PATH"),
                         (copywriting, "COPY_JOB_DB"), (copywriting, "COPY_IMAGES_DIR")]:
        monkeypatch.setattr(module, name, tmp_path / getattr(module, name).name)
    audit.init_db()
    monkeypatch.setattr(mail, "_last_error", {"text": "deployment-private", "at": 1.0})
    hub_settings.save({"mail_address": "old@example.test", "mail_password": "private-old",
                       "image_api_key": "private-old", "image_base_url": BASE, "brain_root": str(tmp_path / "old")})

    def client(uid):
        who = {"iss": "https://trade.test", "sub": secrets.token_urlsafe(32), "sid": secrets.token_urlsafe(32)}
        cookie = security.issue_session(uid, "user", tradeos=who) if uid != "admin" else security.issue_session(uid, "admin")
        c = TestClient(main.app, base_url=BASE, headers={"origin": BASE})
        c.cookies.set(settings.session_cookie_name, cookie)
        return c

    return client(1), client(2), client("admin")


def test_grants_and_platform_separation(clients, monkeypatch):
    a, _, admin = clients
    profile = a.get("/api/auth/me").json()
    assert profile["personal_workspace"] and profile["role"] == "user"
    assert set(profile["permissions"]) == {"bi", "brain", "listing", "image-translate", "mail"}
    assert not admin.get("/api/auth/me").json()["personal_workspace"]
    for url in ("/api/auth/admin/users", "/api/ivyea-agent/chat/sessions", "/api/settings",
                "/api/brain/company", "/api/brain/git/status"):
        assert a.get(url).status_code == 403, url
    for url in ("import", "company/preview", "chat/migrate-to-agent", "ingest/url"):
        assert a.post("/api/brain/" + url, json={"url": "https://example.test"}).status_code == 403
    monkeypatch.setattr(sorftime_service._secret_env, "get", lambda *_: "platform")
    with owner(1):
        assert not sorftime_service.api_key() and not image_model.cfg().get("api_key")
        assert registry.knowledge_home() is None
        with pytest.raises(agent.IvyeaAgentError):
            agent.knowledge_search("x")
    assert image_model.cfg()["api_key"] == "private-old"


def test_listing_images_jobs_and_traversal(clients, tmp_path):
    a, b, admin = clients
    base = "/api/listing/projects"
    pid = a.post(base, json={"asin": "B001TEST01"}).json()["id"]
    item = base + "/" + pid
    assert a.get(item).json()["creative_sets"] is None
    assert a.post(item + "/product-info", json={"description": "only-first"}).status_code == 200
    assert "only-first" in a.get(item).text
    assert b.get(item).status_code == 404 and admin.get(base).json() == []
    img = a.post(item + "/upload-image", files={"file": ("one.png", b"first")}).json()
    assert b.get(img["url"]).status_code == 404
    delete_image = item + "/uploaded-image/" + img["filename"]
    for other in (b, admin):
        assert other.delete(delete_image).status_code == 404
        assert a.get(img["url"]).content == b"first"
    assert b.get(base).json() == []
    url = "/api/listing/copy-jobs"
    jid = a.post(url, json={"product_type": "one"}).json()["job_id"]
    assert a.post(f"{url}/{jid}/images", files={"files": ("one.png", b"first")}).status_code == 200
    assert b.get(f"{url}/{jid}").status_code == 404
    b.delete(f"{url}/{jid}")
    assert a.get(f"{url}/{jid}").json()["product_type"] == "one"
    assert len(list((tmp_path / "users/1/listing_copy_images" / jid).glob("*.png"))) == 1
    with owner(2):
        assert common._img_datauri_from_path(img["path"]) is None
        with pytest.raises(ServiceError):
            asyncio.run(common._fetch_image_bytes(None, img["url"]))
        with pytest.raises(ServiceError):
            asyncio.run(common._fetch_image_bytes(None, "/api/image-translate/images/../../1/listing.sqlite3"))
        with pytest.raises(ServiceError):
            copywriting.delete_copy_job("..")
    # 正向用例确保命中了真实删除路由，避免把路径拼错时的 404 误当作隔离成功。
    assert a.delete(delete_image).json() == {"ok": True}
    assert a.get(img["url"]).status_code == 404


def test_workspace_folders_and_cached_images(clients):
    a, b, admin = clients
    api = "/api/image-translate"
    f = a.post(api + "/folders", json={"name": "only-a"}).json()
    assert "only-a" in a.get(api + "/folders").text
    assert "only-a" not in b.get(api + "/folders").text and f
    assert a.get(api + "/langs").json()["image_ready"] is False
    img = a.post(api + "/workspace/upload", files={"file": ("a.png", b"pixels")}).json()
    assert b.get(api + "/workspace").json()["images"] == []
    assert b.delete(api + "/workspace/" + img["id"]).status_code == 404
    for other in (b, admin):
        assert other.get(img["url"]).status_code == 404
    result = a.get(img["url"])
    assert result.content == b"pixels" and "no-store" in result.headers["cache-control"]
    task_id = "sync-" + "e" * 24
    with owner(1):
        (image_model._dir() / (task_id + ".bin")).write_bytes(b"only-a")
        assert image_model.sync_result(task_id)[0] == b"only-a"
    with owner(2), pytest.raises(ServiceError):
        image_model.sync_result(task_id)


def test_concurrent_same_job_different_accounts(clients, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(jobs, "uuid", SimpleNamespace(uuid4=lambda: SimpleNamespace(hex="same-job")))
    monkeypatch.setattr(jobs, "_SUBSCRIBERS", {})
    monkeypatch.setattr(jobs, "_TASKS", {})

    async def run(uid):
        with owner(uid):
            async def work(handle):
                await asyncio.sleep(0.02)
                handle.update(stage=f"stage-{uid}")
                return {"owner": security.workspace_id()}

            job = jobs.start_job("sample", "same", {}, work)
            key = security.business_job_key(job["id"])
            q = asyncio.Queue()
            jobs._SUBSCRIBERS[key] = {q}
            await jobs._TASKS[key]
            assert jobs.get_job(job["id"])["result"] == {"owner": uid}
            assert (await q.get())["stage"] == f"stage-{uid}"
            assert (await q.get())["result"]["owner"] == uid
            assert q.empty()

    async def both():
        await asyncio.wait_for(asyncio.gather(run(1), run(2)), timeout=4)

    asyncio.run(both())
    assert not jobs._TASKS


def test_private_knowledge_no_agent_fallback(clients, monkeypatch, tmp_path):
    a, b, _ = clients

    def forbidden(*args, **kwargs):
        pytest.fail("private document reached shared service")

    monkeypatch.setattr(brain_front, "_mirror_to_agent", forbidden)
    monkeypatch.setattr(chat, "ivyea_chat_available", forbidden)
    monkeypatch.setattr(chat, "analyze_pasted_text", forbidden)
    monkeypatch.setattr(chat, "reindex_after_save", forbidden)
    monkeypatch.setattr(agent, "request_json", forbidden)
    monkeypatch.setattr(chat, "_global_answer_sync", lambda prompt: "only text")
    url = "/api/brain"
    path = "shared/item.md"
    for client, text in [(a, "一号资料"), (b, "二号资料")]:
        assert client.put(url + "/file", json={"path": path, "content": text}).status_code == 200
    assert a.get(url + "/file", params={"path": path}).json()["content"] == "一号资料"
    assert b.post(url + "/search", json={"query": "一号资料"}).json()["items"] == []
    assert a.post(url + "/search", json={"query": "一号资料"}).json()["items"][0]["slug"] == path
    assert a.post(url + "/ingest/text", json={"text": "一号运营手册"}).json()["import_status"] == "local"
    assert a.post(url + "/upload", files={"file": ("one.md", b"first")}).json()["import_status"] == "local"
    assert a.post(url + "/upload", files={"file": ("one.md", b"second")}).json()["import_status"] == "local"
    assert len({row["saved_path"] for row in a.get(url + "/uploads").json()["uploads"]}) == 3
    assert b.get(url + "/uploads").json()["uploads"] == []
    assert b.get(url + "/files").json()["total"] == 1
    assert b.get(url + "/file", params={"path": "../../1/brain/" + path}).status_code == 400
    root = tmp_path / "users/2/brain"
    (root / "alias.md").symlink_to(tmp_path / "users/1/brain" / path)
    assert b.get(url + "/files").json()["total"] == 1
    assert b.get(url + "/file", params={"path": "alias.md"}).status_code == 400
    sid = a.post(url + "/chat/sessions", json={}).json()["session"]["id"]
    resp = a.post(f"{url}/chat/sessions/{sid}/messages", json={"content": "一号资料"})
    assert resp.json()["citations"][0]["path"] == path
    assert b.get(f"{url}/chat/sessions/{sid}").status_code == 400
    assert b.delete(url + "/file", params={"path": path}).status_code == 200
    assert a.get(url + "/file", params={"path": path}).status_code == 200


def test_personal_image_connection(clients):
    a, b, admin = clients
    url = "/api/image-translate/connection"
    cfg = {"api_key": "private-first-key", "model": "image-test"}
    assert admin.put(url, json=cfg).status_code == 403
    assert a.put(url, json={**cfg, "base_url": BASE}).status_code == 422
    assert a.put(url, json={**cfg, "model": ""}).status_code == 400
    assert a.put(url, json={**cfg, "api_key": "x\ny"}).status_code == 400
    result = a.put(url, json=cfg)
    assert result.status_code == 200
    assert result.json() == {"image_ready": True, "image_model": "image-test",
                             "image_endpoint": "https://api.apimart.ai/v1"}
    assert cfg["api_key"] not in a.get("/api/image-translate/langs").text
    assert not b.get("/api/image-translate/langs").json()["image_ready"]
    with owner(1):
        assert cfg["api_key"] not in hub_settings._path().read_text()
        assert image_model.require()["api_key"] == cfg["api_key"]
    assert b.put(url, json={**cfg, "api_key": "second-key"}).status_code == 200
    assert admin.delete(url).status_code == 403
    assert not a.delete(url).json()["image_ready"]
    with owner(1), pytest.raises(ServiceError):
        image_model.require()
    with owner(2):
        assert image_model.require()["api_key"] == "second-key"
    assert image_model.require()["api_key"] == "private-old"


def test_personal_file_review(clients):
    a, b, admin = clients
    url = "/api/brain/file-checks"
    for c, name, text in [(a, "a", "demo"), (a, "b", "demo"), (a, "c", " "), (b, "c", "demo")]:
        assert c.put("/api/brain/file", json={"path": f"notes/{name}.md", "content": text}).status_code == 200
    assert a.get(url).json() == {"total": 3, "issues": [
        {"path": "notes/b.md", "reason": "内容重复", "other": "notes/a.md"},
        {"path": "notes/c.md", "reason": "空白文件"}]}
    assert b.get(url).json() == {"total": 1, "issues": []}
    assert admin.get(url).status_code == 403
    assert a.get("/api/brain/files").json()["total"] == 3


def test_personal_console_context(clients, monkeypatch):
    from app.services import ai_synthesis_service as synth
    a, b, admin = clients
    prompts = []

    def answer(prompt, *, inject_retrieval):
        assert not inject_retrieval
        assert security.workspace_id() == 1
        prompts.append(prompt)
        return "第一版草稿"

    monkeypatch.setattr(synth, "generate_text_sync", answer)
    monkeypatch.setattr(chat, "_search_citations", lambda *args: pytest.fail("general used knowledge"))
    monkeypatch.setattr(brain_front, "_mirror_to_agent", lambda *args: pytest.fail("shared session"))
    url = "/api/brain/chat/sessions"
    one, two = [a.post(url, json={"mode": "general"}).json()["session"]["id"] for _ in range(2)]
    for sid, question in [(one, "首轮私有草案"), (two, "另一会话"), (one, "继续完善")]:
        assert a.post(f"{url}/{sid}/messages", json={"content": question}).status_code == 200
    assert "首轮私有草案" not in prompts[1] and "另一会话" not in prompts[2]
    assert all(x in prompts[2] for x in ("首轮私有草案", "第一版草稿", "继续完善"))
    for c in (b, admin):
        assert c.get(url).json()["sessions"] == []
        assert c.post(f"{url}/{one}/messages", json={"content": "other"}).status_code == 400
        assert c.patch(f"{url}/{one}", json={"archived": True}).status_code == 400
    with owner(1):
        turn = chat.begin_chat_turn(one, "再来一次")
        assert "首轮私有草案" in turn["prompt"] and turn["prompt"].count("再来一次") == 1
        assert "另一会话" not in turn["prompt"]
    assert a.patch(f"{url}/{one}", json={"archived": True}).status_code == 200
    assert [s["id"] for s in a.get(url).json()["sessions"]] == [two]


def test_mail_config_storage_sync_and_inbox(clients, monkeypatch):
    a, b, admin = clients
    url = "/api/mail"
    cfg = {"address": "example@163.com", "password": "synthetic-credential"}
    assert a.put(url + "/connection", json={**cfg, "imap_host": "localhost"}).status_code == 422
    assert a.put(url + "/connection", json={**cfg, "address": "u@invalid.test"}).status_code == 400
    assert a.put(url + "/connection", json={**cfg, "address": "typo@163.com"}).status_code == 200
    result = a.put(url + "/connection", json=cfg)
    assert result.json() == {"address": cfg["address"], "configured": True, "address_locked": False}
    assert admin.get(url + "/connection").status_code == 403
    assert b.get(url + "/connection").json() == {"address": "", "configured": False, "address_locked": False}
    assert b.post(url + "/sync").status_code == 400
    assert "deployment-private" not in a.get(url + "/stats").text
    with owner(1):
        assert cfg["password"] not in hub_settings._path().read_text()
    assert mail._cfg()["mail_password"] == "private-old"

    def fake_sync():
        assert security.workspace_id() == 1
        assert mail._cfg()["mail_password"] == cfg["password"]
        with mail._conn() as conn:
            conn.execute("INSERT INTO mail_messages(id, subject, category, received_at) VALUES (?,?,?,?)",
                         ("same", "only-first", "support", time.time()))
        return {"ok": True, "added": 1}

    monkeypatch.setattr(mail, "sync_once", fake_sync)
    assert a.post(url + "/sync").json()["added"] == 1
    assert a.get(url + "/connection").json()["address_locked"]
    path = url + "/messages/same"
    assert b.get(path).status_code == 404
    assert b.patch(path, json={"draft": "change"}).status_code == 404
    assert b.post(path + "/send", json={"text": "not sent"}).status_code == 404
    assert a.patch(path, json={"draft": "private draft"}).json()["draft"] == "private draft"
    assert a.put(url + "/connection", json={**cfg, "address": "other@163.com"}).status_code == 400
    assert admin.get(path).status_code == 404
    assert "only-first" in a.get("/api/inbox").text
    assert "only-first" not in b.get("/api/inbox").text


def test_agent_history_and_stateless_payload(clients):
    with owner(1):
        row = native.create_session(user_id="root", agent_id="a", model=None, title="private", workdir=None)
        assert native.get_session(row["id"])["title"] == "private"
    with owner(2):
        assert native.list_sessions() == []
        with pytest.raises(native.AgentSessionError):
            native.get_session(row["id"])

    async def stream():
        import json

        def check(request):
            data = json.loads(request.content)
            assert data["no_memory"] and not data["persist"] and not data["inject_retrieval"]
            assert data["plan_mode"] and not data["use_tools"]
            return httpx.Response(200, text="event: token\ndata: {}\n\n")

        with owner(1):
            async with httpx.AsyncClient(transport=httpx.MockTransport(check)) as client:
                original = {"message": "private", "inject_retrieval": True}
                async for _ in ivyea._sse(client, BASE, original, {}):
                    pass
                assert original["inject_retrieval"]
                with pytest.raises(ivyea.AgentError):
                    async for _ in ivyea._sse(client, BASE, {"use_tools": True}, {}):
                        pass

    asyncio.run(stream())

def test_aggregate_asin_and_audit_history(clients, monkeypatch, tmp_path):
    import json
    from app.services import ad_audit, asin_audit

    a, b, _ = clients
    asin = "B001TEST01"
    monkeypatch.setattr(asin_audit, "AUDIT_ROOT", tmp_path / "amazon-audits")
    monkeypatch.setattr(ad_audit, "AD_AUDIT_ROOT", tmp_path / "ad-audits")
    for module in (asin_audit, ad_audit):
        for uid in (1, 2):
            with owner(uid):
                folder = module._job_dir("same")
                folder.mkdir(parents=True)
                (folder / "meta.json").write_text(json.dumps({"job_id": "same", "asin": asin, "mode": f"mine-{uid}"}))
                assert module.list_jobs()[0]["mode"] == f"mine-{uid}"
        assert module.list_jobs() == []
        with owner(2):
            with pytest.raises(ValueError):
                module._job_dir("..")
            monkeypatch.setattr(module, "_live_jobs", {"same": object()})
            assert module.cancel_job("same") is False
    pid = a.post("/api/listing/projects", json={"asin": asin}).json()["id"]
    mine = a.get("/api/asin/" + asin).json()
    other = b.get("/api/asin/" + asin).json()
    assert mine["listing"][0]["id"] == pid and other["listing"] == []
    assert mine["audits"][0]["mode"] == "mine-1"
    assert other["audits"][0]["mode"] == "mine-2"


def test_threaded_generation_keeps_owner_and_avoids_host_detection(clients, monkeypatch):
    from app.services import ai_synthesis_service as ai

    async def generate(prompt, **kw):
        return str(security.workspace_id())

    async def nested():
        with owner(1):
            assert ai.generate_text_sync("check") == "1"
            assert len(registry.ids()) == 1
            assert [d.id for d in registry.detect_all()] == [registry.builtin().id]

    monkeypatch.setattr(agent, "chat_available", lambda: True)
    monkeypatch.setattr(ai, "generate_text", generate)
    monkeypatch.setattr(registry, "_service_detections", lambda **kw: pytest.fail("host probe"))
    asyncio.run(nested())
