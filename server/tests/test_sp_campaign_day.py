"""商品推广活动日报，真实读取入口 + 隔离缓存，远程请求全部替换。"""
import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.core import marketplaces
from app.core.errors import ServiceError
from app.services import ads_board_service as ads
from app.services import cockpit_sync, promotions_service
from app.services import lingxing_automation as advisory
from app.services import lingxing_console as console
from app.services import lingxing_data as data
from app.services import lingxing_dashboard as dashboard
from app.services import lingxing_optimizer as optimizer
from app.services import lingxing_report as report
from app.services import lingxing_service as gw

DAY = "2026-12-15"
US = dict(sid=10, country="美国", marketplace_id="ATVPDKIKX0DER", has_ads_setting=1, name="US")
STORE = marketplaces.store_meta(US)


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(gw, "_db_path", lambda: tmp_path / "lingxing.sqlite3")
    gw.init_db()


def row(cid=1, **values):
    return {**dict(profile_id=9, campaign_id=cid, report_date=DAY, cost=1.05, sales=5.25,
                   clicks=1, impressions=40, orders=1), **values}


def page(rows, total=None, **kwargs):
    return dict(code=0, total=len(rows) if total is None else total, data=rows, **kwargs)


@pytest.fixture
def feed(monkeypatch):
    requests, replies = [], []

    async def read(route, params, **options):
        assert route.endswith("/spCampaignReports") and options["method"] == "POST"
        requests.append(dict(params))
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(gw, "call_openapi_read", read)
    return requests, replies


def run_day(store=STORE, force=False):
    return asyncio.run(data.campaign_day(store, DAY, ttl=600, force=force))


def test_full_day_separate_from_single_page_even_with_same_params(feed):
    requests, replies = feed
    first = [row(i) for i in range(1, 301)]
    replies.extend([page(first, 301), page(first, 301, next_token="c1"),
                    page([row(301)], 301, next_token="end")])
    params = dict(sid=10, report_date=DAY, length=300)
    one = asyncio.run(data.fetch_dataset("sp_campaign_report", params))
    assert one["count"] == 300
    report = run_day()
    assert report["complete"] and len(report["rows"]) == report["total"] == 301
    assert report["pages"] == 2
    assert run_day()["cached"] and asyncio.run(data.fetch_dataset("sp_campaign_report", params))["count"] == 300
    assert requests == [dict(params, offset=0), dict(params, offset=0), dict(params, next_token="c1")]
    assert all(x["length"] == 300 and x["sid"] == 10 and x["report_date"] == DAY for x in requests)


@pytest.mark.parametrize("bad", [
    page([], 2), page([row()], 2), page([row(cost=40)], 2), page([row(2)], 3),
    page([row(2, profile_id=10)], 2), page([row(2, sid=20)], 2),
    page([row(2, currency="CAD")], 2), page([row(2, report_date="2026-12-14")], 2),
    page([row(2), row(3)], 2),
    gw.LingXingError("429"), TimeoutError("timeout"),
])
def test_failed_continuation_preserves_last_verified_day(feed, bad):
    requests, replies = feed
    replies.extend([page([row(cost=8)]), page([row()], 2, next_token="c1"), bad])
    original = run_day()
    failed = run_day(force=True)
    assert not failed["complete"] and failed["rows"] == [] and failed["reason"]
    assert failed["prior"]["rows"] == original["rows"] == [row(cost=8)]
    assert failed["prior"]["synced_at"] == original["synced_at"]
    reopened = run_day()
    assert not reopened["complete"] and reopened["prior"] == failed["prior"]
    assert [x.get("offset") for x in requests] == [0, 0, None]
    assert requests[-1]["next_token"] == "c1"
    replies.append(page([row(cost=9)]))
    assert run_day(force=True)["rows"][0]["cost"] == 9
    assert run_day()["rows"][0]["cost"] == 9


@pytest.mark.parametrize("cursor", [None, "", "   ", 123, [], "c1"])
def test_unusable_cursor_stops_before_another_request(feed, cursor):
    requests, replies = feed
    replies.extend([page([row()], 3, next_token="c1"), page([row(2)], 3, next_token=cursor)])
    report = run_day()
    assert not report["complete"] and report["received"] == 2 and "游标" in report["reason"]
    assert report["rows"] == [] and len(requests) == 2


