"""真实应用、临时店铺和工单库。模型、通知与外部读写在边界替换。"""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core import audit, host_access, hub_settings, marketplaces, security, users
from app.services import lingxing_ai
from app.services import lingxing_automation as auto
from app.services import lingxing_data as data
from app.services import lingxing_operate as op
from app.services import lingxing_profit as profit
from app.services import lingxing_service as gw
from app.services.bi import warehouse
from conftest import sso_cookie


def product(asin, parent, amount):
    return {
        **dict.fromkeys(warehouse.SUM_METRICS, 0),
        "asin": asin,
        "parent_asin": parent,
        "volume": 3,
        "amount": 150,
        "predict_gross_profit": amount,
        "spend": 32.15,
    }


@pytest.fixture
def store(tmp_path, monkeypatch):
    from app import main
    from app.core import config
    from app.routers import auth

    settings = config.settings
    for mod in (auth, security, host_access, users):
        monkeypatch.setattr(mod, "settings", settings)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    origin = "https://seller.example.test"
    monkeypatch.setattr(main, "_ALLOWED", {origin})
    monkeypatch.setattr(gw, "_db_path", lambda: tmp_path / "lx.sqlite3")
    monkeypatch.setattr(warehouse, "db_path", lambda: tmp_path / "bi.sqlite3")
    monkeypatch.setattr(hub_settings, "_path", lambda: tmp_path / "settings.json")
    monkeypatch.setattr(op, "_op_lock", asyncio.Lock())
    monkeypatch.setattr(auto, "_run_lock", asyncio.Lock())
    gw.init_db()
    audit.init_db()
    catalog = {
        "sid": 101,
        "seller_id": "example-seller",
        "name": "Sandbox",
        "marketplace_id": "ATVPDKIKX0DER",
        "country": "美国",
        "has_ads_setting": 1,
    }
    shop = marketplaces.store_meta(catalog)
    warehouse.save_stores([shop])
    day = data.campaign_today(shop, datetime.now(timezone.utc)) - timedelta(days=8)
    products = [product("EXAMPLE001", "EXAMPLE000", -27.51), product("EXAMPLE002", "EXAMPLE000", 10)]
    warehouse.replace_day(101, day.isoformat(), "USD", products)
    hub_settings.save(
        {
            "lingxing_enabled": True,
            "lingxing_scope_stores": "101",
            "lingxing_auto_report_days": 1,
            "lingxing_target_acos_override": 0.25,
            "lingxing_opt_exclude_recent_days": 7,
            "lingxing_fast_lane_enabled": True,
            "lingxing_operate_require_human": True,
        }
    )
    base = {"profile_id": 2, "campaign_id": 10, "state": "enabled"}
    group = dict(base, ad_group_id=80)
    metrics = {"clicks": 30, "cost": 20, "sales": 10, "orders": 2, "impressions": 750}
    src = {
        "spCampaigns": [dict(base, daily_budget=20, name="Example")],
        "spProductAds": [dict(group, ad_id=12, asin="EXAMPLE001", sku="TEST")],
        "spAdGroups": [dict(group, default_bid=1)],
        "spCampaignReports": [dict(base, **metrics)],
        "spTargetReports": [dict(group, target_id=70, **metrics)],
        "spTargets": [dict(group, target_id=70, bid=1)],
    }
    plan = {
        "sid": 101,
        "campaign_id": "10",
        "action": "decrease_bid",
        "target_id": "70",
        "current": {"daily_budget": 20, "state": "enabled", "bid": 1},
        "proposed": {"bid": 0.85},
        "rationale": "定向花费超过归因销售，控制风险",
    }
    fake = SimpleNamespace(
        shop=shop,
        catalog=catalog,
        day=day,
        products=products,
        src=src,
        plan=plan,
        prompts=[],
        writes=[],
        reply=None,
        reviews=[],
    )

    async def sellers(dataset, *args, **kwargs):
        assert dataset == "sellers"
        return {"rows": [catalog]}

    async def read(route, params, **opts):
        assert opts["cursor_v2"] and params["sid"] == 101
        rows = src[route.split("/")[-1]]
        if isinstance(rows, Exception):
            raise rows
        if "report_date" in params:
            rows = [dict(row, report_date=params["report_date"]) for row in rows]
        return {"code": 0, "total": len(rows), "data": rows}

    async def generate(provider, prompt):
        fake.prompts.append(prompt)
        return json.dumps({"summary": "分析完成", "proposals": [plan]})

    async def review(intent):
        fake.reviews.append(intent)
        return {"approved": True, "reviews": [{"approve": True, "risk_score": 0.1} for _ in range(3)]}

    async def write(route, body, **opts):
        assert opts["allow_write"] and route.endswith("putSpTarget")
        fake.writes.append(body)
        return (
            fake.reply
            if fake.reply is not None
            else {
                "code": 1,
                "success": True,
                "request_id": "example",
                "data": {"apiResult": [{"targetId": 70, "code": "SUCCESS"}]},
            }
        )

    async def quiet(*args):
        pass

    monkeypatch.setattr(data, "fetch_dataset", sellers)
    monkeypatch.setattr(gw, "call_openapi_read", read)
    monkeypatch.setattr(gw, "call_openapi", write)
    monkeypatch.setattr(auto, "_notify_run", quiet)
    monkeypatch.setattr(lingxing_ai, "_review_generate", generate)
    monkeypatch.setattr(op, "review_intent", review)
    monkeypatch.setattr(op, "send_alert", quiet)

    def signed(uid):
        client = TestClient(main.app, base_url=origin, headers={"origin": origin})
        client.cookies.set(settings.session_cookie_name, sso_cookie(monkeypatch, tmp_path, uid, host=uid == 3))
        return client

    fake.personal = signed(1)
    fake.host = signed(3)
    return fake


