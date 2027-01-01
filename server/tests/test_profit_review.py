"""真实鉴权和报告库，隔离回访记录；仅替换待评的报告排版。"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.core import hub_settings
from app.services import automation_steps as steps
from app.services import lingxing_automation, lingxing_profit
from app.services.auto_reports import model
from app.services.bi import warehouse
from test_ad_profit_specialist import analyze, store as _store_fixture

store = _store_fixture


@pytest.fixture
def reports(store, monkeypatch, tmp_path):
    monkeypatch.setattr(steps, "_state_path", lambda: tmp_path / "automation_state.json")
    shops = [{"sid": 101, "currency": "CAD"}, {"sid": 102, "currency": "USD"}]

    def render(run, muted):
        items = []
        for item_id, sid, currency in (
            ("first", 101, "USD"), ("next", 101, "USD"), ("other", 102, "CNY"),
            ("unknown", 101, ""), ("foreign", 103, "USD"), ("yen", 102, "JPY"),
        ):
            items.append(model.item(item_id, "复核 " + item_id, group="商品盈利",
                                    facts=[("店铺 SID", sid), ("毛利币种", currency),
                                           ("父 ASIN", "EXAMPLE000"), ("观察期", "近 7 天")]))
        items.append(model.item("other-group", "普通事项", group="普通报告"))
        return model.finish(model.report("act", "复核商品", items=items), None, muted)

    monkeypatch.setattr(lingxing_profit, "report", render)

    def create(run_id="a", ago=0, status="done", specialist=True):
        at = (datetime.now(timezone.utc) - timedelta(days=ago)).isoformat()
        lingxing_automation._save_run({
            "id": run_id, "started_at": at, "finished_at": at, "trigger": "manual", "status": status,
            "scope": {"specialist": specialist, "stores": shops},
        })
        return f"/api/automation/runs/lx:{run_id}/profit-review"

    return create


BODY = {"item_id": "first", "revision": 0, "verdict": "correct", "net_minutes": 10, "note": "核对退款明细和纠正凭证"}
PROOF = {"kind": "profit", "amount": "0.10", "evidence": "TEST-001", "verified": True}


def test_trial_original_product_and_profit_currency(store, tmp_path, monkeypatch):
    monkeypatch.setattr(steps, "_state_path", lambda: tmp_path / "automation_state.json")
    hub_settings.save({"bi_currency": "CNY", "lingxing_profit_trial": True})
    warehouse.replace_day(101, store.day.isoformat(), "CNY", store.products)
    run, report, path = analyze(store)
    assert run["scope"]["trial"] is True and run["scope"]["stores"][0]["currency"] == "USD"
    assert report["profit_review"] is True
    item = next(it for it in report["items"] if it["group"] == "商品盈利")
    url = path + "/profit-review"
    form = dict(BODY, item_id=item["id"], benefit=PROOF)
    assert store.host.post(url, json=form).status_code == 200
    hub_settings.save({"bi_currency": "USD"})
    saved = store.host.get(url).json()
    assert saved["reviews"][0]["parent"] == "EXAMPLE000"
    assert saved["reviews"][0]["period"] == f"{store.day} 至 {store.day}"
    assert saved["benefits"] == [{"sid": "101", "currency": "CNY", "amount": "0.10", "kind": "profit"}]
    steps._update(lambda d: d.update(muted={"lx_advisory": {item["id"]: "hidden"}}))
    history = store.host.get(url, params={"history_page": 1}).json()
    assert history["history"] == saved["reviews"] and not history["has_more"]
    assert store.personal.get(url, params={"history_page": 1}).status_code == 403
    assert not store.writes and not store.prompts


def test_real_host_only_and_binding(store, reports):
    path = reports()
    assert store.personal.get(path).status_code == 403
    assert store.personal.post(path, json=BODY).status_code == 403
    assert store.host.get(reports("failed", status="failed")).status_code == 404
    assert store.host.get(reports("legacy", specialist=False)).status_code == 404
    assert store.host.get(path.replace("lx:", "task:")).status_code == 404
    assert store.host.get(path.replace("lx:a", "lx:nope")).status_code == 404
    for key in ("sid", "currency", "day", "run_id", "actor"):
        assert store.host.post(path, json={**BODY, key: "forged"}).status_code == 422
    for item_id in ("fake", "foreign", "other-group"):
        assert store.host.post(path, json=dict(BODY, item_id=item_id)).status_code == 404
    steps._update(lambda d: d.update(muted={"lx_advisory": {"first": "hidden"}}))
    assert store.host.post(path, json=BODY).status_code == 404
    assert not store.host.get(path).json()["reviews"]
    assert not store.writes and not store.prompts


def test_replace_feedback_without_double_counting(store, reports):
    path = reports()
    steps._update(lambda d: d.update(modes={"existing": "trial"}))
    response = store.host.post(path, json=dict(BODY, benefit=PROOF))
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["correct"] == saved["minutes_count"] == 1
    assert saved["benefits"] == [{"sid": "101", "currency": "USD", "amount": "0.10", "kind": "profit"}]
    assert saved["reviews"][0]["parent"] == "EXAMPLE000" and "actor" not in saved["reviews"][0]
    state = json.loads(steps._state_path().read_text())
    assert state["profit_reviews"]["lx:a/first"]["actor"] == "tradeos:3"
    assert state["modes"] == {"existing": "trial"}
    assert store.host.post(path, json=BODY).status_code == 400  # 并发页面旧版本
    changed = dict(BODY, revision=1, verdict="wrong", note="促销退款归因未结束", net_minutes=-7)
    assert store.host.post(path, json=changed).status_code == 200
    review = store.host.get(path).json()
    assert review["wrong"] == 1 and review["correct"] == review["pending"] == 0
    assert review["net_minutes"] == -7 and not review["benefits"]
    assert review["lessons"][0]["note"] == changed["note"]
    assert len(review["reviews"]) == 1 and review["reviews"][0]["revision"] == 2
    assert not store.personal.get(path).is_success


def test_rolling_30_days_proof_and_currency_boundaries(store, reports):
    path = reports()
    assert store.host.post(reports("old", ago=30), json=BODY).status_code == 200
    assert store.host.post(reports("start", ago=29), json=dict(BODY, benefit=PROOF)).status_code == 200
    dup = dict(PROOF, evidence="Ｔｅｓｔ 001", kind="avoided_loss")
    assert store.host.post(path, json=dict(BODY, benefit=dup)).status_code == 400
    assert store.host.post(path, json=dict(BODY, benefit=dict(PROOF, amount="0.2", evidence="A202"))).is_success
    assert store.host.post(path, json=dict(BODY, item_id="other", benefit=dup)).is_success
    pending = dict(BODY, item_id="next", net_minutes=None, verdict="pending")
    res = store.host.post(path, json=pending).json()
    assert res["correct"] == 3 and res["pending"] == 1 and res["net_minutes"] == 30
    assert len(res["reviews"]) == 3 and res["minutes_count"] == 3
    history = store.host.get(path, params={"history_page": 1}).json()
    assert res["history_count"] == len(history["history"]) == 5
    assert {r["run_id"] for r in history["history"]} == {"lx:old", "lx:start", "lx:a"}
    assert not store.host.get(path, params={"history_page": 2}).json()["history"]
    assert res["benefits"] == [
        {"sid": "101", "currency": "USD", "kind": "profit", "amount": "0.30"},
        {"sid": "102", "currency": "CNY", "kind": "avoided_loss", "amount": "0.10"},
    ]


def test_invalid_feedback_cannot_change_totals(store, reports):
    path = reports()
    for patch in (
        {"net_minutes": True}, {"net_minutes": "7"}, {"net_minutes": 1441}, {"verdict": "fake"},
        {"item_id": "unknown"}, {"item_id": "yen"}, {"verdict": "pending"}, {"verdict": "wrong"},
        {"note": "  "}, {"benefit": dict(PROOF, verified=False)}, {"benefit": dict(PROOF, evidence="  ")},
        *({"benefit": dict(PROOF, amount=bad)} for bad in ("0", "-1", "1.001", "NaN", "1e3", 1.3)),
    ):
        res = store.host.post(path, json={**BODY, "benefit": PROOF, **patch})
        assert res.status_code in (400, 422), (patch, res.text)
    assert not store.host.get(path).json()["reviews"]
    steps._state_path().write_text("{")
    assert store.host.post(path, json=BODY).status_code == 400
    assert steps._state_path().read_text() == "{"
