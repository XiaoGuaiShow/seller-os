"""共用一个调度器。使用临时库和模拟文本通道，禁止外部调用。"""
import asyncio

import pytest
from fastapi.testclient import TestClient
import test_account_business

from app.core import security, tradeos, users
from app.services import ai_synthesis_service as ai
from app.services import automation, automation_steps, inbox_service, ivyea_agent_service
from app.services import schedules as sc

clients = test_account_business.clients
API = "/api/schedules"
BODY = {"name": "每日库存预警", "cron": "0 9 * * *", "prompt": "个人提示词"}


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch, clients):
    monkeypatch.setattr(sc, "_db_path", lambda: tmp_path / "schedules.sqlite3")
    monkeypatch.setattr(sc, "_main_loop", None)
    sc.init_db()
    monkeypatch.setattr(users, "list_users", lambda: [users.get_by_id(i) for i in (1, 2)])
    monkeypatch.setattr(users, "linked_subject", lambda uid, issuer: f"sub-{uid}")
    monkeypatch.setattr(tradeos, "task_account_active", lambda subject: subject in ("sub-1", "sub-2"))

    def blocked(*args, **kwargs):
        pytest.fail("个人计划进入了共享工具、通知或真实模型")

    for mod, key in [(ai, "generate_text"), (automation_steps, "engine_for"),
                     (automation_steps, "after_failure"), (automation_steps, "after_report"),
                     (ivyea_agent_service, "ensure_available"), (ivyea_agent_service, "chat_stream")]:
        monkeypatch.setattr(mod, key, blocked)


def test_account_schedule_visibility_and_edits(clients):
    a, b, admin = clients
    assert a.get("/api/automation/overview").status_code == 403
    assert a.post(API + "/preview-cron", params={"expr": BODY["cron"]}).json()["ok"]
    for client in clients:
        task = client.post(API, json={**BODY, "skill": ""}).json()["task"]
        assert [t["id"] for t in client.get(API).json()["tasks"]] == [task["id"]]
        url = f"{API}/{task['id']}"
        for other in clients:
            if client is other:
                continue
            assert task["id"] not in other.get(API).text
            assert other.patch(url, json={"prompt": "变更"}).status_code == 404
            assert other.get(url + "/runs").status_code == 404
            assert other.post(url + "/run").status_code == 404
            assert other.delete(url).status_code == 404
    assert admin.patch(url, json={"skill": "local"}).status_code == 200
    for uid, client in enumerate((a, b), 1):
        mine, = client.get(API).json()["tasks"]
        assert mine["principal"] == f"tradeos:{uid}"
        path = f"{API}/{mine['id']}"
        for data in ({"skill": "local"}, {"workspace": "dir"}, {"principal": "boss"},
                     {"role": "admin"}, {"id": "text-fake"}, {"personal_text": False}):
            assert client.post(API, json={**BODY, **data}).status_code in (400, 422)
            assert client.patch(path, json=data).status_code in (400, 422)
        assert not client.patch(path, json={"enabled": False}).json()["task"]["enabled"]
        assert client.delete(path).status_code == 200


def test_private_execution_context_and_automation_guards(clients, monkeypatch):
    a, b, admin = clients
    task = a.post(API, json=BODY).json()["task"]
    tid = task["id"]
    seen = []

    async def generate(prompt, inject_retrieval=True):
        seen.append((security.workspace_id(), ai.preferred_agent.get(), prompt, inject_retrieval))
        return "私人结果"

    monkeypatch.setattr(ai, "generate_text", generate)
    first = a.post(f"{API}/{tid}/run").json()["run"]
    assert first["status"] == "done" and first["output"] == "私人结果"
    assert not first["session_id"] and not first["report"]
    assert "私人结果" in a.get(f"{API}/{tid}/runs").text
    token = ai.preferred_agent.set("shared")
    caller = security.current_user.get()
    try:
        async def schedule():
            monkeypatch.setattr(sc, "_main_loop", asyncio.get_running_loop())
            return await asyncio.to_thread(sc.run_task_now, task, "scheduled")

        assert asyncio.run(schedule())["output"] == "私人结果"
        assert security.current_user.get() == caller and ai.preferred_agent.get() == "shared"
    finally:
        ai.preferred_agent.reset(token)
    assert seen == [(1, "", BODY["prompt"], False)] * 2
    assert inbox_service._schedule_runs("tradeos:1", False)[0]["link"] == "/automation"
    assert not inbox_service._schedule_runs("tradeos:2", False)
    assert not inbox_service._schedule_runs("admin", True)
    assert not automation._schedule_tasks()
    assert not automation._schedule_tasks("tradeos:1", False)
    with pytest.raises(KeyError):
        automation.run_detail(first["id"], "tradeos:1", False)
    detail = "/api/automation/runs/" + first["id"]
    assert admin.get(detail).status_code == 404
    assert admin.post(detail + "/act", json={"item_id": "item"}).status_code == 404
    step = "/api/automation/steps/task:" + tid
    for method, data in (("run", {}), ("stop", {}), ("enable", {"enabled": False}), ("config", {"at": "11:30"})):
        assert admin.post(f"{step}/{method}", json=data).status_code == 404
    assert sc.get_task(tid)["enabled"] and sc.get_task(tid)["cron"] == BODY["cron"]
    assert b.get(f"{API}/{tid}/runs").status_code == 404


def test_recheck_before_run_and_keep_legacy_closed(clients, monkeypatch):
    a, _, admin = clients
    legacy = sc.create_task(**BODY, principal="tradeos:1", role="user")
    assert legacy["id"] not in a.get(API).text and legacy["id"] not in admin.get(API).text
    assert sc.run_task_now(legacy, "scheduled")["status"] == "stopped"
    task = a.post(API, json=BODY).json()["task"]
    tid = task["id"]
    sc.update_task(tid, enabled=False)
    assert sc.run_task_now(task, "scheduled")["status"] == "stopped"
    monkeypatch.setattr(tradeos, "task_account_active", lambda subject: False)
    assert a.post(f"{API}/{tid}/run").json()["run"]["status"] == "stopped"
    monkeypatch.setattr(tradeos, "task_account_active", lambda subject: True)
    monkeypatch.setattr(users, "list_users", lambda: [{**users.get_by_id(1), "status": "suspended"}])
    assert sc.run_task_now(sc.get_task(tid))["status"] == "stopped"


def test_fail_closed_without_provider_details(clients, monkeypatch):
    async def fail(*args, **kwargs):
        raise RuntimeError("sensitive-internal-address")

    monkeypatch.setattr(ai, "generate_text", fail)
    a = clients[0]
    task = a.post(API, json=BODY).json()["task"]
    result = a.post(f"{API}/{task['id']}/run")
    assert result.json()["run"]["status"] == "error"
    assert "sensitive" not in result.text and not sc.live(task["id"])


def test_schedule_gate_keeps_legacy_grants(monkeypatch):
    from app import main

    client = TestClient(main.app, base_url=test_account_business.BASE)
    assert client.get(API).status_code == 401
    client.cookies.set(security.settings.session_cookie_name, security.issue_session(1, "user"))
    # 没有统一登录凭据的旧会话，即使存有 agents 授权也不能进入个人计划。
    assert client.get(API).status_code == 403
    row = {"id": 1, "role": "user", "status": "active", "email": "local@example.test"}
    monkeypatch.setattr(users, "get_by_id", lambda uid: row)
    assert client.get(API).status_code == 403
    row["permissions"] = ["agents"]
    assert client.get(API).status_code == 200