def analyze(store):
    run = asyncio.run(auto.run_once())
    assert run["status"] == "done", run["error"]
    path = "/api/automation/runs/lx:" + run["id"]
    assert store.personal.get(path).status_code == 403
    response = store.host.get(path)
    assert response.status_code == 200, response.text
    return run, response.json()["report"], path


def prepare(store):
    run, report, url = analyze(store)
    assert run["metrics"][0]["family"]["profit"] == -17.51
    assert "example-seller" not in store.prompts[0]
    assert report["tables"][0]["rows"][0][2:5] == ["1", "1", "1"]
    act = {"item_id": report["items"][0]["id"], "index": 0}
    assert store.personal.post(url + "/act", json=act).status_code == 403
    res = store.host.post(url + "/act", json=act)
    assert res.status_code == 200, res.text
    tid = res.json()["link"].split("focus=")[1]
    assert store.host.post(url + "/act", json=act).status_code == 400
    assert len(op.list_tickets()) == len(store.reviews) == 1
    assert op.get_ticket(tid)["status"] == "awaiting_human"
    assert not store.writes
    return tid, f"/api/lingxing/operate/tickets/{tid}/confirm"


def test_host_approval_receipt_and_profit_review(store):
    keys = {
        "lingxing_operate_require_human": True,
        "lingxing_scope_stores": "101",
        "lingxing_target_acos_override": 0.25,
        "lingxing_fast_lane_enabled": False,
        "lingxing_opt_exclude_recent_days": 7,
        "lingxing_auto_report_days": 1,
    }
    assert store.personal.patch("/api/settings", json={"settings": keys}).status_code == 403
    assert store.host.patch("/api/settings", json={"settings": keys}).status_code == 200
    assert all(hub_settings.get(k) == v for k, v in keys.items())
    tid, path = prepare(store)
    assert store.host.post(path, json={"dry_run": True}).status_code == 200
    assert store.host.post(path, json={}).status_code == 400
    assert not store.writes
    op.enable_operate(30)
    assert store.personal.post(path, json={}).status_code == 403
    with pytest.raises(gw.LingXingError, match="主机管理员"):
        asyncio.run(op.confirm_ticket(tid, "agent"))
    batch = store.host.post("/api/lingxing/operate/tickets/batch", json={"action": "confirm", "ids": [tid]})
    assert batch.status_code == 200, batch.text
    assert batch.json()["done"] == 0 and "逐项" in batch.json()["results"][0]["error"]
    assert op.get_ticket(tid)["status"] == "awaiting_human"
    assert not store.writes
    response = store.host.post(path, json={"dry_run": False})
    assert response.status_code == 200, response.text
    assert op.get_ticket(tid)["status"] == "executed"
    assert store.host.post(path, json={}).status_code == 400
    assert store.writes == [{"sid": 101, "targetingClauses": [{"targetId": 70, "bid": 0.85, "isBaseValue": 0}]}]
    now = datetime.now(timezone.utc)
    check = profit.followups({101: store.shop}, now, 7)[0]
    assert "after" not in check
    warehouse.replace_day(101, check["start"], "USD", [product("EXAMPLE001", "EXAMPLE000", 6.05)])
    assert profit.followups({101: store.shop}, now + timedelta(days=10), 7)[0]["after"]["profit"] == 6.05