def test_v2_wire_contract_and_legacy_single_page(monkeypatch):
    # 真实网关和签名流程，拦截 HTTP，不读取真实凭据。
    from app.services import lingxing_openapi as api, store_accounts

    account = store_accounts.Account("main", 0, "test", "lingxing", "https://example.invalid",
                                     "0123456789abcdef", "fake")
    monkeypatch.setattr(store_accounts, "primary", lambda: account)
    monkeypatch.setattr(store_accounts, "active", lambda: [account])
    monkeypatch.setattr(gw, "is_master_enabled", lambda: True)
    sent = []

    async def token(*args):
        return "test"

    async def send(self, request, **kw):
        data_in = json.loads(request.content)
        sent.append((request.headers.get("X-API-VERSION"), data_in.get("offset"), data_in.get("next_token")))
        i = len(sent)
        return httpx.Response(200, json=page([row(i)], 3, next_token=f"cursor-{i}"), request=request)

    monkeypatch.setattr(api, "_ensure_token", token)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    assert run_day()["complete"]
    asyncio.run(data.fetch_dataset("sp_campaign_report", dict(sid=10, report_date=DAY, length=300)))
    assert sent == [("2", 0, None), ("2", None, "cursor-1"), ("2", None, "cursor-2"), (None, 0, None)]
    with gw.connect() as db:
        assert all("cursor-" not in r[0] for r in db.execute("select args_json from lingxing_audit"))


@pytest.mark.parametrize("bad", [
    None, {"code": 0, "total": 0}, {"code": 1, "data": [], "total": 0},
    {"code": 0, "data": []}, page([], -1), page([], False), page([], success=False),
    page([row(profile_id=None)]), page([row(cid=0)]), page([row(cost=None)]),
    page([row(cost="NaN")]), page([row(orders=0.5)]), page([row(sales=True)]),
])
def test_unknown_not_zero(feed, bad):
    _, replies = feed
    replies.extend([bad, page([])])
    failed = run_day()
    assert not failed["complete"] and not failed["prior"]
    ok = run_day()
    assert ok["complete"] and ok["rows"] == [] and ok["total"] == 0


def test_scope_guard_and_distinct_cache(feed):
    requests, replies = feed
    replies.extend([page([row()]), page([])])
    assert not run_day(dict(STORE, erp_account="other"))["complete"]
    assert run_day()["complete"]
    assert not run_day(dict(STORE, seller_id="another"))["rows"]
    assert len(requests) == 2


