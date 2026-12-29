"""统一账号计划、单店核验和自动同步，包括计划执行期间的撤销。"""
import asyncio
from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from app.core import security, tradeos, users
from app.services import ai_synthesis_service, ivyea_agent_service, personal_reports as reports
from app.services import schedules as sc, store_insights_service
from app.services.bi import scope, source, sync, warehouse
from test_account_bi import api, owner
import test_account_store

accounts = test_account_store.accounts
stores = test_account_store.stores

API = "/api/schedules"
REQUEST = {"kind": "sync", "sid": 11, "days": 3}
BODY = {"name": "销售日报", "cron": "0 9 * * *", "business": REQUEST}


@pytest.fixture
def business(tmp_path, monkeypatch, stores):
    clients, sellers = stores
    monkeypatch.setattr(sc, "_db_path", lambda: tmp_path / "schedules.sqlite3")
    monkeypatch.setattr(sc, "_main_loop", None)
    monkeypatch.setattr(tradeos, "task_account_active", lambda subject: True)
    monkeypatch.setattr(sync, "_CALL_GAP_S", 0)
    sc.init_db()
    calls = []

    def blocked(*a, **k):
        pytest.fail("个人业务计划进入共享工具或模型")

    monkeypatch.setattr(ai_synthesis_service, "generate_text", blocked)
    monkeypatch.setattr(ivyea_agent_service, "chat_stream", blocked)
    catalog = api.call

    async def provider(route, params, *, method, acct):
        if method == "GET":
            return await catalog(route, params, method=method, acct=acct)
        uid = security.workspace_id()
        assert acct.secret == f"secret-{uid}" and route == source.ROUTE
        assert method == "POST" and str(params["sid"]) == "11"
        calls.append((uid, params["start_date"]))
        row = {**dict.fromkeys(warehouse.SUM_METRICS, 0), "sid": "11", "currency_code": "USD",
               "asin": "B000000001", "item_name": f"only-{uid}", "amount": 100 * uid}
        return {"code": 0, "data": {"total": 1, "list": [row]}}

    monkeypatch.setattr(api, "call", provider)
    return (*clients, sellers, calls)


def test_private_sync_and_report(business, accounts):
    a, b, _, calls = business
    for uid, mine, other in [(1, a, b), (2, b, a)]:
        res = mine.post(API, json=BODY)
        assert res.status_code == 200, res.text
        assert "secret" not in res.text and "binding" not in res.text
        task = res.json()["task"]
        assert task["business"]["store"] == f"店铺{uid}" and task["prompt"] == ""
        assert task["id"].startswith("biz-")
        path = f"{API}/{task['id']}"
        assert other.post(path + "/run").status_code == 404
        assert other.patch(path, json={"enabled": False}).status_code == 404
        assert mine.patch(path, json={"prompt": "run a command"}).status_code == 400
        assert mine.patch(path, json={"skill": "shared"}).status_code == 400
        assert mine.patch(path, json={"business": {**REQUEST, "sid": 22}}).status_code == 400
        assert not mine.patch(path, json={"enabled": False}).json()["task"]["enabled"]
        assert sc.run_task_now(sc.get_task(task["id"]), "scheduled")["status"] == "stopped"
        assert mine.patch(path, json={"enabled": True}).json()["task"]["enabled"]
        run = sc.run_task_now(sc.get_task(task["id"]), "scheduled")
        assert run["status"] == "done", run
        with owner(uid):
            last = date.fromisoformat(scope.catalog()["stores"][11]["last_day"])
            assert calls[-3:] == [(uid, str(last - timedelta(days=i))) for i in range(3)]
            assert warehouse.coverage("USD")["rows"] == 3
        assert f"店铺{uid}" in mine.get(path + "/runs").text
        assert other.get(path + "/runs").status_code == 404
        assert task["id"] not in accounts[0]("admin").get(API).text
        assert mine.patch(path, json={"business": {**REQUEST, "kind": "overview"}}).status_code == 200
        result = mine.post(path + "/run").json()["run"]
        assert result["status"] == "done" and f"销售额 {uid * 300}" in result["output"], result
    assert len(calls) == 6 and not warehouse.coverage("USD")["rows"]


def test_plan_rechecks_owner_binding_and_currency(business, accounts, monkeypatch):
    a, _, sellers, calls = business
    for extra in ({"owner": 1}, {"sid": 99}, {"sid": True}, {"days": 8}, {"kind": "ads_adjust"}):
        assert a.post(API, json={**BODY, "business": {**REQUEST, **extra}}).status_code in (400, 422)
    for extra in ({"workspace": "/tmp"}, {"prompt": "x"}, {"skill": "arbitrary"}):
        assert a.post(API, json={**BODY, **extra}).status_code == 400
    assert accounts[0]("admin").post(API, json=BODY).status_code == 400
    tid = a.post(API, json=BODY).json()["task"]["id"]
    task = sc.get_task(tid)
    assert "secret" not in task["prompt"] and "app1" not in task["prompt"]
    sellers[1]["seller_id"] = "replaced"
    assert sc.run_task_now(task)["status"] == "error"
    sellers[1]["seller_id"] = "seller-1"
    assert a.patch("/api/bi/currency", json={"currency": "CNY"}).status_code == 200
    assert sc.run_task_now(task)["status"] == "error"
    monkeypatch.setattr(tradeos, "task_account_active", lambda subject: False)
    assert sc.run_task_now(task)["status"] == "stopped"
    users.set_linked_access(users.settings.tradeos_issuer, users.linked_subject(1, users.settings.tradeos_issuer), False)
    assert sc.run_task_now(task)["status"] == "stopped"
    assert calls == []