@pytest.mark.parametrize("change", ["bid", "asin", "owner", "policy", "revised", "timeout"])
def test_changes_or_unknown_receipts_stop_execution(store, change):
    tid, path = prepare(store)
    if change == "bid":
        store.src["spTargets"][0]["bid"] = 1.1
    elif change == "asin":
        store.src["spProductAds"][0]["asin"] = "EXAMPLE002"
    elif change == "revised":
        store.products[0]["predict_gross_profit"] = 10
        warehouse.replace_day(101, store.day.isoformat(), "USD", store.products)
    elif change == "owner":
        store.catalog["seller_id"] = "replacement"
    elif change == "policy":
        hub_settings.save({"lingxing_target_acos_override": 0.15})
    else:
        store.reply = {"request_id": "unverified"}
    op.enable_operate(30)
    assert store.host.post(path, json={"dry_run": False}).status_code == 400
    assert store.host.post(path, json={"dry_run": False}).status_code == 400
    assert len(store.writes) == int(change == "timeout")
    assert op.get_ticket(tid)["status"] == ("pending_verification" if change == "timeout" else "guardrail_blocked")


@pytest.mark.parametrize("gap", ["day", "currency", "family", "sales", "partial", "positive"])
def test_incomplete_or_ambiguous_evidence_does_not_offer_execution(store, gap):
    if gap == "day":
        warehouse.mark_error(101, store.day.isoformat(), "USD", "缺页")
    elif gap == "currency":
        warehouse.replace_day(101, store.day.isoformat(), "CAD", store.products)
    elif gap == "family":
        store.src["spProductAds"].append(dict(store.src["spProductAds"][0], ad_id=13, asin="EXAMPLE003"))
    elif gap == "sales":
        store.src["spTargetReports"][0].pop("sales")
    elif gap == "partial":
        store.src["spProductAds"] = gw.LingXingError("缺页")
    else:
        store.products[1]["predict_gross_profit"] = 30
        warehouse.replace_day(101, store.day.isoformat(), "USD", store.products)
    store.plan.update(
        action="decrease_budget", current={"state": "enabled", "daily_budget": 20}, proposed={"daily_budget": 18}
    )
    run, report, _ = analyze(store)
    assert run["proposals"][0]["guardrail_flag"]
    assert report["items"][0]["actions"] == []
    assert not store.writes


@pytest.mark.parametrize(
    ("action", "proposed", "expected"),
    [
        ("decrease_budget", {"daily_budget": 18}, {"budget": {"budgetType": "DAILY", "budget": 18}}),
        ("pause", {"state": "paused"}, {"state": "paused"}),
    ],
)
def test_only_one_campaign_field_can_change(store, action, proposed, expected):
    put_history(store, [-15.0] * 14)
    store.src["spTargetReports"] = []
    store.plan.update(action=action, current={"state": "enabled", "daily_budget": 20}, proposed=proposed)
    _, report, _ = analyze(store)
    intent = report["items"][0]["actions"][0]["intent"]
    assert op.build_body(intent) == {"sid": 101, "campaigns": [{"campaignId": 10, "isBaseValue": 0, **expected}]}
    assert not store.writes


def test_no_overreach_or_model_repricing(store):
    store.plan["proposed"]["bid"] = 0.01
    run, report, _ = analyze(store)
    assert not run["proposals"] and not any(i["actions"] for i in report["items"])
    assert {i["group"] for i in report["items"]} == {"商品盈利"}
    assert not store.writes


def test_candidate_limit_is_not_scan_limit(store):
    store.src["spCampaigns"].append(dict(store.src["spCampaigns"][0], campaign_id=11))
    store.src["spCampaignReports"].append(dict(store.src["spCampaignReports"][0], campaign_id=11, cost=500))
    hub_settings.save({"lingxing_auto_max_campaigns": 1})
    run, _, _ = analyze(store)
    assert run["scope"]["stores"][0]["scanned"] == 2
    assert run["scope"]["eligible"] == 2
    assert [m["campaign_id"] for m in run["metrics"]] == ["10"]


