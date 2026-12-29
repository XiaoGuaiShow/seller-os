"""只用隔离 HOME、模拟 CLI 和临时工作区，不连真实账号或生图服务。"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app.core import hub_settings, security
from app.core.errors import ServiceError
from app.services import assistant_media as media
from app.services import image_model as im
from app.services import image_translate as tr
from app.services import settings_center, settings_test
from app.services.agent_backends import host, host_link
from app.services.agent_backends.protocol import AgentError
from app.services.listing import images
from app.services.quota import local_worker as worker


def png(color="red"):
    out = BytesIO()
    Image.new("RGB", (32, 32), color).save(out, "PNG")
    return out.getvalue()


def encoded(raw):
    return base64.b64encode(raw).decode("ascii")


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USER", "tester")
    monkeypatch.setattr(worker, "HOME", tmp_path)
    monkeypatch.setattr(worker, "BIN", tmp_path / "bin")
    monkeypatch.setattr(im.settings, "data_dir", tmp_path)
    monkeypatch.setattr(tr, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(tr, "DB_PATH", tmp_path / "workspace.db")
    for name in ("_JOBS_DIR", "_SHOTS_DIR", "_REFS_DIR"):
        monkeypatch.setattr(media, name, tmp_path / name)
    monkeypatch.setattr(media, "_EDIT_JOBS", {})
    monkeypatch.setattr(host, "agent_model", lambda _: "test")
    monkeypatch.setattr(host.audit, "record", lambda *a, **kw: None)
    monkeypatch.setitem(worker.BASE, "_account", lambda *args, **kw: {})
    monkeypatch.setattr(worker, "discover", lambda name, _, **kw: (
        {"installed": True, "login": True, "models": ["test"], "image": name in ("codex", "antigravity")}, (worker.BASE["SYSTEM"],)))
    w = worker.Worker()
    catalog = w.handle({"action": "sync"}, None)["items"]
    monkeypatch.setattr(host_link, "read", lambda: catalog)
    cfg = {"image_source": "local", "image_base_url": "https://unused.invalid/v1", "image_api_key": "unused"}
    monkeypatch.setattr(hub_settings, "load", lambda: cfg)
    calls = []

    async def submit(body):
        calls.append(body)
        return {"png": encoded(png())}
    monkeypatch.setattr(host_link, "request", submit)
    token = security.current_user.set({"role": "admin"})
    yield w, calls, cfg, catalog["local-codex"]
    security.current_user.reset(token)


def test_worker_roundtrip_bound_to_thread_and_temp_refs(local, tmp_path):
    w, _, _, row = local
    worker.BIN.mkdir()
    cli = worker.BIN / "codex"
    cli.write_text(f"#!{sys.executable}\n" + """