def test_disable_during_download_and_retain_good_data(business, monkeypatch):
    a, _, _, calls = business
    tid = a.post(API, json=BODY).json()["task"]["id"]
    task = sc.get_task(tid)
    assert sc.run_task_now(task)["status"] == "done"
    previous = api.call

    async def failure(route, params, **kw):
        if route == source.ROUTE:
            raise ValueError("test request rejected")
        return await previous(route, params, **kw)

    monkeypatch.setattr(api, "call", failure)
    assert sc.run_task_now(task)["status"] == "error"
    with owner(1):
        assert warehouse.coverage("USD")["rows"] == 3
        assert len(sync.current_state().progress["retained"]) == 3
        with pytest.raises(reports.PlanError):
            asyncio.run(reports.read(reports.ReportRequest(kind="overview", sid=11)))

    async def disable(route, params, **kw):
        if route == source.ROUTE:
            sc.update_task(tid, enabled=False)
        return await previous(route, params, **kw)

    monkeypatch.setattr(api, "call", disable)
    assert sc.run_task_now(task, "scheduled")["status"] == "error"
    assert len(calls) == 4
    with owner(1):
        assert sync.current_state().progress["done"] == 0


def test_read_tools_are_narrow(business, monkeypatch):
    a, _, _, _ = business
    with pytest.raises(ValidationError):
        reports.ReportRequest(**REQUEST)
    for extra in ({"principal": 2}, {"force": True}, {"prompt": "x"}):
        with pytest.raises(ValidationError):
            reports.ReportRequest(kind="inventory", sid=11, **extra)

    async def inventory(sids):
        assert security.workspace_id() == 1 and sids == [11]
        return {"synced_at": "2026-12-01", "stores": [{"sid": 11}], "params": {"warn_days": 21},
                "summary": {"skus": 1, "out": 1, "low": 0},
                "rows": [{"sid": 11, "dormant": False, "status": "out", "msku": "abc-1", "fulfillable": 0}]}

    monkeypatch.setattr(store_insights_service, "inventory", inventory)
    tid = a.post(API, json={**BODY, "business": {"kind": "inventory", "sid": 11}}).json()["task"]["id"]
    assert "abc-1" in a.post(f"{API}/{tid}/run").json()["run"]["output"]

def test_due_tasks_run_on_web_loop_as_their_owners(business, monkeypatch):
    a, b, _, calls = business
    ids = [client.post(API, json=BODY).json()["task"]["id"] for client in (a, b)]
    text = a.post(API, json={"name": "draft", "cron": BODY["cron"], "prompt": "test"}).json()["task"]["id"]
    with sc._conn() as conn:
        conn.execute("UPDATE scheduled_tasks SET next_run=1")
    ticks = 0

    async def tick():
        nonlocal ticks
        ticks += 1
        if ticks > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(sc, "_daily_backup_tick", tick)
    monkeypatch.setattr(sc, "_budget_paused", lambda: True)
    monkeypatch.setattr(sc, "TICK_SECONDS", 0)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(asyncio.wait_for(sc.scheduler_loop(), timeout=15))
    assert ticks == 2 and not sc.due_tasks()
    assert sc.list_runs(text)[0]["status"] == "skipped"
    assert sorted(u for u, _ in calls) == [1, 1, 1, 2, 2, 2]
    for uid, tid in enumerate(ids, 1):
        run, = sc.list_runs(tid)
        assert run["status"] == "done" and run["trigger"] == "scheduled", run
        assert f"店铺{uid}" in run["output"] and f"店铺{3 - uid}" not in run["output"]
        assert not sc.live(tid)
    assert security.workspace_id() is None


def test_read_reports_respect_real_windows_and_freshness(business, monkeypatch):
    from app.services import ads_board_service, promotions_service

    a, _, _, _ = business
    with owner(1):
        last = scope.catalog()["stores"][11]["last_day"]
    stale = False

    async def ads(sids, *, days, ad_type, caller):
        assert sids == [11] and days == 1 and ad_type == "all"
        return {"scope": {"sids": sids}, "data_from": "snapshot", "currency": "USD",
                "trend": [{"date": "1999-01-01" if stale else last}], "totals": {"spend": 13}}

    async def profit(sids, *, days):
        assert sids == [11] and days == 1
        return {"stores": [{"sid": 11, "start": last, "end": last, "currency": "USD",
                            "source": "products" if stale else "store", "profit": 25}]}

    async def promo(sids, *, horizon_days):
        assert sids == [11] and horizon_days == 1
        return {"scope": {"sids": sids}, "items": [], "generated_at": "now", "summary": {"upcoming": 4},
                "freshness": {"known": False, "stale": stale, "hint": "同步时间未知"}}

    monkeypatch.setattr(ads_board_service, "board", ads)
    monkeypatch.setattr(store_insights_service, "profit", profit)
    monkeypatch.setattr(promotions_service, "board", promo)
    for kind, checks in [("ads", (last, "花费 13")), ("profit", (last, "毛利 25")),
                         ("promotions", ("同步时间未知", "即将开始 4"))]:
        tid = a.post(API, json={**BODY, "business": {"kind": kind, "sid": 11}}).json()["task"]["id"]
        stale = False
        run = a.post(f"{API}/{tid}/run").json()["run"]
        assert run["status"] == "done" and all(s in run["output"] for s in checks), run
        stale = True
        assert a.post(f"{API}/{tid}/run").json()["run"]["status"] == "error"