def test_ad_currency_is_not_the_converted_profit_currency(store):
    hub_settings.save({"bi_currency": "CNY"})
    warehouse.replace_day(101, store.day.isoformat(), "CNY", store.products)
    _, report, _ = analyze(store)
    facts = {v["label"]: v["value"] for v in report["items"][0]["facts"]}
    assert facts["父体预估毛利"] == "-17.51 CNY" and facts["广告费"] == "20.00 USD"
    assert report["tables"][1]["rows"][0][2] == "CNY"
    assert not store.writes


def test_correct_missing_write_scope_without_losing_the_suggestion(store):
    hub_settings.save({"lingxing_scope_stores": ""})
    _, report, url = analyze(store)
    act = {"item_id": report["items"][0]["id"], "index": 0}
    denied = store.host.post(url + "/act", json=act)
    assert denied.status_code == 400 and "白名单" in denied.text
    assert not op.list_tickets() and not store.reviews and not store.writes
    hub_settings.save({"lingxing_scope_stores": "101"})
    assert store.host.post(url + "/act", json=act).status_code == 200
    assert len(op.list_tickets()) == 1 and not store.writes


def test_rejection_and_duplicate_click_cannot_send(store):
    tid, path = prepare(store)
    result = store.host.post(path.replace("/confirm", "/reject"), json={})
    assert result.status_code == 200
    ticket = op.get_ticket(tid)
    assert ticket["status"] == "rejected"
    with pytest.raises(gw.LingXingError, match="已建单"):
        asyncio.run(op.create_ticket(ticket["intent"], source=ticket["source"]))
    op.enable_operate(30)
    assert store.host.post(path, json={"dry_run": False}).status_code == 400
    assert not store.writes


def test_unknown_store_filter_does_not_expand_to_all(store):
    hub_settings.save({"lingxing_auto_stores": "typo"})
    run = asyncio.run(auto.run_once())
    assert run["status"] == "failed" and not store.prompts and not store.writes


def put_history(store, earnings):
    for offset, value in enumerate(earnings):
        items = [product("EXAMPLE001", "EXAMPLE000", value), product("EXAMPLE002", "EXAMPLE000", 0)]
        warehouse.replace_day(101, (store.day - timedelta(days=offset)).isoformat(), "USD", items)


def test_current_gap_is_not_reported_as_no_issues(store):
    hub_settings.save({"lingxing_auto_report_days": 7, "lingxing_target_acos_override": 0})
    run, report, _ = analyze(store)
    assert "未齐" in run["scope"]["stores"][0]["gap"]
    assert report["verdict"] == "nodata" and not store.prompts and not store.writes


def test_diagnostics_without_target_produces_no_orders_or_ai_requests(store):
    hub_settings.save({"lingxing_auto_report_days": 7, "lingxing_target_acos_override": 0})
    put_history(store, [-5] * 30)
    store.src.clear()  # 无目标时只读经营分析，不取 SP 配置和报表
    run, report, _ = analyze(store)
    card = run["scope"]["stores"][0]
    r = card["risks"][0]
    assert r["pnl"] == {"7": -35, "14": -70, "30": -150}
    assert r["weekly_downside"] == 35 and r["tier"] == "优先复核"
    assert report["verdict"] == "act" and report["items"][0]["actions"] == []
    assert report["tables"][0]["rows"][0][2] == "未扫描"
    assert not run["proposals"] and not store.prompts and not store.writes and not op.list_tickets()


def test_recovered_family_stays_on_watch_without_todo_or_budget(store):
    hub_settings.save({"lingxing_auto_report_days": 7, "lingxing_target_acos_override": 0})
    put_history(store, [1] * 7 + [-3] * 21 + [1, 1])
    # 同日及归因等待期的变动不得进入观察窗。
    warehouse.replace_day(101, (store.day + timedelta(days=1)).isoformat(), "USD", [product("EXAMPLE001", "EXAMPLE000", -999)])
    run, report, _ = analyze(store)
    r = run["scope"]["stores"][0]["risks"][0]
    assert r["tier"] == "反复跟踪" and r["weeks"] == [7, -21, -21, -21]
    assert r["weekly_downside"] == 15.75 and r["pnl"]["30"] == -54
    assert not report["items"] and "另跟踪 1" in report["headline"]
    assert any(t["title"].startswith("反复跟踪") for t in report["tables"])
    assert not store.prompts and not op.list_tickets()