@pytest.fixture
def board(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 17, 3, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(ads, "datetime", Clock)
    monkeypatch.setattr(gw, "is_master_enabled", lambda: True)
    monkeypatch.setattr(ads, "_cfg", lambda: {"lingxing_target_acos_override": .30})
    calls, overrides = [], {}

    async def fetch(ds, params, **kw):
        if ds == "sellers":
            return {"rows": [US, dict(US, sid=20, name="US2")]}
        assert ds == "sp_campaigns"
        return {"rows": [{"campaign_id": 1, "name": "A", "daily_budget": 10, "state": "enabled"}]}

    async def read(route, params, **kw):
        if route.endswith("/spCampaigns"):
            return page([dict(campaign_id=1, profile_id=9, name="A", daily_budget=10, state="enabled")])
        sid, day = params["sid"], params["report_date"]
        calls.append((sid, day))
        return overrides.get((sid, day), page([row(report_date=day, cost=1 if day == DAY else 2)]))

    monkeypatch.setattr(data, "fetch_dataset", fetch)
    monkeypatch.setattr(gw, "call_openapi_read", read)
    return calls, overrides


def test_local_date_correct_and_yesterday_short_page_not_mistaken_for_end(board):
    calls, overrides = board
    overrides[10, DAY] = page([row()], 2, next_token="c1")
    b = asyncio.run(ads.board(days=1))
    assert set(d for _, d in calls) == {"2026-12-14", DAY, "2026-12-16"}
    assert calls.count((10, DAY)) == 2
    assert b["totals"] is b["prev_totals"] is None and not b["trend"]
    assert not any(b["delta"].values())
    assert [s["sid"] for s in b["by_store"]] == [20]
    assert b["by_store"][0]["spend"] == 1
    assert {s["sid"] for s in b["coverage"]} == {10, 20}
    assert {c["sid"] for c in b["by_campaign"]} == {20}
    assert all(a["sid"] != 10 for a in b["anomalies"])
    with pytest.raises(gw.LingXingError, match="未取全"):
        asyncio.run(ads.board(days=1, caller="automation"))


def test_previous_gap_suppresses_delta_but_not_valid_current_totals(board):
    _, overrides = board
    overrides[10, "2026-12-14"] = page([], 1)
    b = asyncio.run(ads.board(days=1))
    assert b["totals"]["spend"] == 2 and b["totals"]["sales"] == 10.5
    assert b["totals"]["acos"] == 0.1905 and len(b["trend"]) == 1
    assert b["prev_totals"] is None and all(x is None for x in b["delta"].values())
    assert {c["sid"]: c["spend_change_pct"] for c in b["by_campaign"]} == {10: None, 20: -50}


def test_today_gap_does_not_fabricate_budget_usage(board):
    _, overrides = board
    overrides[10, "2026-12-16"] = page([], 1)
    b = asyncio.run(ads.board([10], days=1))
    c = b["by_campaign"][0]
    assert c["today_spend"] is c["budget_used_pct"] is None
    assert not b["anomalies"] and b["delta"]["spend_pct"] == -50


def test_failed_refresh_exposes_historical_date_only_as_reference(board):
    _, overrides = board
    assert asyncio.run(ads.board([10], days=1))["totals"]["spend"] == 1
    overrides[10, DAY] = page([], 1)
    b = asyncio.run(ads.board([10], days=1, force=True))
    assert b["totals"] is None and not b["by_campaign"]
    gap = b["coverage"][0]["gaps"][0]
    assert gap["date"] == DAY and gap["prior"]["synced_at"] and gap["prior"]["spend"] == 1


def test_rate_limit_stops_the_account_for_this_board_request(board, monkeypatch):
    calls = []

    async def limited(route, params, **kw):
        calls.append(params["sid"])
        raise gw.LingXingError("HTTP 429")

    monkeypatch.setattr(gw, "call_openapi_read", limited)
    b = asyncio.run(ads.board(days=7))
    assert calls == [10]
    assert b["totals"] is None and not b["anomalies"]
    assert all(len(x["gaps"]) == 15 for x in b["coverage"])


@pytest.fixture
def consumers(monkeypatch, feed):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            # 美国站仍在 16 日。优化器另排除最近两天。
            return datetime(2026, 12, 17, 3, tzinfo=timezone.utc).astimezone(tz)

    original = data.fetch_dataset

    async def fetch(ds, params=None, **kw):
        if ds == "sellers":
            return {"rows": [US, dict(US, sid=20, has_ads_setting=0)]}
        if ds == "sp_campaign_report":
            return await original(ds, params, **kw)
        assert ds in ("sp_campaigns", "sp_keyword_report", "sp_search_term_report")
        return {"rows": []}

    for service in (data, dashboard, optimizer, report, advisory):
        monkeypatch.setattr(service, "datetime", Clock)
    monkeypatch.setattr(data, "fetch_dataset", fetch)
    monkeypatch.setattr(gw, "is_master_enabled", lambda: True)
    async def no_config(*args, **kwargs):
        return {}
    monkeypatch.setattr(data, "ad_config", no_config)
    monkeypatch.setattr(optimizer, "_cfg", lambda: {"lingxing_opt_window_days": 1})
    monkeypatch.setattr(report._op, "get_ticket", lambda _: {
        "intent": {"op_type": "campaign_budget", "sid": 10, "target_id": "301", "new_value": 5}})
    return feed


def test_panel_export_and_ai_share_complete_rows_but_explicit_pages_stay_single(consumers):
    calls, replies = consumers
    ds = "sp_campaign_report"
    spec = next(d for d in console.datasets()["datasets"] if d["key"] == ds)
    assert [p["name"] for p in spec["params"]] == ["sid", "report_date"]
    params = {"sid": "10", "report_date": DAY}
    first = [row(i, cost=0) for i in range(1, 301)]
    replies.extend([page(first, 301), page(first, 301, next_token="next"),
                    page([row(301, cost=.99)], 301), page([])])
    partial = asyncio.run(console.read(ds, console.ReadRequest(params=dict(params, length=300))))
    assert partial["count"] == 300
    result = asyncio.run(console.read(ds, console.ReadRequest(params=params)))
    assert result["count"] == 301 and result["rows"][-1]["cost"] == .99
    assert result["params"] == {"sid": 10, "report_date": DAY}
    default = asyncio.run(console.read(ds, console.ReadRequest(params={"sid": 10})))
    assert default["cached"] and default["params"] == result["params"]
    ai = asyncio.run(dashboard.dashboard(days=1))
    assert ai["scope"]["sids"] == [10] and ai["totals"]["spend"] == .99
    assert ai["by_campaign"][0]["campaign_id"] == "301"
    assert ai["trend"][0]["date"] == DAY
    auto = asyncio.run(advisory._collect([10], 1, 1))
    assert auto[0]["campaign_id"] == "301" and auto[0]["spend"] == .99
    assert asyncio.run(report._campaign_metrics(10, "301", 1))[1]["spend"] == .99
    assert [p["report_date"] for p in calls] == [DAY, DAY, DAY, "2026-12-14"]
    replies.append(page([], 1))
    with pytest.raises(ServiceError, match="日报不完整"):
        asyncio.run(console.read(ds, console.ReadRequest(params=params, force=True)))
    with pytest.raises(ServiceError, match="上次刷新失败"):
        asyncio.run(console.read(ds, console.ReadRequest(params=params)))
    assert len(calls) == 5


@pytest.mark.parametrize("sid", [20, 333])
def test_unknown_or_disabled_store_is_not_a_zero_total(consumers, sid):
    calls, _ = consumers
    with pytest.raises(gw.LingXingError):
        asyncio.run(dashboard.dashboard([10, sid], 1))
    with pytest.raises(ServiceError):
        asyncio.run(console.read("sp_campaign_report", console.ReadRequest(params={"sid": sid, "report_date": DAY})))
    assert not calls


@pytest.mark.parametrize("consumer", ["dashboard", "advisory", "report", "optimizer"])
@pytest.mark.parametrize("cross_profile", [False, True])
def test_incomplete_or_mixed_profiles_stop_the_entire_window(consumers, monkeypatch, consumer, cross_profile):
    calls, replies = consumers
    monkeypatch.setattr(optimizer, "_cfg", lambda: {"lingxing_opt_window_days": 2})
    first, second = {
        "optimizer": ("2026-12-13", "2026-12-12"),
        "report": ("2026-12-02", "2026-12-03"),
    }.get(consumer, (DAY, "2026-12-14"))
    replies.extend([page([row(report_date=first)]),
                    page([row(report_date=second, profile_id=22)]) if cross_profile else page([], 1)])
    reason = "跨日广告账号不一致" if cross_profile else "日报不完整"
    if consumer == "report":
        html = asyncio.run(report.build_report_html("example"))
        assert reason in html and second in html and "暂停本次数据分析" in html
        assert '<div class="kpis">' not in html and "<svg" not in html
    else:
        with pytest.raises(gw.LingXingError, match=reason):
            if consumer == "optimizer":
                async def empty(sid):
                    return {}
                monkeypatch.setattr(optimizer, "_recent_touched", empty)
                asyncio.run(optimizer.run_store(10))
            elif consumer == "advisory":
                asyncio.run(advisory._collect([10], 2, 40))
            else:
                asyncio.run(dashboard.dashboard([10], 1))
    assert [p["report_date"] for p in calls] == [first, second]


@pytest.fixture
def multi_ads(board, monkeypatch):
    """三类活动故意使用同一 ID。SB 包含视频，没有另一份视频报表。"""
    requests, replies = [], {}
    amounts = {"sp": 10, "hsa": 20, "sd": 5}

    async def read(route, params, **opts):
        assert opts["cursor_v2"] and opts["method"] == "POST"
        kind, endpoint = route.rsplit("/", 1)[1].split("Campaign")
        assert kind in amounts
        day = params.get("report_date")
        requests.append((kind, day))
        if endpoint == "s":
            return page([dict(campaign_id=1, profile_id=9, name=kind, daily_budget=100, state="enabled")])
        assert endpoint == "Reports" and day
        if (kind, day) in replies:
            return replies[kind, day]
        cost = amounts[kind] if day == DAY else 2
        return page([row(report_date=day, cost=cost, sales=0 if kind == "sd" else 40, clicks=25)])

    monkeypatch.setattr(gw, "call_openapi_read", read)
    return requests, replies


def test_all_types_share_one_total_but_never_a_campaign_or_budget(multi_ads):
    calls, _ = multi_ads
    b = asyncio.run(ads.board([10], days=1, ad_type="all"))
    assert b["scope"]["ad_type"] == "all" and b["currency"] == "USD"
    assert b["totals"]["spend"] == b["trend"][0]["spend"] == b["by_store"][0]["spend"] == 35
    assert b["totals"]["sales"] == 80 and b["totals"]["orders"] == 3
    assert b["totals"]["acos"] == .4375 and b["totals"]["cpc"] == .47
    assert b["prev_totals"]["spend"] == 6
    assert b["campaign_count"] == 3
    sb, sp, sd = b["by_campaign"]
    assert [c["ad_type"] for c in (sb, sp, sd)] == ["sb", "sp", "sd"]
    assert [c["name"] for c in (sb, sp, sd)] == ["hsa", "sp", "sd"]
    assert all(c["prev"]["spend"] == 2 for c in (sb, sp, sd))
    assert sp["today_spend"] == 2 and sp["daily_budget"] == 100
    assert sd["acos"] is None
    for c in (sb, sd):
        assert not c["anomalies"] and not c["daily_budget"]
        assert c["today_spend"] is None and c["budget_used_pct"] is None
    assert all(a["name"] == "sp" for a in b["anomalies"])
    assert len(calls) == 10
    calls.clear()
    for kind, cost in (("sb", 20), ("sp", 10), ("sd", 5)):
        item = asyncio.run(ads.board([10], days=1, ad_type=kind))
        assert item["totals"]["spend"] == cost and item["by_campaign"][0]["ad_type"] == kind
    assert not calls  # 切换类型只读各自完整缓存。


@pytest.mark.parametrize("kind,route", [("sb", "hsa"), ("sd", "sd")])
def test_isolated_type_no_sp_lookup_or_today(multi_ads, kind, route):
    calls, _ = multi_ads
    b = asyncio.run(ads.board([10], days=1, ad_type=kind))
    assert calls == [(route, DAY), (route, "2026-12-14"), (route, None)]
    assert not b["anomalies"] and b["campaign_count"] == 1


@pytest.mark.parametrize("failure", [page([], 1), page([row(profile_id=10)]), page([row(), row()])])
def test_one_incomplete_type_is_not_a_zero(multi_ads, failure):
    _, replies = multi_ads
    replies["hsa", DAY] = failure
    b = asyncio.run(ads.board([10], days=1, ad_type="all"))
    assert b["totals"] is None and not b["trend"] and not b["by_campaign"]
    assert b["coverage"][0]["gaps"][0]["ad_type"] == "sb"
    assert asyncio.run(ads.board([10], days=1, ad_type="sp"))["totals"]["spend"] == 10


def test_previous_day_missing_for_one_type_stops_only_comparison(multi_ads):
    _, replies = multi_ads
    replies["sd", "2026-12-14"] = page([], 1)
    b = asyncio.run(ads.board([10], days=1, ad_type="all"))
    assert b["totals"]["spend"] == 35 and b["prev_totals"] is None
    assert not any(b["delta"].values()) and all(c["prev"] is None for c in b["by_campaign"])


def test_cold_read_resumes_without_repeating_cached_dates(multi_ads):
    calls, _ = multi_ads
    for _ in range(7):
        with pytest.raises(ads.BoardWarming):
            asyncio.run(ads.board([10], days=1, ad_type="all", deadline=1))
    b = asyncio.run(ads.board([10], days=1, ad_type="all", deadline=1))
    assert b["totals"]["spend"] == 35
    assert len(calls) == len(set(calls)) == 10


def test_failed_cache_does_not_request_a_continuation(multi_ads, monkeypatch):
    monkeypatch.setattr(data, "_cache_put", lambda *args: None)
    with pytest.raises(gw.LingXingError, match="未能缓存"):
        asyncio.run(ads.board([10], days=1, ad_type="sb", deadline=1))


def test_preview_then_recheck_full_period_and_prior_with_fresh_ttl(multi_ads, monkeypatch):
    calls, replies = multi_ads
    # 固定站点日界，保留真实的缓存写入时钟。
    monkeypatch.setattr(data, "campaign_today", lambda *_: datetime(2026, 12, 17).date())
    opts = dict(sids=[10], days=7, ad_type="all")
    with pytest.raises(ads.CacheMiss):
        asyncio.run(ads.board(**opts, preview=True))
    assert not calls
    before = asyncio.run(ads.board(**opts))
    calls.clear()
    for kind, day, cost, sales in (("sp", "2026-12-10", 2, 61.84), ("sp", DAY, 11.36, 40),
                                    ("hsa", "2026-12-09", 6, 60), ("sd", "2026-12-03", 3, 0)):
        replies[kind, day] = page([row(report_date=day, cost=cost, sales=sales)])
    preview = asyncio.run(ads.board(**opts, preview=True))
    assert not calls and preview["totals"] == before["totals"]
    assert preview["data_from"] == before["data_from"] <= before["data_to"] == preview["data_to"]
    started = datetime.now(timezone.utc)
    for _ in range(3):
        with pytest.raises(ads.BoardWarming):
            asyncio.run(ads.board(**opts, since=started, deadline=1))
    b = asyncio.run(ads.board(**opts, since=started))
    assert len(set(calls)) == len(calls) == 14 * 3 + 1 + 3
    assert b["totals"]["spend"] == round(before["totals"]["spend"] + 1.36, 2)
    assert b["totals"]["sales"] == round(before["totals"]["sales"] + 21.84, 2)
    assert b["prev_totals"]["spend"] == before["prev_totals"]["spend"] + 5
    assert b["prev_totals"]["sales"] == before["prev_totals"]["sales"] + 20
    assert started.isoformat() <= b["data_from"] <= b["data_to"]
    calls.clear()
    assert asyncio.run(ads.board(**opts, preview=True))["totals"] == b["totals"]
    assert not calls


def test_verification_never_silently_reuses_failed_day(multi_ads, monkeypatch):
    calls, replies = multi_ads
    monkeypatch.setattr(data, "campaign_today", lambda *_: datetime(2026, 12, 16).date())
    opts = dict(sids=[10], days=1, ad_type="all")
    asyncio.run(ads.board(**opts))
    replies["hsa", DAY] = page([], 1)
    calls.clear()
    with pytest.raises(gw.LingXingError, match="SB.*未完成"):
        asyncio.run(ads.board(**opts, since=datetime.now(timezone.utc)))
    assert calls.count(("hsa", DAY)) == 1
    calls.clear()
    old = asyncio.run(ads.board(**opts, preview=True))
    assert old["cache_stale"] and old["totals"]["spend"] == 35
    assert not calls


@pytest.fixture
def warm_board(multi_ads, monkeypatch, tmp_path):
    calls, replies = multi_ads
    rates, clock = [], [datetime(2026, 12, 17, 17, tzinfo=timezone.utc)]
    original = gw.call_openapi_read

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    async def fetch(route, params, **kwargs):
        if route.endswith("/currencyMonth"):
            rates.append(params["date"])
            return page([dict(code=code, date=params["date"], my_rate=n)
                         for code, n in (("CNY", 1), ("USD", 7))])
        return await original(route, params, **kwargs)

    async def promo(**kwargs):
        return {"items": []}

    async def stores(*args, **kwargs):
        return {10: STORE}, []

    monkeypatch.setattr(data, "datetime", Clock)
    monkeypatch.setattr(ads, "datetime", Clock)
    monkeypatch.setattr(data, "campaign_today", lambda *_: datetime(2026, 12, 17).date())
    monkeypatch.setattr(ads, "_stores", stores)
    monkeypatch.setattr(gw, "call_openapi_read", fetch)
    monkeypatch.setattr(promotions_service, "board", promo)
    monkeypatch.setattr(cockpit_sync, "_state_path", lambda: tmp_path / "sync.json")
    monkeypatch.setattr(cockpit_sync._hs, "get", lambda key: {"cockpit_sync_days": 7, "cockpit_sync_enabled": True}.get(key))
    return calls, replies, rates, clock


def test_preheat_phases_reuse_complete_batches_and_read_local_filters(warm_board):
    calls, _, rates, clock = warm_board
    sync = asyncio.run(cockpit_sync.sync_once())
    assert sync["ok"], sync
    assert [s.get("days") for s in sync["steps"]] == [None, 7, 30]
    assert cockpit_sync.status()["ads_ready_days"] == 30
    reports = [(kind, day) for kind, day in calls if day]
    assert len(set(reports)) == len(reports) == 61 * 3
    assert all(day >= "2026-12-03" for _, day in reports[:15 * 3])
    assert sorted(rates) == ["2026-10", "2026-11", "2026-12"]
    calls.clear()
    rates.clear()
    for days in (1, 7, 14, 30):
        for kind in ("all", "sp", "sb", "sd"):
            b = asyncio.run(ads.board(days=days, preview=True, ad_type=kind))
            assert b["totals"] and b["prev_totals"] and not b["cache_stale"]
    assert not calls and not rates
    assert asyncio.run(cockpit_sync.sync_once())["ok"]
    assert not calls and not rates
    for minutes, ages, months in [(31, 2, 0), (62, 2, 3), (121, 8, 0), (361, 15, 3), (1441, 61, 3)]:
        clock[0] = datetime(2026, 12, 17, 17, tzinfo=timezone.utc) + timedelta(minutes=minutes)
        calls.clear()
        rates.clear()
        assert asyncio.run(cockpit_sync.sync_once())["ok"]
        assert len([day for _, day in calls if day]) == ages * 3
        assert len(rates) == months


def test_automation_does_not_mark_partial_reports_as_synced(warm_board):
    calls, replies, _, clock = warm_board
    assert asyncio.run(cockpit_sync.sync_once())["ok"]
    prior = cockpit_sync.status()["ads_ready_at"]
    clock[0] += timedelta(hours=3)
    replies["hsa", DAY] = page([], 1)
    failed = asyncio.run(cockpit_sync.sync_once())
    assert not failed["ok"] and "SB" in failed["error"] and DAY in failed["error"]
    assert cockpit_sync.status()["ads_ready_at"] == prior and not cockpit_sync.status()["running"]
    calls.clear()
    b = asyncio.run(ads.board(days=7, ad_type="all", preview=True))
    assert b["cache_stale"] and b["totals"] and not calls
    replies.clear()
    assert asyncio.run(cockpit_sync.sync_once())["ok"]
    assert not asyncio.run(ads.board(days=7, ad_type="all", preview=True))["cache_stale"]


def test_automation_reports_missing_fx(warm_board, monkeypatch):
    read = gw.call_openapi_read

    async def missing(route, params, **kwargs):
        if route.endswith("/currencyMonth"):
            return page([dict(date=params["date"], code="CNY", my_rate=1)])
        return await read(route, params, **kwargs)

    monkeypatch.setattr(gw, "call_openapi_read", missing)
    result = asyncio.run(cockpit_sync.sync_once())
    assert not result["ok"] and "缺少领星汇率 USD" in result["error"]


def test_automation_reports_cache_write_failure(warm_board, monkeypatch):
    monkeypatch.setattr(data, "_cache_put", lambda *args: None)
    result = asyncio.run(cockpit_sync.sync_once())
    assert not result["ok"] and "缓存" in result["error"]


def test_history_reads_reuse_connections_and_keep_window_results(warm_board, monkeypatch):
    calls, _, rates, _ = warm_board
    first = asyncio.run(cockpit_sync.sync_once())
    assert first["ok"]
    calls.clear()
    rates.clear()
    connections = []
    connect = gw.connect

    def tracked():
        conn = connect()
        connections.append(conn)
        return conn

    monkeypatch.setattr(gw, "connect", tracked)
    second = asyncio.run(cockpit_sync.sync_once())
    assert second["ok"] and first["steps"] == second["steps"]
    # 1 家店 × (15 + 61) 天 × 3 类。配置和汇率也算在内，不允许逐批打开连接。
    assert 0 < len(connections) < 30
    connections.clear()
    full = asyncio.run(ads.board(days=30, ad_type="all", preview=True))
    assert 0 < len(connections) < 15
    assert not calls and not rates
    assert full["campaign_count"] == 3
    assert full["totals"]["spend"] == 29 * 6 + 35
    assert full["prev_totals"]["spend"] == 30 * 6
    for conn in connections:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


@pytest.mark.parametrize("damage", ["corrupt", "expired", "failed"])
def test_history_only_repairs_affected_batch_and_picks_up_backfill(warm_board, damage):
    calls, replies, rates, clock = warm_board
    assert asyncio.run(cockpit_sync.sync_once())["ok"]
    calls.clear()
    rates.clear()
    day = "2026-10-21"  # 30 天环比期，优先窗口之外。
    with closing(gw.connect()) as conn:
        key, scope, stamp = conn.execute(
            "SELECT params_hash,params_json,synced_at FROM lingxing_cache "
            "WHERE dataset='sb_campaign_report.complete' AND json_extract(params_json,'$.report_date')=?",
            (day,)).fetchone()
        if damage == "failed":
            data._cache_put("sb_campaign_report.failed", key, json.loads(scope), stamp)
        else:
            if damage == "corrupt":
                conn.execute("UPDATE lingxing_cache SET payload_json='{}' WHERE params_hash=?", (key,))
            else:
                old = (clock[0] - timedelta(hours=25)).isoformat()
                conn.execute("UPDATE lingxing_cache SET synced_at=? WHERE params_hash=?", (old, key))
            conn.commit()
    # 成功补回的是新批次，不能和旧失败标记共用同一个冻结时间戳。
    clock[0] += timedelta(minutes=1)
    replies["hsa", day] = page([row(report_date=day, cost=12.34)])
    result = asyncio.run(cockpit_sync.sync_once())
    assert result["ok"] and result["ads_ok"]
    board = asyncio.run(ads.board(days=30, ad_type="all", preview=True))
    assert not board["cache_stale"] and board["prev_totals"]["spend"] == 190.34
    assert board["totals"]["spend"] == 209
    assert calls == [("hsa", day)] and not rates


def test_cached_history_can_be_cancelled_and_releases_reader(warm_board, monkeypatch):
    calls, _, _, _ = warm_board
    assert asyncio.run(cockpit_sync.sync_once())["ok"]
    calls.clear()
    readers = []
    original = data.campaign_day

    async def tracked(*args, **kwargs):
        conn = kwargs["reader"]
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1 and not conn.in_transaction
        readers.append(conn)
        return await original(*args, **kwargs)

    async def cancel():
        task = asyncio.create_task(ads.board(days=30, ad_type="all", preview=True))
        await asyncio.sleep(0)
        assert readers and not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    monkeypatch.setattr(data, "campaign_day", tracked)
    asyncio.run(cancel())
    assert not calls and len(set(readers)) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        readers[0].execute("SELECT 1")


def test_history_read_failure_does_not_start_full_remote_sync(warm_board, monkeypatch):
    calls, _, _, _ = warm_board
    assert asyncio.run(cockpit_sync.sync_once())["ok"]
    calls.clear()
    ready = cockpit_sync.status()["ads_ready_at"]

    def unavailable():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(gw, "connect", unavailable)
    result = asyncio.run(cockpit_sync.sync_once())
    assert not result["ads_ok"] and "缓存" in result["error"]
    assert not calls and cockpit_sync.status()["ads_ready_at"] == ready
