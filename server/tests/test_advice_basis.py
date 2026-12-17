"""SP 建议的隔离验收。只使用合成响应，不创建工单。"""
import asyncio
from datetime import datetime, timezone

import pytest

from app.services import ads_board_service as board
from app.services import lingxing_advice as advice
from app.services import lingxing_automation as ai
from app.services import lingxing_data as data
from app.services import lingxing_optimizer as opt
from app.services import lingxing_service as gw


def perform(coro):
    return asyncio.run(coro)


def metrics(**overrides):
    return {**dict(profile_id=2, campaign_id=10, cost=20, orders=0, sales=0,
                   impressions=200, clicks=15), **overrides}


def term(group=80, **values):
    return metrics(query="demo", ad_group_id=group, target_id=50, **values)


def keyword(**values):
    return metrics(keyword_id=50, ad_group_id=80, keyword_text="demo", **values)


@pytest.fixture
def sample(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 17, 3, tzinfo=timezone.utc).astimezone(tz)

    cfg = dict(lingxing_opt_window_days=1, lingxing_bid_step_pct=15, lingxing_max_change_pct=20,
               lingxing_opt_exclude_recent_days=3, lingxing_target_acos_override=.25)
    sources = dict(spCampaignReports=[metrics(sales=120, orders=4)],
                   spCampaigns=[dict(campaign_id=10, profile_id=2, name="demo", daily_budget=20,
                                     state="enabled", serving_status="CAMPAIGN_OUT_OF_BUDGET")],
                   spKeywords=[dict(keyword_id=50, campaign_id=10, profile_id=2, ad_group_id=80,
                                    bid=1, state="enabled")],
                   queryWordReports=[term(), term(81, sales=5, orders=1)],
                   spKeywordReports=[keyword(sales=12, orders=1)])
    calls = []

    async def read(route, params, **options):
        assert options["cursor_v2"] and params["sid"] == 101
        name = route.split("/")[-1]
        if name == "queryWordReports":
            assert params["target_type"] == "keyword"
        calls.append((name, params.copy()))
        source = sources[name]
        if isinstance(source, Exception):
            raise source
        if callable(source):
            return source(params)
        rows = [dict(r, report_date=params["report_date"]) if "report_date" in params else r for r in source]
        return dict(code=0, total=len(rows), data=rows)

    async def catalog(key, *args, **kw):
        assert key == "sellers"  # 禁止把任何一批商品利润自动转成广告目标
        return {"rows": [dict(sid=101, name="Demo-US", marketplace_id="ATVPDKIKX0DER",
                              country="美国", has_ads_setting=1)]}

    async def no_changes(sid):
        return set()

    for service in (opt, board, ai, data):
        monkeypatch.setattr(service, "datetime", Clock)
    monkeypatch.setattr(gw, "call_openapi_read", read)
    monkeypatch.setattr(gw, "is_master_enabled", lambda: True)
    monkeypatch.setattr(data, "fetch_dataset", catalog)
    monkeypatch.setattr(data, "_cache_get", lambda *args: None)
    monkeypatch.setattr(data, "_cache_put", lambda *args: "2026-12-17T03:00:00+00:00")
    monkeypatch.setattr(opt, "_recent_touched", no_changes)
    monkeypatch.setattr(opt, "_cfg", lambda: cfg)
    monkeypatch.setattr(board, "_cfg", lambda: cfg)
    return cfg, sources, calls


def test_group_and_bid_positive_control(sample):
    cfg, sources, calls = sample
    result = perform(opt.run_store(101))
    assert result["start_date"] == result["end_date"] == "2026-12-12"
    assert result["excluded_days"] == 3 and not result["gaps"]
    neg, bid, budget = result["candidates"]
    assert neg["payload"]["ad_group_id"] == "80" and neg["metrics"]["clicks"] == 15
    assert neg["payload"]["campaign_id"] == "10" and bid["payload"]["ad_group_id"] == "80"
    assert bid["payload"]["new_value"] == .85 and budget["payload"]["new_value"] == 23
    assert all(c["payload"]["opt"]["target_acos"] == .25 for c in (neg, bid, budget))
    assert perform(opt.run_store(101, patrol_days=4))["candidates"][0]["payload"]["ad_group_id"] == "80"
    sources["queryWordReports"] = [term(clicks=9), term(81, clicks=9)]
    assert not perform(opt.run_store(101, patrol_days=4))["candidates"]