def test_incomplete_or_changed_history_not_filled(store):
    hub_settings.save({"lingxing_auto_report_days": 7, "lingxing_target_acos_override": 0})
    put_history(store, [-2] * 14)
    warehouse.replace_day(101, (store.day - timedelta(days=9)).isoformat(), "USD", [product("EXAMPLE001", "EXAMPLE004", -10)])
    run, _, _ = analyze(store)
    card = run["scope"]["stores"][0]
    r = card["risks"][0]
    assert r["pnl"] == {"7": -14, "14": None, "30": None}
    assert r["tier"] == "当周亏损" and r["valid"] == 1
    assert card["history_gaps"]


@pytest.mark.parametrize("case", ["short", "zero", "conflict", "keyword", "keyword_gap"])
def test_campaign_level_changes_need_corroboration(store, case):
    if case != "short":
        put_history(store, [-5] * 7 + ([10] if case == "conflict" else [-5]) * 7)
    if case == "zero":
        store.src["spCampaignReports"][0].update(orders=0, sales=0)
    if case.startswith("keyword"):
        store.src["spCampaigns"][0].update(targeting_type="manual")
        sample = store.src["spTargetReports"][0]
        store.src["spKeywordReports"] = [dict(sample, keyword_id=99, keyword_text="sample")]
        if case == "keyword_gap":
            store.src["spKeywordReports"] = gw.LingXingError("缺页")
    store.src["spTargetReports"] = []
    store.plan.update(action="pause", current={"state": "enabled", "daily_budget": 20}, proposed={"state": "paused"})
    run, report, _ = analyze(store)
    assert run["proposals"][0]["guardrail_flag"] and not report["items"][0]["actions"]
    if case == "keyword":
        assert run["metrics"][0]["keyword_review"]["keyword"] == "99"
        assert any(t["title"] == "手动投放关键词复核" for t in report["tables"])
    assert not store.writes


def test_parent_override_requires_exact_shop_and_parent_and_confirm_rechecks_it(store):
    patch = {"settings": {"lingxing_parent_acos": "101 EXAMPLE000 18.5\n102 EXAMPLE000 25"}}
    assert store.personal.patch("/api/settings", json=patch).status_code == 403
    assert store.host.patch("/api/settings", json=patch).status_code == 200
    hub_settings.save({"lingxing_target_acos_override": 0})
    tid, path = prepare(store)
    basis = op.get_ticket(tid)["intent"]["specialist"]
    assert basis["target_acos"] == .185 and basis["target_source"] == "父体"
    hub_settings.save({"lingxing_parent_acos": "102 EXAMPLE000 25"})
    op.enable_operate(30)
    assert store.host.post(path, json={}).status_code == 400 and not store.writes
    store.prompts.clear()
    run, _, _ = analyze(store)
    assert not run["metrics"] and not store.prompts


@pytest.mark.parametrize("text", ["101 EXAMPLE000 20\n101 EXAMPLE000 21", "101 EXAMPLE 21",
                                  "101 EXAMPLE000 0", "101 EXAMPLE000 NaN", "001 EXAMPLE000 22"])
def test_reject_invalid_parent_targets(store, text):
    res = store.host.patch("/api/settings", json={"settings": {"lingxing_parent_acos": text}})
    assert res.status_code == 400 and not hub_settings.get("lingxing_parent_acos")


def test_revised_history_requires_new_analysis(store):
    put_history(store, [-17.51] + [-5] * 29)
    _, path = prepare(store)
    warehouse.replace_day(101, (store.day - timedelta(days=20)).isoformat(), "USD", store.products)
    op.enable_operate(30)
    assert store.host.post(path, json={}).status_code == 400
    assert not store.writes


def test_no_target_does_not_require_ai_but_keeps_connection_check():
    from app.services.automation import _missing_connections
    step = {"id": "lx_advisory", "requires": ["ai", "lingxing"]}
    assert _missing_connections(step, {"ai": "off", "lingxing": "off"}, {}) == ["lingxing"]
    assert _missing_connections(step, {"ai": "off"}, {"lingxing_parent_acos": "101 EXAMPLE000 21"}) == ["ai"]