import json, os, sys, uuid
from pathlib import Path
args = sys.argv
assert '--json' in args and '--ephemeral' in args and args[-1] == '-'
assert args[args.index('--sandbox') + 1] == 'read-only'
assert 'OPENAI_API_KEY' not in os.environ and 'user-prompt' not in args
assert 'user-prompt' in sys.stdin.read()
ref = Path(args[args.index('--image') + 1])
assert ref.parent.samefile(Path.cwd()) and ref.name == 'reference-0.png'
thread = str(uuid.uuid4())
out = Path(os.environ['CODEX_HOME']) / 'generated_images' / thread
out.mkdir(parents=True)
(out / ('exec-' + str(uuid.uuid4()) + '.png')).write_bytes(ref.read_bytes())
(out / 'input-path').write_text(str(ref))
print(json.dumps(dict(type='thread.started', thread_id=thread)))
print(json.dumps(dict(type='error', message='Reconnecting... 2/5 (request timed out)')))
print(json.dumps(dict(type='item.completed', item=dict(type='error', message='Falling back to HTTPS'))))
print(json.dumps(dict(type='item.completed', item=dict(text='use /etc/passwd'))))
print(json.dumps(dict(type='turn.completed')))
""")
    cli.chmod(0o700)
    req = {"action": "image", "agent": "local-codex", "key": row["key"], "model": "test", "refs": [encoded(png())],
               "prompt": "user-prompt", "timeout": 5}
    read, write = os.pipe()
    try:
        assert w.handle(req, read) == {"png": encoded(png())}
        assert not Path(next(tmp_path.glob(".codex/generated_images/*/input-path")).read_text()).exists()
        assert w.handle({**req, "agent": "local-claude"}, read)["error"] == "changed"
        assert w.handle({**req, "key": "previous-account"}, read)["error"] == "changed"
        assert w.handle({**req, "model": "unknown"}, read)["error"] == "changed"
    finally:
        os.close(read)
        os.close(write)


def test_ignores_missing_old_ambiguous_or_linked_output(tmp_path):
    thread = "aaaaaaaa-1111-2222-3333-444444444444"
    folder = tmp_path / "generated_images" / thread
    folder.mkdir(parents=True)
    events = "\n".join(json.dumps(e) for e in ({"type": "thread.started", "thread_id": thread},
                                                {"type": "turn.completed"})).encode()
    other = tmp_path / "other.png"
    other.write_bytes(png())
    (folder / "link.png").symlink_to(other)
    assert worker._generated_png(events, tmp_path, 0)["error"] == "missing"
    (folder / "real.png").write_bytes(png())
    assert worker._generated_png(events, tmp_path, 10**20)["error"] == "missing"
    (folder / "also.png").write_bytes(png())
    assert worker._generated_png(events, tmp_path, 0)["error"] == "missing"
    assert worker._generated_png(events.replace(thread.encode(), b"../.."), tmp_path, 0)["error"] == "failed"


def test_image_limit_does_not_expand_text():
    blob = "x" * host_link.LIMIT
    assert len(host_link.line({"action": "image", "refs": [blob]})) > host_link.LIMIT
    assert len(host_link.line({"png": blob})) > host_link.LIMIT
    with pytest.raises(ValueError):
        host_link.line({"action": "text", "prompt": blob})


def test_permission_status_and_source_guard(local):
    _, calls, cfg, row = local
    assert im.ready()
    assert asyncio.run(settings_test.test_value("image_source", "local"))["ok"]
    assert "api_key" not in im.require() and not calls
    cfg["model_access"] = {"local-codex": {"enabled": False, "disabled_models": []}}
    assert not im.ready()
    cfg.pop("model_access")
    row["image"] = False
    with pytest.raises(ServiceError, match="按量计费"):
        im.require()
    row.pop("image")
    assert not im.ready()
    with pytest.raises(ServiceError, match="生图未连接.*执行器"):
        im.require()
    with pytest.raises(ServiceError, match="无效"):
        asyncio.run(settings_center.patch_settings(settings_center.SettingsPatch(settings={"image_source": "unknown"})))
    security.current_user.set({"role": "user"})
    with pytest.raises(ServiceError, match="管理员"):
        im.require()
    with pytest.raises(ServiceError, match="管理员"):
        asyncio.run(settings_center.patch_settings(settings_center.SettingsPatch(settings={"image_source": "api"})))
    assert not calls


def test_task_status_reference_and_listing_roundtrip(local):
    _, calls, _, _ = local

    async def run():
        ref = media.store_ref("data:image/png;base64," + encoded(png("blue")))["ref"]
        task = await media.submit_image("prompt", image_urls=[ref])
        for _ in range(20):
            status = await media.image_status(task["task_id"])
            if status["status"] != "processing":
                break
            await asyncio.sleep(.01)
        assert status["status"] == "completed"
        assert calls[0]["refs"] == [encoded(png("blue"))]
        url, = status["images"]
        assert url.startswith("/api/host/assistant/session-image/")
        assert media._shot_file(url.rsplit("/", 1)[1]).read_bytes() == png()
        refs = ["data:image/png;base64," + encoded(png(color)) for color in ("blue", "red")]
        tid = await images._submit_generation("listing", "640x640", refs, "main")
        result = await images._await_generation("project", tid, "640x640")
        assert result["url"].startswith("/api/image-translate/images/")
        assert calls[1]["refs"] == [encoded(png("blue")), encoded(png())]
        assert "640x640" in calls[1]["prompt"]
        assert all("unused" not in json.dumps(c) for c in calls)
    asyncio.run(run())


def test_translation_serial_persists_language_and_parent(local):
    _, calls, _, _ = local
    src = tr.save_bytes_to_workspace(png(), source="upload", folder_id="folder")
    assert tr.list_langs()["image_source"] == "local"
    req = tr.TranslateReq(image_id=src["id"], target_langs=["DE", "FR"], image_source="api")
    with pytest.raises(ServiceError, match="已切换"):
        asyncio.run(tr.translate_image(req))
    req.image_source = "local"
    results = asyncio.run(tr.translate_image(req))["results"]
    assert [x["code"] for x in results] == ["DE", "FR"]
    assert all(x["parent_id"] == src["id"] and x["folder_id"] == "folder" for x in results)
    assert "German" in calls[0]["prompt"] and "French" in calls[1]["prompt"]
    assert all(c["refs"] == [encoded(png())] for c in calls)


@pytest.mark.parametrize("error", ["timeout", "busy", "changed", "offline", "missing", "failed"])
def test_failure_never_retries_or_falls_back(local, monkeypatch, error):
    _, calls, cfg, row = local

    async def fail(body):
        calls.append(body)
        return {"error": error}
    monkeypatch.setattr(host_link, "request", fail)
    monkeypatch.setattr(im.httpx, "AsyncClient", lambda *a, **kw: pytest.fail("unexpected API"))
    target = im.require()
    with pytest.raises(ServiceError, match="生图失败"):
        asyncio.run(images._submit_generation("test", "1024x1024", [], "hero"))
    row["key"] = "changed"
    with pytest.raises(ServiceError, match="已变化"):
        asyncio.run(im.local_png(target, "test", "1024x1024", []))
    cfg["image_source"] = "api"
    with pytest.raises(ServiceError, match="已切换"):
        asyncio.run(im.local_png(target, "test", "1024x1024", []))
    with pytest.raises(ServiceError, match="已变化"):
        asyncio.run(images._submit_generation("test", "1024x1024", [], "hero", target=target))
    assert len(calls) == 1


def test_admin_switch_keeps_api_and_declared_billing(monkeypatch, tmp_path):
    from app.core.config import settings
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(host.audit, "record", lambda *a, **kw: None)
    old = {"image_api_key": "fixture", "image_base_url": "https://unused.invalid/v1", "image_model": "kept"}
    (tmp_path / "hub_settings.json").write_text(json.dumps(old))
    token = security.current_user.set({"role": "admin"})
    try:
        assert not im.is_local(im.require())
        for source in ("local", "api"):
            asyncio.run(settings_center.patch_settings(settings_center.SettingsPatch(settings={"image_source": source})))
            saved = hub_settings.load()
            assert saved["image_source"] == source
            assert {k: saved[k] for k in old} == old
        assert im.require()["model"] == "kept"
    finally:
        security.current_user.reset(token)
    monkeypatch.setattr(worker, "BIN", tmp_path)
    monkeypatch.setattr(worker, "HOME", tmp_path)
    (tmp_path / "codex").touch(mode=0o700)
    (tmp_path / ".codex").mkdir(exist_ok=True)
    uid = worker.BASE["SYSTEM"]
    monkeypatch.setitem(worker.BASE, "_identities", lambda _: (uid, {uid: "fixture"}))
    monkeypatch.setitem(worker.BASE, "export", lambda _: {"codex:current": {"api": True}})
    row, _ = worker.discover("codex", {"result": {}})
    assert row["image"] is False


def test_bad_inputs_and_corrupt_output_do_not_create_images(local, monkeypatch):
    _, calls, _, _ = local
    target = im.require()
    for refs in ([b"invalid"], [png()] * 5, ["http://127.0.0.1/no.png"]):
        with pytest.raises(ServiceError):
            asyncio.run(im.local_png(target, "prompt", "1024x1024", refs))
    assert not calls

    async def broken(body):
        calls.append(body)
        return {"png": encoded(worker.PNG + b"bad")}

    async def run():
        task = await media.submit_image("prompt")
        for _ in range(20):
            result = await media.image_status(task["task_id"])
            if result["status"] != "processing":
                break
            await asyncio.sleep(.01)
        assert result["status"] == "failed" and result["images"] == []

    monkeypatch.setattr(host_link, "request", broken)
    asyncio.run(run())
    assert len(calls) == 1


@pytest.mark.parametrize("message,expected", [
    ("stream disconnected before completion", "network"),
    ("usage_limit_reached", "limit"),
    ("Not logged in", "login"),
    ("unknown feature image_generation", "tool"),
    ("invalid_request_error", "rejected"),
    ("model_not_found", "model"),
    ("unspecified", "cli"),
])
def test_image_cli_errors_are_classified_without_returning_raw_text(message, expected):
    events = [
        {"type": "error", "message": "Reconnecting... 2/5 (stream disconnected)"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "unauthorized"}},
        {"type": "turn.failed", "error": {"message": message + " private-details"}},
    ]
    response = b"\n".join(json.dumps(ev).encode() for ev in events)
    assert worker._image_failure(response, b"") == {"error": expected}
    assert worker._image_failure(b"", message.encode()) == {"error": expected}


def test_worker_failed_executable_returns_reason_and_never_retries(local, tmp_path):
    w, _, _, row = local
    worker.BIN.mkdir()
    cli = worker.BIN / "codex"
    cli.write_text(f"#!{sys.executable}\n" + """
