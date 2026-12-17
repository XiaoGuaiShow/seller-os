"""隔离测试。只使用临时 HOME 和假命令，不允许发送真实请求。"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

from app.core import security
from app.core.errors import ServiceError
from app.services import global_agent, ivyea_agent_service
from app.services.agent_backends import host, host_link, registry
from app.services.agent_backends.protocol import AgentError, Detection, TaskRequest
from app.services.quota import local_worker as worker


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USER", "tester")
    monkeypatch.setattr(worker, "HOME", tmp_path)
    monkeypatch.setattr(worker, "BIN", tmp_path / "bin")
    monkeypatch.setattr(host_link, "root", lambda: tmp_path)
    monkeypatch.setattr(host, "agent_model", lambda k: "")
    monkeypatch.setattr(host.audit, "record", lambda *a, **k: None)
    monkeypatch.setitem(worker.BASE, "_account", lambda *a, **kw: {})
    monkeypatch.setattr(worker, "query", lambda *a: pytest.fail("real CLI"))
    token = security.current_user.set({"role": "admin"})
    yield
    security.current_user.reset(token)


def test_registry_only_when_enabled(monkeypatch):
    key = "local-codex"
    assert {k: v.label for k, v in host.BACKENDS.items()} == {
        "local-codex": "Codex", "local-claude": "Claude Code", "local-antigravity": "Antigravity",
    }
    assert key not in registry.ids()
    host_link.snapshot().touch()
    assert key in registry.ids()
    assert not registry.get(key).detect().ready
    monkeypatch.setattr(host_link, "read", lambda: {key: {"installed": True, "login": True, "models": ["test"]}})
    assert registry.get(key).detect().ready
    monkeypatch.setattr(host, "agent_model", lambda k: "old")
    assert not registry.get(key).detect().ready
    with pytest.raises(ServiceError):
        global_agent.set_model(key, "other")


def test_nonadmin_and_tools_blocked():
    backend = host.BACKENDS["local-claude"]
    with pytest.raises(AgentError):
        asyncio.run(backend.run_task(TaskRequest("test", write=True)))
    with pytest.raises(AgentError):
        asyncio.run(backend.run_task(TaskRequest("test", skill="skill")))
    security.current_user.set({"role": "employee"})
    with pytest.raises(AgentError, match="管理员"):
        asyncio.run(backend.complete("test", "", 2))


def test_installed_not_logged_in_never_saved(monkeypatch):
    monkeypatch.setattr(registry, "detect", lambda key, **kw: Detection(key, "CLI", installed=True))
    with pytest.raises(AgentError, match="未就绪"):
        registry.select("codex")


@pytest.mark.parametrize("name", ["codex", "claude", "antigravity"])
def test_worker_verifies_identity_and_choice_before_dispatch(monkeypatch, name):
    state = ["one"]
    monkeypatch.setattr(worker, "discover", lambda k, data, **kw:
                        (dict(installed=True, login=True, models=["valid"]), tuple(state)))
    calls = []
    monkeypatch.setattr(worker, "execute", lambda *args: calls.append(args) or {"text": "ok"})
    w = worker.Worker()
    key = "local-" + name
    item = w.handle({"action": "sync"}, None)["items"][key]
    req = dict(agent=key, model="--unsafe", action="text", prompt="hello", system="", key=item["key"], timeout=5)
    assert w.handle(req, None)["error"] == "changed"
    req["model"] = "valid"
    assert w.handle(req, None) == {"text": "ok"}
    state[0] = "two"
    assert w.handle(req, None)["error"] == "changed"
    assert len(calls) == 1


def test_fixed_command_and_stdin(tmp_path):
    assert worker.valid(["x", "--x", "x", "a;echo", "ok[1m]", "hello world"]) == ["x", "ok[1m]"]
    for name in ("claude", "codex"):
        argv, env, data = worker.command(name, (worker.BASE["SYSTEM"],), "test", "user-content", str(tmp_path))
        assert "user-content" not in repr(argv) and data == b"user-content"
        assert not any(key.endswith("KEY") for key in env)
        assert not any("bypass" in arg or "dangerously" in arg for arg in argv)
    with pytest.raises(ValueError):
        worker.codex_home("../../tmp")


def test_cancel_terminates_process_group(monkeypatch):
    before, control = os.pipe()
    def command(*a):
        return [sys.executable, "-c", "import time; time.sleep(8)"], {}, b""
    monkeypatch.setattr(worker, "command", command)
    import threading
    t = threading.Timer(.1, lambda: os.write(control, b'x'))
    t.start()
    try:
        assert worker.execute("mock", (), "", "hello", 3, before) == {"error": "cancelled"}
    finally:
        t.join()
        os.close(control)
        os.close(before)


def test_primary_inventory_distinct_from_host(monkeypatch):
    def get(method, path, **kw):
        if path == "/health":
            return {"model": {"provider": "source", "model": "actual", "other": "private"}}
        return {"providers": [{"id": "source", "models": ["builtin"]}, {"id": "other", "models": []}]}
    monkeypatch.setattr(ivyea_agent_service, "request_json", get)
    d = ivyea_agent_service.model_providers()
    assert d["providers"][0]["models"] == ["actual", "builtin"]
    assert [row["id"] for row in d["providers"]] == ["source"]
    assert "private" not in repr(d)


def test_local_switch_protects_dispatch_and_keeps_login(monkeypatch):
    from app.core import hub_settings
    cfg = {"model_access": {}}
    monkeypatch.setattr(hub_settings, "load", lambda: cfg)
    key = "local-antigravity"
    raw = {key: {"installed": True, "login": True, "models": ["a", "b"]}}
    monkeypatch.setattr(host_link, "read", lambda: raw)
    backend = host.BACKENDS[key]
    assert not backend.detect().ready and backend.detect().logged_in
    with pytest.raises(AgentError, match="关闭"):
        asyncio.run(backend.complete("test", "", 1, "a"))
    cfg["model_access"][key] = {"enabled": True, "disabled_models": ["b"]}
    monkeypatch.setattr(host, "agent_model", lambda k: "a")
    assert backend.detect().ready and backend.detect().models == ["a"]
    with pytest.raises(AgentError):
        asyncio.run(backend.complete("test", "", 1, "b"))
    assert raw[key]["login"] and raw[key]["models"] == ["a", "b"]


@pytest.fixture
def directory(monkeypatch):
    key = "local-antigravity"
    host_link.snapshot().touch()
    cfg = {"model_access": {key: {"enabled": True, "disabled_models": ["hidden"]}}}
    monkeypatch.setattr(host.hub_settings, "load", lambda: cfg)
    monkeypatch.setattr(host_link, "read", lambda: {key: {
        "login": True, "installed": True, "models": ["One", "Two", "hidden"],
        "account": "当前", "key": "internal-only",
    }})
    calls = []

    async def reply(body):
        calls.append((body["agent"], body["model"]))
        await asyncio.sleep(0)
        return {"text": body["model"]}

    monkeypatch.setattr(host_link, "request", reply)
    return cfg["model_access"][key], calls


def test_text_directory_scope_and_obsolete_choices(directory):
    from app.services.insight import jobs
    rule, calls = directory
    rows = host.text_directory()
    assert len(rows) == 1 and rows[0]["models"] == ["One", "Two"]
    assert "internal-only" not in str(rows)
    selected = "text/local-antigravity:One"
    assert jobs.clean_agent(selected) == selected
    bound = host.text_selection(selected)[0]
    for raw in ("text/local-antigravity:one", "text/local-antigravity:hidden", "text/local-antigravity:"):
        with pytest.raises(ValueError):
            jobs.clean_agent(raw)
    rule["enabled"] = False
    assert not host.text_directory()
    with pytest.raises(AgentError):
        asyncio.run(bound.complete("prompt", "", 2))
    rule["enabled"] = True
    security.current_user.set({"role": "employee"})
    assert not host.text_directory()
    with pytest.raises(ValueError, match="管理员"):
        jobs.clean_agent(selected)
    assert not calls


def test_report_and_review_model_is_request_scoped(directory):
    from app.services import ai_synthesis_service as ai, lingxing_ai
    from app.services.insight import ai as insight

    async def run():
        a = "text/local-antigravity:One"
        b = "text/local-antigravity:Two"
        ai.preferred_agent.set(a)
        insight.job_agent.set(b)
        assert await asyncio.gather(ai.generate_text("x"), insight.generate("x", ""),
                                    lingxing_ai._review_generate(b, "x")) == ["One", (b, "Two"), "Two"]
    asyncio.run(run())
    assert sorted(directory[1]) == [("local-antigravity", m) for m in ("One", "Two", "Two")]
    assert not host.BACKENDS["local-antigravity"].requested


def test_text_session_owner_model_and_restrictions(directory, monkeypatch, tmp_path):
    from app.services.console_bridge import store, turns
    monkeypatch.setattr(store, "_path", lambda: tmp_path / "ext.sqlite3")
    monkeypatch.setattr(turns, "_session_dir", lambda sid: str(tmp_path / sid))
    payload = {"model": "text/local-antigravity:One", "message": "x"}
    for field, value in (("approval", "auto"), ("goal_mode", True), ("attachments", ["file"]), ("skill", "a")):
        with pytest.raises(AgentError, match="移除附件"):
            turns.prepare({**payload, field: value}, "alice")
    p = turns.prepare(payload, "alice")

    async def run():
        return [f async for f in turns.stream(p)]

    asyncio.run(run())
    assert store.session(p.session_id)["native_id"] == "One"
    again = {"session_id": p.session_id, "message": "again"}
    with pytest.raises(AgentError, match="其他用户"):
        turns.prepare(again, "bob")
    with pytest.raises(AgentError, match="新建任务"):
        turns.prepare({**again, "model": "other:One"}, "alice")
    assert turns.prepare(again, "alice").backend.requested == "One"
    assert directory[1] == [("local-antigravity", "One")]


def test_native_model_respects_provider_and_original_case(monkeypatch):
    from app.services import ai_synthesis_service as ai
    from app.services.agent_backends import ivyea
    sent = []

    async def ready():
        return "http://127.0.0.1:1", {}

    async def stream(client, url, payload, headers):
        sent.append(payload["model"])
        yield "token", {"text": "ok"}

    monkeypatch.setattr(ivyea.IvyeaBackend, "_ready", staticmethod(ready))
    monkeypatch.setattr(ivyea, "_sse", stream)
    monkeypatch.setattr(ivyea_agent_service, "require_model", lambda *a: None)
    monkeypatch.setattr(ivyea_agent_service, "model_providers", lambda: {
        "providers": [{"id": "fixture", "models": ["M:Tag"], "key_status": "valid"}]})
    assert asyncio.run(ai.generate_text_provider("model/fixture:M:Tag", "x")) == "ok"
    with pytest.raises(RuntimeError, match="目录"):
        asyncio.run(ai.generate_text_provider("model/other:M:Tag", "x"))
    assert sent == ["fixture:M:Tag"]


def test_directory_independent_and_primary_protected(directory, monkeypatch):
    from app.services import settings_center

    def offline(*a, **kw):
        raise ivyea_agent_service.IvyeaAgentUnavailable("offline")

    monkeypatch.setattr(ivyea_agent_service, "request_json", offline)
    directory_data = ivyea_agent_service.model_providers()
    assert directory_data["providers"] == [] and directory_data["text_agents"][0]["label"] == "Antigravity"
    with pytest.raises(ivyea_agent_service.IvyeaAgentUnavailable):
        ivyea_agent_service.model_providers(manage=True)
    with pytest.raises(ServiceError, match="主脑"):
        settings_center._check_model_updates({"ivyea_agent_provider": "text/local-antigravity"})
    security.current_user.set({"role": "employee"})
    with pytest.raises(ivyea_agent_service.IvyeaAgentUnavailable):
        ivyea_agent_service.model_providers()


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    folder = tmp_path / "orca/workspaces/SellerOS-Antigravity"
    folder.mkdir(mode=0o700, parents=True)
    monkeypatch.setattr(worker, "NODE", tmp_path)
    monkeypatch.setattr(worker, "ENTRY", tmp_path / "stub.js")
    worker.ENTRY.touch()
    return folder


@pytest.mark.parametrize("case", [
    "success", "terminal", "wrong_folder", "wrong_agent", "previous", "wrong_session",
    "shared", "fenced", "mismatch", "shortened", "more", "failed", "timeout", "cancel",
])
def test_desktop_text_only_once(case, desktop, monkeypatch):
    sid = "00000000-0000-0000-0000-000000000001"
    rid = "00000000-0000-0000-0000-000000000002"
    target = "orca_session_id:" + sid
    sent = []
    reads = []
    text = "只答 OK\n测试 $(false) --now"

    def call(folder, end, control, *args, **kw):
        assert folder == desktop
        if args[0] == "launch":
            assert args[1:] == ("--worktree", "path:" + str(folder), "--surface", "chat",
                               "--agent", "antigravity", "--model", "gemini-4-neon")
            return dict(outcome=dict(kind="terminal" if case == "terminal" else "structured", sessionId=sid),
                        receipt=dict(mode="structured"), worktreeId="id::" + ("bad" if case == "wrong_folder" else str(folder)))
        if args[0] == "read":
            assert args[1] == target
            reads.append(1)
            entries = [dict(kind="message", role="user", text=text if case != "mismatch" else "other"),
                       dict(kind="message", role="assistant", text="OK", shortened=case == "shortened")]
            if case == "more":
                entries.append(dict(kind="message", role="user", text="next"))
            return dict(kind="chat", source="chat", orcaSessionId=sid, limited=False,
                        agent="other" if case == "wrong_agent" else "antigravity",
                        entries=entries if sent or case == "previous" else [])
        if args[0] == target:
            assert reads and args == (target,) and kw == {"text": text}
            sent.append(1)
            return dict(status="accepted", receipt=dict(requestId=rid, orcaSessionId=rid if case == "wrong_session" else sid))
        assert args[:3] == ("wait", rid, "--timeout")
        if case == "timeout":
            raise TimeoutError
        if case == "cancel":
            raise InterruptedError
        return dict(status="fenced" if case == "fenced" else "done", requestId=rid, orcaSessionId=sid,
                    turn="shared" if case == "shared" else "own", outcome="failed" if case == "failed" else "success")

    monkeypatch.setattr(worker, "chat_call", call)
    result = worker.execute("antigravity", (), "gemini-4-neon", text, 30, None)
    if case == "success":
        assert result == {"text": "OK"}
    else:
        assert result == {"error": {"timeout": "chat_timeout", "cancel": "cancelled"}.get(case, "chat")}
    assert len(sent) == (0 if case in ("terminal", "wrong_folder", "wrong_agent", "previous") else 1)


def test_desktop_private_folder_required(desktop, monkeypatch):
    assert worker.chat_workspace() == desktop
    desktop.chmod(0o755)
    with pytest.raises(ValueError):
        worker.chat_workspace()
    desktop.chmod(0o700)
    (desktop / "unexpected").touch()
    with pytest.raises(ValueError):
        worker.chat_workspace()
    assert worker.execute("antigravity", (), "x", "text", 5, None, []) == {"error": "changed"}


def test_desktop_stdin_and_cancel(desktop, monkeypatch):
    import time
    reader, writer = os.pipe()
    try:
        fake = desktop.parent / "echo"
        fake.write_text("#!/bin/sh\ncat\n")
        fake.chmod(0o700)
        monkeypatch.setattr(worker, "NODE", fake)
        popen = worker.subprocess.Popen
        calls = []

        def capture(argv, **kw):
            assert "private-message" not in repr(argv) and "private-message" not in repr(kw["env"])
            assert argv[1:3] == ["-e", worker.SEND] and argv[-1] == "orca_session_id:test"
            assert kw["cwd"] == desktop and "shell" not in kw
            calls.append(1)
            return popen(argv, **kw)

        monkeypatch.setattr(worker.subprocess, "Popen", capture)
        args = (desktop, time.monotonic() + 3, reader, "orca_session_id:test")
        result = worker.chat_call(*args, text='{"ok":true,"result":{"message":"private-message"}}')
        assert result == {"message": "private-message"}
        os.write(writer, b"x")
        with pytest.raises(InterruptedError):
            worker.chat_call(*args, text="private-message")
        assert len(calls) == 1
    finally:
        os.close(reader)
        os.close(writer)


def test_preflight_failure_never_starts_or_replays(monkeypatch):
    import subprocess
    request = dict(action="text", agent="local-antigravity", prompt="a", model="chosen", timeout=30)
    worker_instance = worker.Worker()
    monkeypatch.setattr(worker, "execute", lambda *a: pytest.fail("unexpected dispatch"))
    calls = []

    def timeout(*args, **kw):
        calls.append(kw)
        raise subprocess.TimeoutExpired("fake", 15)

    monkeypatch.setattr(worker, "discover", timeout)
    assert worker_instance.handle(request, None) == {"error": "catalog_timeout"}
    assert calls == [{"sending": True}]
    monkeypatch.setitem(worker.BASE, "_account", timeout)
    assert worker_instance.handle(request, None) == {"error": "account_check"}
    assert calls[1:] == [{"timeout": 10}]