def test_only_approved_tickets_can_be_used_for_outcomes(store):
    tid, path = prepare(store)
    assert store.host.post(path.replace("/confirm", "/reject"), json={}).status_code == 200
    stores = {101: store.shop}
    rows = profit.decision_history(stores)
    assert len(rows) == 1 and rows[0][3:5] == [tid, "已驳回"]
    assert profit.decision_history({101: dict(store.shop, seller_id="different")}) == []
    assert profit.followups(stores, datetime.now(timezone.utc), 7) == []


def test_product_trial_reads_sp_with_exact_goal_and_does_not_propose_or_notify(store, monkeypatch):
    async def reject(*args):
        pytest.fail("试用时不发送通知")
    monkeypatch.setattr(auto, "_notify_run", reject)
    config = {"lingxing_profit_trial": True, "lingxing_profit_floor": .1,
              "lingxing_parent_acos": "101 EXAMPLE000 17.5"}
    assert store.personal.patch("/api/settings", json={"settings": config}).status_code == 403
    assert store.host.patch("/api/settings", json={"settings": config}).status_code == 200
    for key in ("spTargets", "spTargetReports"):
        store.src.pop(key)
    run, rep, _ = analyze(store)
    card = run["scope"]["stores"][0]
    parent = card["portfolio"]["parents"]["EXAMPLE000"]
    assert parent["target"] == .175 and parent["sp"] == {"count": 1, "spend": 20, "sales": 10}
    assert rep["tables"][0]["rows"][0][2:5] == ["1", "1", "1"]
    row = next(t for t in rep["tables"] if t["title"] == "父体盈利与目标")["rows"][0]
    assert row[8:10] == ["父体 17.50%", "200.00%"]
    assert not run["metrics"] and not run["proposals"] and not store.prompts and not store.writes
    assert not op.list_tickets() and all(not i["actions"] for i in rep["items"])
    assert all(len(i["facts"]) == 8 for i in rep["items"])


@pytest.mark.parametrize("key,value", [
    ("lingxing_profit_floor", -0.1), ("lingxing_profit_floor", 1.01), ("lingxing_profit_floor", "10"),
    ("lingxing_profit_floor", True), ("lingxing_profit_trial", "false"), ("lingxing_profit_trial", 1),
])
def test_trial_invalid_settings_rejected_atomically(store, key, value):
    patch = {"lingxing_profit_trial": True, "lingxing_profit_floor": .12, key: value}
    res = store.host.patch("/api/settings", json={"settings": patch})
    assert res.status_code == 400
    assert not hub_settings.get("lingxing_profit_trial") and not hub_settings.get("lingxing_profit_floor")


def test_trial_historical_actions_held_preview_and_rejection_available(store):
    _, rep, url = analyze(store)
    payload = {"item_id": rep["items"][0]["id"], "index": 0}
    hub_settings.save({"lingxing_profit_trial": True})
    assert store.host.post(url + "/act", json=payload).status_code == 400
    assert not op.list_tickets()
    hub_settings.save({"lingxing_profit_trial": False})
    tid, path = prepare(store)
    hub_settings.save({"lingxing_profit_trial": True})
    op.enable_operate(30)
    assert store.host.post(path, json={"dry_run": True}).status_code == 200
    assert store.host.post(path, json={}).status_code == 400
    assert op.get_ticket(tid)["status"] == "awaiting_human" and not store.writes
    assert store.host.post(path.replace("/confirm", "/reject"), json={}).status_code == 200


@pytest.mark.parametrize("value,other,title", [
    (-40, 25, "先核退款与成本"), (-5, 10, "核对变体引流"), (-5, -1, "复核低效投放"), (-5, 5, "核对盈亏边界"),
])
def test_product_loss_paths_and_action_boundary(store, value, other, title):
    for r, amount in zip(store.products, (value, other)):
        r["predict_gross_profit"] = amount
    warehouse.replace_day(101, str(store.day), "USD", store.products)
    run, rep, _ = analyze(store)
    assert any(title in i["title"] and not i["actions"] for i in rep["items"])
    assert bool([i for i in rep["items"] if i["actions"]]) == (title == "复核低效投放")
    assert not store.writes