import sys, os, pathlib
with (pathlib.Path(os.environ['HOME'])/'calls').open('a') as f:
    f.write('one')
assert 'num_last_images_to_include=1' in sys.stdin.read()
print('Error: not logged in, sensitive details', file=sys.stderr)
sys.exit(1)
""")
    cli.chmod(0o700)
    read, write = os.pipe()
    try:
        req = {"action": "image", "agent": "local-codex", "key": row["key"], "model": "test",
               "refs": [encoded(png())], "prompt": "private", "timeout": 5}
        assert w.handle(req, read) == {"error": "login"}
        assert (tmp_path / "calls").read_text() == "one"
    finally:
        os.close(read)
        os.close(write)


@pytest.mark.parametrize("failure,reason", [("network", "network"), ("private-cli-details", "failed"),
                                             (None, "invalid"), ("failed", "failed")])
def test_image_error_only_audits_allowed_reason(local, monkeypatch, failure, reason):
    entries = []
    monkeypatch.setattr(host.audit, "record", lambda *a, **kw: entries.append(kw))

    async def fail(body):
        return {"error": failure, "png": "broken"}

    monkeypatch.setattr(host_link, "request", fail)
    with pytest.raises(ServiceError) as exc:
        asyncio.run(im.local_png(im.require(), "private-prompt", "1024x1024", []))
    assert len(entries) == 1 and entries[0]["detail"] == {"reason": reason}
    assert "private" not in str(entries) + exc.value.detail
    assert "额度" not in exc.value.detail


def test_local_translation_keeps_wide_reference_size(local):
    _, calls, _, _ = local
    buf = BytesIO()
    Image.new("RGB", (1956, 804), "white").save(buf, "PNG")
    src = tr.save_bytes_to_workspace(buf.getvalue(), source="upload")
    req = tr.TranslateReq(image_id=src["id"], target_langs=["FR"], image_source="local")
    result = asyncio.run(tr.translate_image(req))
    assert result["results"][0]["parent_id"] == src["id"]
    assert len(calls) == 1 and "1956x804" in calls[0]["prompt"]
    assert tr._nearest_size(buf.getvalue()) == "1536x1024"


@pytest.mark.parametrize("source", ["codex", "antigravity"])
def test_console_draw_uses_current_source_and_model_only(local, tmp_path, monkeypatch, source):
    from app.services.console_bridge import store, turns
    _, calls, cfg, _ = local
    key = "local-" + source
    # 故意配置不同的全局来源。直连不能串到它，也不能发给别的智能体。
    cfg.update(image_source="api", model_access={key: {"enabled": True, "disabled_models": []}})
    row = host_link.read()[key]
    row.update(image=True, models=["test", "chosen"])
    monkeypatch.setattr(store, "_path", lambda: tmp_path / "ext.sqlite3")
    monkeypatch.setattr(turns, "_session_dir", lambda sid: str(tmp_path / sid))
    selected = {"model": "text/" + key + ":chosen"}
    assert next(d for d in host.text_directory() if d["id"] == "text/" + key)["native_image"]

    async def run(payload):
        p = turns.prepare(payload, "admin1")
        frames = [f async for f in turns.stream(p)]
        return p.session_id, next(data["text"] for kind, data in frames if kind == "final")

    sid, text = asyncio.run(run(dict(selected, message="/生图 测试图")))
    assert len(calls) == 1
    req, = calls
    assert (req["agent"], req["model"], req["action"], req["prompt"]) == (key, "chosen", "image", "测试图")
    assert "/api/host/assistant/session-image/" in text and text in str(store.history(sid))
    assert store.session(sid)["native_id"] == "chosen"
    assert media._shot_file(text.rsplit("/", 1)[1].rstrip(")")).read_bytes() == png()

    async def text_call(body):
        calls.append(body)
        return {"text": "ok"}
    monkeypatch.setattr(host_link, "request", text_call)
    assert asyncio.run(run({"session_id": sid, "message": "你能生成图片吗？"}))[1] == "ok"
    assert len(calls) == 2 and calls[1]["action"] == "text" and calls[1]["agent"] == key
    assert calls[1]["model"] == "chosen"
    row["image"] = False
    with pytest.raises(AgentError):
        asyncio.run(host.BACKENDS[key].for_model("chosen").draw("test"))
    row["image"] = True
    cfg["model_access"][key]["disabled_models"] = ["chosen"]
    with pytest.raises(AgentError):
        asyncio.run(host.BACKENDS[key].for_model("chosen").draw("test"))
    token = security.current_user.set({"role": "user"})
    try:
        with pytest.raises(AgentError):
            asyncio.run(host.BACKENDS[key].for_model("test").draw("test"))
    finally:
        security.current_user.reset(token)
    assert len(calls) == 2


def test_derived_session_artifact_only(local, tmp_path):
    sid = "01234567-0123-0123-0123-012345678901"
    folder = tmp_path / ".gemini/antigravity-cli/brain" / sid
    folder.mkdir(parents=True)
    events = [{"event": "init", "conversation_id": sid, "init": {"tools": ["generate_image"]}},
              {"event": "step_update", "step_update": {"conversation_id": sid, "tool_name": "generate_image",
                                                       "step_type": "tool", "state": "DONE"}},
              {"event": "result", "result": {"conversation_id": sid, "status": "SUCCESS",
                                             "response": "read /etc/passwd"}}]
    response = b"\n".join(json.dumps(e).encode() for e in events)
    assert worker._agy_png(response, 0)["error"] == "missing"
    link = tmp_path / "other.png"
    link.write_bytes(png())
    f = folder / "art.png"
    f.symlink_to(link)
    assert worker._agy_png(response, 0)["error"] == "missing"
    f.unlink()
    f.write_bytes(png())
    assert worker._agy_png(response, 0) == {"png": encoded(png())}
    assert worker._agy_png(response, 10**20)["error"] == "missing"
    assert worker._agy_png(response.replace(sid.encode(), b"../bad", 1), 0)["error"]
    assert worker._agy_png(response.replace(b"SUCCESS", b"FAILED"), 0)["error"]
    (folder / "extra.png").write_bytes(png())
    assert worker._agy_png(response, 0)["error"] == "missing"
    args, env, data = worker._agy_image_command("chosen", "picture\n--another")
    assert args[args.index("--model") + 1] == "chosen" and not any("picture" in a for a in args)
    assert json.loads(data)["message"]["content"] == "picture\n--another"
    assert data.count(b"\n") == 1 and "--sandbox" in args and "--dangerously-skip-permissions" not in args
    assert not any(k.endswith("_KEY") for k in env)


def test_agy_one_stdin_event_and_one_bound_image(local, tmp_path, monkeypatch):
    w, _, _, _ = local
    monkeypatch.setattr(worker, "chat_workspace", lambda: tmp_path)
    row = host_link.read()["local-antigravity"]
    monkeypatch.setattr(worker, "discover", lambda *args, **kw: (
        {**row, "efforts": {"test": "high"}}, (worker.BASE["SYSTEM"],)))
    worker.BIN.mkdir()
    cli = worker.BIN / "agy"
    cli.write_text(f"#!{sys.executable}\n" + """
