"""广告看板的聚合、目标 ACOS、异常判定。

本机账号的广告活动全是 ``paused`` + ``ADVERTISER_ARCHIVED``（2022 年就停了），
报表全 0 —— 真数据验收要等一个在投账号。这份测试用 fixtures 把判断逻辑钉住，
真数据一到即可直接对照。

重点守的是**会让人做错决定**的地方：
* 未开广告的店必须跳过而不是报错（实测 code=102）；
* 手动设置优先，不能用店铺正毛利均值代替目标；
* "有花费零销售额" 要满足最小点击数才报，否则一次点击就报警会被无视；
* 每条异常带的调整意图，方向必须对（亏钱降预算、优于目标才提预算）。
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from app.services import ads_board_service as ab


SELLERS = [
    {"sid": 1863, "name": "欧洲-UK", "country": "英国", "region": "EU",
     "marketplace_id": "A1F83G8C2ARO7P", "has_ads_setting": 1},
    {"sid": 1870, "name": "欧洲-TR", "country": "土耳其", "region": "TR",
     "marketplace_id": "A33AVAJ2PDY3EV", "has_ads_setting": 0},
]

CAMPAIGNS = [
    {"campaign_id": 111, "name": "主力手动", "state": "enabled",
     "serving_status": "DELIVERING", "daily_budget": 20.0, "targeting_type": "manual"},
    {"campaign_id": 222, "name": "出预算的", "state": "enabled",
     "serving_status": "CAMPAIGN_OUT_OF_BUDGET", "daily_budget": 10.0, "targeting_type": "auto"},
]


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _report(cid: int, *, cost, sales, clicks, impressions, orders):
    return {"campaign_id": cid, "cost": cost, "sales": sales, "clicks": clicks,
            "impressions": impressions, "orders": orders}


@pytest.fixture
def board_env(monkeypatch):
    """装一套可控的数据源；返回一个用来改 fixtures 的字典。"""
    state: Dict[str, Any] = {
        "sellers": SELLERS,
        "campaigns": CAMPAIGNS,
        "reports": {},          # {"YYYY-MM-DD": [row, ...]}
        "margin": 0.40,
        "target": 0,
        "lag": 0,
    }

    async def _fetch(dataset, params=None, *, force=False, ttl=None, caller="panel"):
        params = params or {}
        if dataset == "sellers":
            return {"rows": state["sellers"], "count": len(state["sellers"])}
        if dataset == "sp_campaigns":
            rows = state["campaigns"] if not params.get("offset") else []
            return {"rows": rows, "count": len(rows)}
        if dataset == "sp_campaign_hour":
            return {"rows": state.get("hour_rows", []), "count": 0}
        return {"rows": [], "count": 0}

    async def _read(route, params, **kwargs):
        if route.endswith("/spCampaigns"):
            rows = [dict(r, profile_id=13) for r in state["campaigns"]]
            return {"code": 0, "total": len(rows), "data": rows}
        assert route.endswith("/spCampaignReports")
        day = params["report_date"]
        rows = [dict(r, report_date=day, profile_id=13) for r in state["reports"].get(day, [])]
        return {"code": 0, "total": len(rows), "data": rows[params["offset"]:][:params["length"]]}

    monkeypatch.setattr(ab._gw, "is_master_enabled", lambda: True)
    monkeypatch.setattr(ab._gw, "call_openapi_read", _read)
    monkeypatch.setattr(ab._data, "_cache_get", lambda *args: None)
    monkeypatch.setattr(ab._data, "_cache_put", lambda *args: "2026-12-16T00:00:00+00:00")
    monkeypatch.setattr(ab._data, "fetch_dataset", _fetch)
    monkeypatch.setattr(ab, "_cfg", lambda: {
        "lingxing_target_acos_factor": 0.7, "lingxing_target_acos_override": state["target"],
        "lingxing_opt_exclude_recent_days": state["lag"],
        "lingxing_margin_override": state["margin"], "lingxing_bid_min_clicks": 15,
        "lingxing_neg_min_clicks": 15, "lingxing_bid_step_pct": 15,
        "lingxing_max_change_pct": 20,
    })
    return state


def _all_days(state, rows: List[Dict[str, Any]], days: int = 2):
    """把同一批行铺到最近 2*days+1 天，方便构造"本期 vs 上期"。"""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    for offset in range(0, 2 * days + 1):
        state["reports"][(now - timedelta(days=offset)).strftime("%Y-%m-%d")] = rows


def test_stores_without_ads_are_skipped_not_errored(board_env):
    board = _run(ab.board(days=1))
    assert board["scope"]["store_count"] == 1
    assert board["scope"]["skipped"] == [
        {"sid": 1870, "name": "欧洲-TR", "reason": "该店未开通广告"}]


def test_target_acos_derived_from_margin(board_env):
    board_env["margin"] = 0.40
    _all_days(board_env, [_report(111, cost=10, sales=100, clicks=50, impressions=1000, orders=5)])
    board = _run(ab.board(days=1))
    store = board["by_store"][0]
    assert store["target"]["breakeven_acos"] == 0.40
    assert store["target"]["target_acos"] == 0.28      # 0.7 × 40%
    assert "毛利率" in store["target"]["note"]


def test_explicit_target_beats_margin(board_env):
    board_env["margin"] = 0.40
    board_env["target"] = 0.14
    _all_days(board_env, [_report(111, cost=10, sales=100, clicks=50, impressions=1000, orders=5)])
    camp = _run(ab.board(days=1))["by_campaign"][0]
    assert camp["target_acos"] == 0.14                 # 手动值优先


def test_no_margin_data_is_reported_not_faked(board_env):
    """拿不到毛利就说拿不到 —— 不能随便给个默认目标让人照着改。"""
    board_env["margin"] = None
    _all_days(board_env, [_report(111, cost=10, sales=100, clicks=50, impressions=1000, orders=5)])
    board = _run(ab.board(days=1))
    assert board["by_store"][0]["target"]["target_acos"] is None
    assert "目标待确认" in board["by_store"][0]["target"]["note"]
    assert board["by_campaign"][0]["health"] == "unknown"


def test_health_bands(board_env):
    board_env["margin"] = 0.40          # 平衡 40%，目标 28%
    _all_days(board_env, [
        _report(111, cost=20, sales=100, clicks=50, impressions=1000, orders=5),   # ACOS 20% → good
        _report(222, cost=35, sales=100, clicks=50, impressions=1000, orders=5),   # ACOS 35% → watch
    ])
    board = _run(ab.board(days=1))
    health = {c["campaign_id"]: c["health"] for c in board["by_campaign"]}
    assert health["111"] == "good"
    assert health["222"] == "watch"


def test_spend_with_no_sales_needs_minimum_clicks(board_env):
    """3 次点击零转化不该报警 —— 噪音会让人把整块面板静音。"""
    _all_days(board_env, [_report(111, cost=5, sales=0, clicks=3, impressions=100, orders=0)])
    codes = [a["code"] for a in _run(ab.board(days=1))["anomalies"]]
    assert "ads.spend_no_sales" not in codes

    _all_days(board_env, [_report(111, cost=30, sales=0, clicks=40, impressions=900, orders=0)])
    anomalies = _run(ab.board(days=1))["anomalies"]
    hit = [a for a in anomalies if a["code"] == "ads.spend_no_sales"]
    assert hit and hit[0]["severity"] == "crit"
    # 止血方向：降预算
    assert hit[0]["intent"]["new_value"] < hit[0]["intent"]["cur_value"]


def test_out_of_budget_only_suggests_raising_when_acos_is_good(board_env):
    board_env["margin"] = 0.40                       # 目标 28%
    # 222 出预算了，ACOS 15% 优于目标 → 该提预算
    _all_days(board_env, [_report(222, cost=15, sales=100, clicks=50, impressions=1000, orders=6)])
    hit = [a for a in _run(ab.board(days=1))["anomalies"] if a["code"] == "ads.out_of_budget"]
    assert hit and hit[0]["intent"] is not None
    assert hit[0]["intent"]["new_value"] > hit[0]["intent"]["cur_value"]

    # 同样出预算，但 ACOS 60% 远超目标 → 不给"提预算"这个按钮
    _all_days(board_env, [_report(222, cost=60, sales=100, clicks=50, impressions=1000, orders=6)])
    hit = [a for a in _run(ab.board(days=1))["anomalies"] if a["code"] == "ads.out_of_budget"]
    assert hit and hit[0]["intent"] is None


def test_acos_breach_flags_below_and_above_breakeven(board_env):
    board_env["margin"] = 0.40                       # 平衡 40%，目标 28%
    _all_days(board_env, [_report(111, cost=45, sales=100, clicks=50, impressions=1000, orders=5)])
    hit = [a for a in _run(ab.board(days=1))["anomalies"] if a["code"] == "ads.acos_breach"]
    assert hit and hit[0]["severity"] == "crit"      # 45% > 平衡线 40% → 在亏
    assert "手动毛利率参考线" in hit[0]["detail"] and "在亏" not in hit[0]["detail"]


def test_budget_pacing_uses_today_spend(board_env):
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _all_days(board_env, [_report(111, cost=5, sales=50, clicks=20, impressions=500, orders=3)])
    board_env["reports"][today] = [_report(111, cost=19.5, sales=40, clicks=20,
                                           impressions=500, orders=2)]
    camp = _run(ab.board(days=1))["by_campaign"][0]
    assert camp["today_spend"] == 19.5
    assert camp["budget_used_pct"] == 97.5           # 19.5 / 20
    assert any(a["code"] == "ads.budget_capped" for a in camp["anomalies"])


def test_previous_period_delta(board_env):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    # 本期（昨天）花 100，上期（前天）花 50 → +100%
    board_env["reports"][(now - timedelta(days=1)).strftime("%Y-%m-%d")] = [
        _report(111, cost=100, sales=400, clicks=100, impressions=2000, orders=10)]
    board_env["reports"][(now - timedelta(days=2)).strftime("%Y-%m-%d")] = [
        _report(111, cost=50, sales=200, clicks=50, impressions=1000, orders=5)]
    board = _run(ab.board(days=1))
    assert board["delta"]["spend_pct"] == 100.0
    assert board["delta"]["sales_pct"] == 100.0


def test_today_is_excluded_from_the_trend(board_env):
    """今天的数据还在回填，混进趋势会让人以为掉量了。"""
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _all_days(board_env, [_report(111, cost=10, sales=100, clicks=50, impressions=1000, orders=5)])
    board = _run(ab.board(days=2))
    assert today not in [point["date"] for point in board["trend"]]


def test_hourly_is_capped_and_reports_truncation(board_env):
    board_env["hour_rows"] = [
        {"hour": 0, "cost": 1.0, "sales": 4.0, "clicks": 2, "impressions": 30, "orders": 1},
        {"hour": 1, "cost": 2.0, "sales": 0.0, "clicks": 3, "impressions": 40, "orders": 0},
    ]
    ids = [str(i) for i in range(ab.MAX_HOURLY_CAMPAIGNS + 5)]
    res = _run(ab.hourly(1863, ids))
    assert len(res["series"]) == ab.MAX_HOURLY_CAMPAIGNS
    assert res["truncated"] is True
    # 累计花费用于"今天几点会烧完预算"
    assert res["series"][0]["points"][1]["spend_cumulative"] == 3.0


def test_impression_zero_gives_no_one_click_fix(board_env):
    """曝光归零多半是账号/合规问题，给"改预算"按钮是南辕北辙。"""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    board_env["reports"][(now - timedelta(days=1)).strftime("%Y-%m-%d")] = [
        _report(111, cost=0, sales=0, clicks=0, impressions=0, orders=0)]
    board_env["reports"][(now - timedelta(days=2)).strftime("%Y-%m-%d")] = [
        _report(111, cost=50, sales=200, clicks=80, impressions=5000, orders=8)]
    hit = [a for a in _run(ab.board(days=1))["anomalies"] if a["code"] == "ads.impression_zero"]
    assert hit and hit[0]["intent"] is None


@pytest.fixture
def fx_board(board_env, monkeypatch):
    """账期跨月，两个店铺具有相同的活动编号，汇率使用账户设置值。"""
    from datetime import date

    board_env["sellers"] = [
        dict(SELLERS[0], sid=1, name="US", country="美国", marketplace_id="ATVPDKIKX0DER"),
        dict(SELLERS[0], sid=2, name="CA", country="加拿大", marketplace_id="A2EUQ1WTGCTBG2"),
    ]
    calls, rates = [], {"2026-11": "2", "2026-12": "4"}
    monkeypatch.setattr(ab._data, "campaign_today", lambda *args: date(2026, 12, 2))
    read = ab._gw.call_openapi_read

    async def gateway(route, params, **kw):
        if route.endswith("/currencyMonth"):
            month = params["date"]
            account = kw["read_account"]
            calls.append((account, month))
            cad = rates[month] if account == "main" else "6"
            if isinstance(cad, Exception):
                raise cad
            rows = [{"date": month, "code": k, "rate_org": "9", "my_rate": v}
                    for k, v in (("CNY", "1"), ("USD", "8"), ("CAD", cad))]
            return {"code": 0, "total": len(rows), "data": rows}
        if route.endswith("/spCampaignReports"):
            us = params["sid"] == 1
            item = _report(111, cost=10 if us else 16, sales=50 if us else 40,
                           clicks=5, impressions=100, orders=1)
            board_env["reports"][params["report_date"]] = [item]
        return await read(route, params, **kw)

    monkeypatch.setattr(ab._gw, "call_openapi_read", gateway)
    return calls, rates


def test_monthly_fx_rollup_and_ranking_preserve_native_detail(fx_board):
    calls, _ = fx_board
    b = _run(ab.board(days=1))
    assert sorted(calls) == [("main", "2026-11"), ("main", "2026-12")]
    assert b["currency"] == "USD"
    assert b["totals"] == {"spend": 18, "sales": 70, "orders": 2, "clicks": 10, "impressions": 200,
                           "acos": .2571, "roas": 3.89, "ctr": .05, "cvr": .2, "cpc": 1.8}
    assert b["prev_totals"]["spend"] == 14 and b["prev_totals"]["sales"] == 60
    assert b["delta"] == {"spend_pct": 28.6, "sales_pct": 16.7, "orders_pct": 0, "acos_delta": .0238}
    assert b["trend"] == [dict(date="2026-12-01", **b["totals"])]
    assert [(s["currency"], s["spend"]) for s in b["by_store"]] == [("USD", 10), ("CAD", 16)]
    assert [(c["currency"], c["spend"]) for c in b["by_campaign"]] == [("USD", 10), ("CAD", 16)]
    assert b["by_campaign"][1]["daily_budget"] == 20 and b["by_campaign"][1]["today_spend"] == 16
    calls.clear()
    cny = _run(ab.board(days=2, currency="CNY", top=1))
    assert sorted(calls) == [("main", "2026-11"), ("main", "2026-12")]
    assert cny["totals"]["spend"] == 256 and cny["totals"]["sales"] == 1040
    assert [d["spend"] for d in cny["trend"]] == [112, 144]
    assert cny["by_campaign"][0]["sid"] == 1
    calls.clear()
    single = _run(ab.board([2], days=1, currency="CNY"))
    assert not calls and single["currency"] == "CAD" and single["totals"]["spend"] == 16


@pytest.mark.parametrize("bad", ["0", "-1", "NaN", None, ab._gw.LingXingError("offline")])
def test_fx_gap_never_uses_official_or_partial_money(fx_board, bad):
    calls, rates = fx_board
    rates["2026-12"] = bad
    b = _run(ab.board(days=2))
    assert len(calls) == 2 and b["exchange"]["missing"]["current"]
    assert b["totals"]["orders"] == 4 and b["totals"]["clicks"] == 20
    assert all(b["totals"][k] is None for k in ("spend", "sales", "acos", "roas", "cpc"))
    assert b["delta"] == {"spend_pct": None, "sales_pct": None, "acos_delta": None, "orders_pct": 0}
    assert [d["spend"] for d in b["trend"]] == [14, None]
    assert b["by_store"][1]["spend"] == 32 and b["prev_totals"]["spend"] == 28


def test_fx_previous_gap_does_not_hide_current(fx_board):
    _, rates = fx_board
    rates["2026-11"] = None
    b = _run(ab.board(days=1))
    assert b["totals"]["spend"] == 18 and b["prev_totals"]["spend"] is None
    assert b["delta"]["orders_pct"] == 0 and b["delta"]["spend_pct"] is None
    assert b["exchange"]["missing"]["previous"] and not b["exchange"]["missing"]["current"]


def test_verification_refetches_each_month_once_then_reuses_this_round(fx_board, monkeypatch):
    from datetime import datetime, timezone

    calls, rates = fx_board
    cache = {}

    def save(ds, key, scope, body):
        stamp = datetime.now(timezone.utc).isoformat()
        cache[key] = {"payload": body, "synced_at": stamp}
        return stamp

    monkeypatch.setattr(ab._data, "_cache_get", lambda ds, key, ttl: cache.get(key))
    monkeypatch.setattr(ab._data, "_cache_put", save)
    for m in rates:
        _run(ab._load_rates("main", m, False))
    rates.update({"2026-11": "3", "2026-12": "5"})
    calls.clear()
    start = datetime.now(timezone.utc)
    for m, old in (("2026-11", 2), ("2026-12", 4)):
        assert _run(ab._load_rates("main", m, False, preview=True))["CAD"] == old
        for _ in range(2):
            assert _run(ab._load_rates("main", m, False, since=start))["CAD"] == old + 1
    assert calls == [("main", "2026-11"), ("main", "2026-12")]


def test_fx_tables_cache_per_account_and_month(fx_board, monkeypatch):
    calls, rates = fx_board
    cache = {}
    monkeypatch.setattr(ab._data, "_cache_get", lambda ds, key, ttl: cache.get(key))
    monkeypatch.setattr(ab._data, "_cache_put", lambda ds, key, scope, body: cache.update({key: {"payload": body}}))
    for account, value in (("main", 4), ("second", 6), ("main", 4)):
        assert _run(ab._load_rates(account, "2026-12", False))["CAD"] == value
    assert calls == [("main", "2026-12"), ("second", "2026-12")]
    _run(ab._load_rates("main", "2026-12", True))
    assert len(calls) == 3
    rates["2026-12"] = TimeoutError()
    with pytest.raises(TimeoutError):
        _run(ab._load_rates("main", "2026-12", True))
    b = _run(ab.board(days=1))
    assert b["totals"]["spend"] is None and b["totals"]["orders"] == 2


def test_fx_rejects_wrong_month_and_duplicate_codes():
    row = {"code": "USD", "my_rate": "7", "date": "2026-12"}
    assert not ab._month_rates({"code": 0, "total": 2, "data": [row, row]}, "2026-12")
    with pytest.raises(ValueError):
        ab._month_rates({"code": 0, "total": 1, "data": [row]}, "2026-11")
    with pytest.raises(ValueError):
        ab._month_rates({"code": 0, "total": 2, "data": [row]}, "2026-12")