def test_variant_profit_cannot_shift_unnoticed_at_constant_parent_total(store):
    tid, path = prepare(store)
    store.products[0]["predict_gross_profit"] -= 30
    store.products[1]["predict_gross_profit"] += 30
    warehouse.replace_day(101, str(store.day), "USD", store.products)
    op.enable_operate(30)
    assert store.host.post(path, json={}).status_code == 400
    assert op.get_ticket(tid)["status"] == "guardrail_blocked" and not store.writes


def test_restatement_flag_uses_same_owner_and_prior_dates_not_organic_change(store):
    put_history(store, [10, 5])
    first, _, prior_path = analyze(store)
    put_history(store, [-5, 5])
    run, rep, _ = analyze(store)
    rev = run["scope"]["stores"][0]["portfolio"]["changes"]["EXAMPLE000"]
    assert rev["before"] == 10 and rev["after"] == -5 and rev["run"] == first["id"]
    assert any(i["group"] == "数据复核" for i in rep["items"])
    assert not any(i["actions"] for i in rep["items"])
    assert not any(i["group"] == "数据复核" for i in store.host.get(prior_path).json()["report"]["items"])
    store.catalog["seller_id"] = "new-owner"
    put_history(store, [20, 5])
    run, rep, _ = analyze(store)
    assert not any(i["group"] == "数据复核" for i in rep["items"])


def test_unsupported_ads_and_missing_sp_keep_bi_in_trial(store):
    hub_settings.save({"lingxing_profit_trial": True})
    store.src["spCampaignReports"] = gw.LingXingError("missing")
    run, rep, _ = analyze(store)
    assert run["scope"]["stores"][0].get("gap") and rep["items"][0]["group"] == "商品盈利"
    store.catalog["has_ads_setting"] = 0
    store.src.clear()
    run, rep, _ = analyze(store)
    assert run["scope"]["stores"][0]["sp_scanned"] is False
    assert rep["items"][0]["group"] == "商品盈利" and not store.prompts and not store.writes


def test_inventory_returns_growth_margin_and_detail_evidence(store):
    hub_settings.save({"lingxing_profit_trial": True, "lingxing_target_acos_override": 0,
                       "lingxing_auto_report_days": 7, "lingxing_profit_floor": .1})
    for offset in range(30):
        now = offset < 7
        rows = []
        for n in range(1, 7):
            name = f"EXAMPLE{n:03d}"
            one = dict(product(name, name, 1 if n == 5 else 40 if now else 20),
                       amount=200 if now else 150, volume=4 if now else 2, spend=0,
                       afn_fulfillable_quantity=100)
            if n == 2:
                one.update(return_count=1 if now else 0, return_goods_count=2 if now else 1)
            if n == 3:
                one.update(afn_fulfillable_quantity=0)
            if n in (4, 6):
                one.update(volume=0, amount=0, predict_gross_profit=0)
                if n == 6 and offset == 16:
                    one["afn_fulfillable_quantity"] = None
            rows.append(one)
        warehouse.replace_day(101, str(store.day - timedelta(days=offset)), "USD", rows)
    run, rep, _ = analyze(store)
    groups = {i["facts"][1]["value"]: i["group"] for i in rep["items"]}
    assert any(i["facts"][2]["value"] == "父体汇总" and "毛利率低于下限" in i["title"] for i in rep["items"])
    assert groups == {"EXAMPLE001": "商品增长", "EXAMPLE002": "质量与售后", "EXAMPLE003": "库存与资金",
                      "EXAMPLE004": "库存与资金", "EXAMPLE005": "商品盈利"}
    assert not any(i["actions"] for i in rep["items"])
    quality = next(i for i in rep["items"] if i["group"] == "质量与售后")
    assert [f["value"] for f in quality["facts"][-3:]] == ["0.00 → 7.00", "7.00 → 14.00", "14.00 → 28.00"]
    card = run["scope"]["stores"][0]
    assert card["portfolio"]["idle"] == ["EXAMPLE004"]
    # 两站期末同数，只保留明细，不认定为两份滞销库存。
    run["scope"]["stores"].append(dict(card, sid=102, name="Second"))
    second = profit.report(run, {})
    assert not any("未动销" in i["title"] for i in second["items"])
    table = next(t for t in second["tables"] if t["title"] == "商品经营明细")
    assert any("跨站可售数相同" in row[-1] for row in table["rows"])