def test_missing_target_does_not_become_a_purchase_decision(sample):
    cfg, sources, calls = sample
    cfg.pop("lingxing_target_acos_override")
    cfg["lingxing_target_acos_factor"] = .7
    result = perform(opt.run_store(101))
    b = perform(board.board(days=4))
    assert result["target_acos"] is b["by_store"][0]["target"]["target_acos"] is None
    assert all(not a["intent"] for a in b["anomalies"])
    assert [c["lever"] for c in result["candidates"]] == ["否词"]
    assert result["candidates"][0]["payload"]["opt"]["target_acos"] is None
    assert not any(name == "spKeywords" for name, _ in calls)
    cfg["lingxing_margin_override"] = .4
    assert perform(opt.run_store(101))["target_acos"] == .28
    assert perform(board.board(days=4))["by_campaign"][0]["target_acos"] == .28
    cfg["lingxing_target_acos_override"] = .25
    assert perform(opt.run_store(101))["breakeven_acos"] is None


@pytest.mark.parametrize("mode", ["complete", "missing", "empty", "repeat", "duplicate", "wrong_total"])
def test_query_cursor_and_order_on_next_page(sample, mode):
    _, sources, calls = sample

    def respond(params):
        cursor = params.get("next_token")
        day = params["report_date"]
        if not cursor:
            assert params["offset"] == 0
            return dict(code=0, data=[dict(term(), report_date=day)], total=3 if mode == "repeat" else 2,
                        next_token="" if mode == "missing" else "one")
        assert cursor == "one" and "offset" not in params
        tail = dict(term(orders=1, sales=8), target_id=51, report_date=day)
        if mode == "duplicate":
            tail["target_id"] = 50
        return dict(code=0, data=[] if mode == "empty" else [tail],
                    total=3 if mode in ("repeat", "wrong_total") else 2, next_token="one")

    sources["queryWordReports"] = respond
    result = perform(opt.run_store(101))
    assert bool(result["gaps"]) == (mode != "complete")
    assert [c["lever"] for c in result["candidates"]] == ["降bid", "加预算"]
    assert sum(name == "queryWordReports" for name, _ in calls) == (1 if mode == "missing" else 2)


@pytest.mark.parametrize("kind,bad", [
    ("queryWordReports", [term(0)]), ("queryWordReports", [term(orders=None)]),
    ("queryWordReports", [term(profile_id=7)]), ("queryWordReports", [term(attribution_complete=False)]),
    ("queryWordReports", gw.LingXingError("示例中断")),
    ("spKeywords", [dict(profile_id=2, campaign_id=10, keyword_id=50, ad_group_id=81, bid=1, state="enabled")]),
    ("spKeywordReports", [keyword(cost=None)]),
    ("spKeywordReports", [keyword(campaign_id=11)]),
    ("spCampaigns", [dict(campaign_id=10, profile_id=7, daily_budget=20, state="enabled")]),
])
def test_independent_evidence_gaps(sample, kind, bad):
    _, sources, _ = sample
    sources[kind] = bad
    result = perform(opt.run_store(101))
    assert result["gaps"]
    levers = {c["lever"] for c in result["candidates"]}
    if kind == "queryWordReports":
        assert levers == {"降bid", "加预算"}
    elif kind == "spCampaigns":
        assert not levers
    else:
        assert levers == {"否词", "加预算"}


def test_maturity_and_real_zero(sample):
    _, sources, _ = sample
    sources["spCampaignReports"] = [metrics()]
    limited = perform(board.board(days=3))
    assert not any(a["intent"] for a in limited["anomalies"])
    assert "归因等待" in limited["by_store"][0]["target"]["note"]
    with pytest.raises(gw.LingXingError, match="等待期"):
        perform(opt.run_store(101, patrol_days=3))
    b = perform(board.board(days=4))
    assert [a["intent"]["new_value"] for a in b["anomalies"] if a["intent"]] == [17]
    sources["spCampaignReports"] = [metrics(orders=1)]
    b = perform(board.board(days=4))
    assert not any(a["intent"] or "零订单" in a["detail"] for a in b["anomalies"])