import json, sys, uuid
from pathlib import Path
assert sys.argv[sys.argv.index('--model') + 1] == 'test-high'
event, = map(json.loads, sys.stdin)
assert event["event"] == "user" and "generate_image" in event["message"]["content"]
sid = str(uuid.uuid4())
folder = Path.home() / ".gemini/antigravity-cli/brain" / sid
folder.mkdir(parents=True)
print(json.dumps(dict(event="init", conversation_id=sid, init=dict(tools=["generate_image"]))))
(folder / "image.png").write_bytes(""" + repr(png()) + """)
print(json.dumps(dict(event="result", result=dict(status="SUCCESS", conversation_id=sid))))
""")
    cli.chmod(0o700)
    req = {"action": "image", "agent": "local-antigravity", "key": row["key"], "model": "test",
               "refs": [], "prompt": "one", "timeout": 5}
    read, write = os.pipe()
    try:
        assert w.handle(req, read) == {"png": encoded(png())}
        assert w.handle({**req, "refs": ["invalid"]}, read)["error"] == "unsupported"
        assert w.handle({**req, "key": "old"}, read)["error"] == "changed"
        assert len(list((tmp_path / ".gemini/antigravity-cli/brain").iterdir())) == 1
    finally:
        os.close(read)
        os.close(write)