@pytest.mark.parametrize("stock,floor,blocked", [
    (None, .01, True), (0, .01, True), (1, .01, True), (50, .2, True), (50, .05, False),
])
def test_profitable_family_only_expands_when_variants_and_floor_allow(store, stock, floor, blocked):
    hub_settings.save({"lingxing_profit_floor": floor})
    for offset in range(14):
        rows = [dict(r, predict_gross_profit=12, afn_fulfillable_quantity=stock if k == 0 else 50)
                for k, r in enumerate(store.products)]
        warehouse.replace_day(101, str(store.day - timedelta(days=offset)), "USD", rows)
    store.src["spCampaignReports"][0].update(sales=200)
    store.plan.update(action="increase_budget", proposed={"daily_budget": 22},
                      current={"state": "enabled", "daily_budget": 20})
    run, rep, _ = analyze(store)
    assert bool(run["proposals"][0]["guardrail_flag"]) == blocked
    assert any(i["actions"] for i in rep["items"]) != blocked
    assert not store.writes


def test_different_prior_members_do_not_produce_growth_or_after_sales(store):
    hub_settings.save({"lingxing_profit_trial": True, "lingxing_target_acos_override": 0, "lingxing_auto_report_days": 7})
    for offset in range(14):
        rows = [dict(product("EXAMPLE001", "EXAMPLE000", 1), afn_fulfillable_quantity=50,
                     return_count=1 if offset < 7 else 0)]
        if offset < 7:
            rows.append(product("EXAMPLE002", "EXAMPLE000", 1))
        warehouse.replace_day(101, str(store.day - timedelta(days=offset)), "USD", rows)
    run, rep, _ = analyze(store)
    parent = run["scope"]["stores"][0]["portfolio"]["parents"]["EXAMPLE000"]
    assert parent["old"] is None and not rep["items"]
    assert next(t for t in rep["tables"] if t["title"] == "相邻等长期间")["rows"][0][3] == "0 / 1"


def test_mixed_campaign_does_not_affect_trial_acos(store):
    hub_settings.save({"lingxing_profit_trial": True})
    store.products[1]["parent_asin"] = "EXAMPLE009"
    warehouse.replace_day(101, str(store.day), "USD", store.products)
    store.src["spProductAds"].append(dict(store.src["spProductAds"][0], ad_id=13, asin="EXAMPLE002"))
    run, rep, _ = analyze(store)
    card = run["scope"]["stores"][0]
    assert card["active"] == 1 and card["mapped"] == 0
    assert all("sp" not in p for p in card["portfolio"]["parents"].values())
    assert "待核实" in rep["headline"] and not store.prompts and not store.writes


def test_deployed_trial_stops_scheduling_and_keeps_read_only(store):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    stop = int((now + timedelta(days=30)).timestamp())
    cfg = {"lingxing_profit_trial": True, "lingxing_profit_trial_until": stop}
    assert auto.schedule_open(cfg, now)
    assert not auto.schedule_open(cfg, now + timedelta(days=30))
    assert not auto.schedule_open(dict(cfg, lingxing_profit_trial=False), now)
    assert not auto.schedule_open(dict(cfg, lingxing_profit_trial_until="broken"), now)
    assert store.host.patch("/api/settings", json={"settings": cfg}).status_code == 400
    hub_settings.save(dict(cfg, lingxing_auto_enabled=True))
    change = {"settings": {"lingxing_profit_trial": False}}
    assert store.host.patch("/api/settings", json=change).status_code == 400
    assert hub_settings.get("lingxing_profit_trial") is True
    hub_settings.save(dict(cfg, lingxing_profit_trial_until=int(now.timestamp()) - 1))
    assert asyncio.run(auto.run_once("scheduled"))["status"] == "skipped"
    assert not auto.list_runs() and hub_settings.get("lingxing_profit_trial")
    run, rep, _ = analyze(store)
    assert run["scope"]["trial"] and not store.prompts and not store.writes
    assert store.host.patch("/api/settings", json=change).status_code == 200
    assert not hub_settings.get("lingxing_auto_enabled") and not hub_settings.get("lingxing_profit_trial_until")