def test_price_rounding_limits_and_no_inversion(sample):
    cfg, sources, _ = sample
    cfg["lingxing_max_change_pct"] = 10
    assert advice.bounded_price(.05, .01, 15) is None
    assert advice.bounded_price(.19, .01, 15) == .17
    assert advice.bounded_price(.19, 1, 15) == .21
    result = perform(opt.run_store(101))
    assert [c["payload"]["new_value"] for c in result["candidates"] if c.get("current")] == [.9, 22]
    sources["spKeywordReports"] = [keyword(orders=4, sales=120, cost=2)]
    assert next(c for c in perform(opt.run_store(101))["candidates"] if c["lever"] == "加bid")["proposed"]["bid"] == 1.1
    sources["spKeywordReports"] = [keyword(cost=0)]
    assert not any("bid" in c["lever"] for c in perform(opt.run_store(101))["candidates"])


def test_ai_checks_actual_scope_amount_and_direction(sample):
    rows = perform(ai._collect([101], 1, 50, lag=3))
    assert rows[0]["start_date"] == "2026-12-12"
    rows[0]["target_acos"] = .25
    p = dict(sid=101, campaign_id="10", action="increase_budget", proposed={"daily_budget": 22},
             current={"daily_budget": 20, "state": "enabled"}, change_pct=1)
    bad = [dict(p, sid=201), dict(p, campaign_id="11"), dict(p, proposed={"daily_budget": 28}),
           dict(p, proposed={"daily_budget": 18}), dict(p, current={"daily_budget": 10})]
    assert not ai._enforce_guardrails(bad, 15, rows)
    valid = ai._enforce_guardrails([p, p], 15, rows)
    assert len(valid) == 1 and valid[0]["change_pct"] == 10


def test_second_page_keyword_and_validated_ticket(sample):
    from app.services import lingxing_operate
    _, sources, _ = sample

    def report(params):
        row = keyword(orders=2, sales=180, cost=2) if "next_token" in params else keyword()
        if "next_token" not in params:
            row["keyword_id"] = 88
        return dict(code=0, total=2, data=[dict(row, report_date=params["report_date"])], next_token="next")

    sources["spKeywordReports"] = report
    result = perform(opt.run_store(101))
    assert "部分关键词" in result["note"]
    assert not any(c["lever"] in ("加bid", "降bid") for c in result["candidates"])
    neg = next(c for c in result["candidates"] if c["lever"] == "否词")
    body = lingxing_operate.build_body(neg["payload"])
    assert body["negativeKeywords"][0]["adGroupId"] == "80"
    assert body["negativeKeywords"][0]["campaignId"] == "10"


def test_ai_replay_drops_unverified_suggestions_before_display(sample, monkeypatch):
    from app.services import lingxing_ai
    cfg, _, calls = sample
    prompts = []

    async def store_ids():
        return [101]

    async def reply(provider, prompt):
        prompts.append(prompt)
        return """{"summary":"建议放大预算","proposals":[
            {"sid":101,"campaign_id":"10","action":"increase_budget","change_pct":1,
            "current":{"state":"enabled","daily_budget":20},"proposed":{"daily_budget":50}},
            {"sid":101,"campaign_id":"10","action":"increase_budget","change_pct":1,
            "current":{"state":"enabled","daily_budget":20},"proposed":{"daily_budget":22}}]}"""

    async def no_notify(run):
        pass

    monkeypatch.setattr(ai, "_save_run", lambda run: None)
    monkeypatch.setattr(ai, "_resolve_sids", store_ids)
    monkeypatch.setattr(ai, "_notify_run", no_notify)
    monkeypatch.setattr(ai._hs, "load", lambda: cfg)
    monkeypatch.setattr(ai._hs, "get", lambda key: {"lingxing_auto_report_days": 1}.get(key))
    monkeypatch.setattr(lingxing_ai, "_review_generate", reply)
    res = perform(ai.run_once())
    assert res["status"] == "done" and len(prompts) == 1
    assert len(res["proposals"]) == 1 and res["proposals"][0]["change_pct"] == 10
    assert "2026-12-12" in prompts[0] and "暂停" in res["summary"]
    cfg["lingxing_target_acos_override"] = 0
    calls.clear()
    res = perform(ai.run_once())
    assert len(prompts) == 1 and not calls and not res["proposals"]
    assert "目标待确认" in res["summary"]
