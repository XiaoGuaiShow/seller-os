"""2026-11 整改新增的三块：我的店铺·利润/库存、收件箱、ASIN 详情。

钉住的是这些东西出错时用户看不出来的那几条：
  * 库存的补货建议和断货判定是按领星真实字段算的（字段名来自 2026-09 的真实缓存）；
  * 跨币种绝不求和；
  * 连不上领星时退回旧缓存，而且**必须**把失败原因带出去（旧数据不能冒充新数据）；
  * 收件箱一路坏了不拖垮整个收件箱；「必须处理」的条目不能靠已读消失；
  * 连接失败的通知只在状态翻转时推、同一个错误只推一次。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from app.core.config import settings
from app.services import inbox_service as inbox
from app.services import lingxing_data as lxd
from app.services import lingxing_openapi as lo
from app.services import lingxing_service as lx
from app.services import store_insights_service as store


# ── 库存行 ──────────────────────────────────────────────────────────────────

_STORE = {"sid": 1, "name": "欧洲-UK", "currency": "GBP"}


def _stock(**kw):
    base = {"msku": "SKU-1", "asin": "B0TEST0001", "product_name": "测试品",
            "afn_fulfillable_quantity": 0, "afn_inbound_shipped_quantity": 0,
            "afn_inbound_receiving_quantity": 0, "afn_inbound_working_quantity": 0,
            "afn_reserved_quantity": 0, "afn_unsellable_quantity": 0,
            "historical_days_of_supply": "0.00", "estimated_excess_quantity": "0.00",
            "inv_age_365_plus_days": 0}
    base.update(kw)
    return base


def test_restock_estimate_from_days_of_supply():
    # 可售 100、亚马逊给的可售天数 20 → 日均 5；目标 60 天 = 300，扣掉可售+在途 150 → 补 150
    row = store._inventory_row(_stock(afn_fulfillable_quantity=100, afn_inbound_shipped_quantity=50,
                                      historical_days_of_supply="20.00"),
                               _STORE, target_days=60, warn_days=21)
    assert row["daily_sales"] == 5
    assert row["cover_days"] == 30
    assert row["restock"] == 150
    assert row["status"] == "ok"


def test_low_stock_flag_and_out_of_stock():
    low = store._inventory_row(_stock(afn_fulfillable_quantity=30, historical_days_of_supply="10"),
                               _STORE, target_days=60, warn_days=21)
    assert low["status"] == "low" and low["cover_days"] == 10
    out = store._inventory_row(_stock(), _STORE, target_days=60, warn_days=21)
    assert out["status"] == "out"
    # 全零行是早就下架的老 SKU：标 dormant，界面默认不显示，而不是一排「断货」吓人
    assert out["dormant"] is True


def test_no_restock_guess_without_days_of_supply():
    row = store._inventory_row(_stock(afn_fulfillable_quantity=40), _STORE, target_days=60, warn_days=21)
    assert row["daily_sales"] is None and row["restock"] is None


def test_excess_and_aged_inventory():
    row = store._inventory_row(_stock(afn_fulfillable_quantity=500, historical_days_of_supply="400",
                                      estimated_excess_quantity="120.00", inv_age_365_plus_days=30),
                               _STORE, target_days=60, warn_days=21)
    assert row["status"] == "excess" and row["excess"] == 120 and row["age_365_plus"] == 30


# ── 利润行 ──────────────────────────────────────────────────────────────────

def test_profit_row_margin_and_tacos():
    row = store._profit_row({"asin": "B0TEST0001", "totalSalesAmount": "1000", "totalAdsCost": "150",
                             "grossProfit": "200", "grossRate": "20"}, _STORE)
    assert row["margin"] == 0.2          # 百分数 20 → 0.2
    assert row["ads_cost"] == 150 and row["tacos"] is None  # 费用方向未经核对
    row2 = store._profit_row({"asin": "B0TEST0002", "totalSalesAmount": 400, "grossProfit": -40}, _STORE)
    assert row2["margin"] == -0.1        # 没给 grossRate 时按 毛利 ÷ 销售额 推
    assert row2["tacos"] is None


def test_profit_never_sums_across_currencies(monkeypatch):
    stores = {1: {"sid": 1, "name": "UK", "currency": "GBP", "code": "UK", "marketplace_id": "A1F83G8C2ARO7P"},
              2: {"sid": 2, "name": "JP", "currency": "JPY", "code": "JP", "marketplace_id": "A1VC38T7YXB528"}}

    async def fake_stores(sids, *, force, stale):
        return stores

    async def fake_pages(meta, base, *, seller, **kw):
        if seller:
            return [], "", ""
        sid = base["sids"][0]
        amt = 100 if sid == 1 else 10000
        return [{"asin": f"B0SID{sid:05d}", "totalSalesAmount": amt, "grossProfit": amt / 10}], "2026-11-12", ""

    monkeypatch.setattr(store, "_stores", fake_stores)
    monkeypatch.setattr(store, "_profit_report", fake_pages)
    res = asyncio.run(store.profit())
    by = {s["store"]: s for s in res["stores"]}
    assert by["UK"]["sales"] == 100 and by["UK"]["currency"] == "GBP"
    assert by["JP"]["sales"] == 10000 and by["JP"]["currency"] == "JPY"
    # 顶层汇总里没有任何金额字段 —— 只有计数
    assert set(res["summary"]) == {"asins", "losing", "stores"}


@pytest.mark.parametrize(("sale", "profit", "rate", "expected", "conflict"), [
    ("100", "-179.60", "-1.796", -1.796, False),
    (100, -1.796, "-1.796%", -.01796, False),
    (100, 105, 1.05, 1.05, False),
    (0, -12, 0, None, False),
    (100, 20, "0.30", None, True),
    (100, 20, "bad", None, True),
    (100, 0, 0, 0, False),
    (100, None, 0, None, False),
])
def test_profit_ratio_is_checked_against_amounts(sale, profit, rate, expected, conflict):
    result = store._profit_row(dict(totalSalesAmount=sale, grossProfit=profit, grossRate=rate), _STORE)
    assert result["margin"] == expected and result["margin_conflict"] is conflict
    assert result["profit"] == (None if profit is None else float(profit))


@pytest.mark.parametrize(("sales", "profit", "rate", "expected"), [
    ("15.99", "3.66", "0.2291", .2291),
    ("41.99", "5.18", "0.1235", .1235),
    ("15.99", "-3.66", "-22.91%", -.2291),
    ("-15.99", "3.66", "-0.2291", -.2291),
    ("100", "20.01", "0.2000", .20),  # 恰好相差一分
    ("99.99", "19.99", "0.2000", .20),
    ("100", "20.02", "0.2000", None),
    ("15.99", "3.66", "0.2300", None),
    ("100", "20", "20", .20),
    ("100", "-179.60", "-1.796", -1.796),
    ("0", "-12", "0", None),
])
def test_profit_usd_uses_source_rate_within_precision(sales, profit, rate, expected):
    row = store._profit_row(dict(totalSalesAmount=sales, grossProfit=profit, grossRate=rate),
                            dict(_STORE, currency="USD"))
    assert row["margin"] == expected
    assert row["margin_conflict"] == (expected is None and sales != "0")
    assert row["profit"] == float(profit)


@pytest.mark.parametrize("date_key", ["dataDate", "postedDateLocale"])
def test_profit_conflicting_usd_rate_cannot_pass_as_percent(date_key):
    item = {"totalSalesAmount": 100, "grossProfit": .30, "grossRate": .30, date_key: "2026-12-09"}
    result = store._profit_row(item, dict(_STORE, currency="USD"))
    assert result["margin_conflict"] and result["margin"] is None


def test_profit_extra_tolerance_is_limited_to_usd_report_precision():
    r = dict(totalSalesAmount="15.99", grossProfit="3.66", grossRate="0.2291")
    assert store._profit_row(r, _STORE)["margin_conflict"]
    assert store._profit_row(dict(r, grossProfit="3.661"), dict(_STORE, currency="USD"))["margin_conflict"]


@pytest.fixture
def profit_reports(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from app.core.marketplaces import store_meta

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 17, 3, tzinfo=timezone.utc).astimezone(tz)

    meta = store_meta({"name": "US", "sid": 1, "marketplace_id": "ATVPDKIKX0DER"})
    monkeypatch.setattr(lx, "_db_path", lambda: tmp_path / "cache.sqlite3")
    lx.init_db()
    monkeypatch.setattr(store, "datetime", Clock)
    monkeypatch.setattr(lxd, "datetime", Clock)
    monkeypatch.setattr(store, "_recently_failed", lambda: False)
    monkeypatch.setattr(store, "_PROFIT_PAGE", 1)
    calls = []
    batch = {"seller": [], "asin": []}

    async def stores(*args, **kw):
        return {1: meta}

    async def read(route, params, **kw):
        key = route.split("/")[-2]
        assert params["sids"] == [1] and params["endDate"] == "2026-12-15"
        if key == "seller":
            assert params["currencyCode"] == "USD"
        calls.append((key, params["offset"]))
        results = batch[key]
        page = results[params["offset"]:params["offset"]+1]
        if page and isinstance(page[0], Exception):
            raise page[0]
        return {"code": 0, "data": {"total": len(results), "records": page}}

    monkeypatch.setattr(store, "_stores", stores)
    monkeypatch.setattr(lx, "call_openapi_read", read)
    return calls, batch


def _profit_item(asin, sales, profit, fee, **kw):
    return {"sid": 1, "asin": asin, "currencyCode": "USD", "totalSalesAmount": sales, "grossProfit": profit,
            "totalAdsCost": fee, **kw}


def test_profit_prefers_store_total_and_keeps_cached_asin(profit_reports):
    calls, batch = profit_reports
    batch["seller"] = [_profit_item("", 1200, -12, -5)]
    batch["asin"] = [_profit_item("TEST01", 100, 50, -10), _profit_item("TEST02", 900, 90, 5)]
    res = asyncio.run(store.profit())
    card, = res["stores"]
    assert card["source"] == "store" and card["profit"] == -12 and card["margin"] == -.01
    assert card["start"] == "2026-12-09" and card["end"] == "2026-12-15"
    assert [r["ads_cost"] for r in res["rows"]] == [-10, 5]
    assert all(r["tacos"] is None for r in res["rows"])
    assert asyncio.run(store.profit()) == res
    cached, = store.cached_for_asin("test01")["profit"]
    assert cached["margin"] == .5 and cached["currency"] == "USD" and cached["end"] == card["end"]
    assert calls == [("seller", 0), ("asin", 0), ("asin", 1)]


def test_profit_precise_product_fallback_and_zero_sales(profit_reports):
    _, batch = profit_reports
    batch["asin"] = [_profit_item("A", 100, 50, -1), _profit_item("B", 900, 90, .25)]
    card, = asyncio.run(store.profit())["stores"]
    assert card["source"] == "products" and card["store_gap"]
    assert card["margin"] == .14 and card["profit"] == 140 and card["ads_cost"] == -.75
    batch["asin"] = [_profit_item("A", 0, "-12.004", -1), _profit_item("B", 0, "-0.004", None)]
    card, = asyncio.run(store.profit(force=True))["stores"]
    assert card["profit"] == -12.008 and card["margin"] is None and card["ads_cost"] is None


@pytest.mark.parametrize("invalid", [
    _profit_item("A", 20, 10, 1), _profit_item("", 20, 10, 1), _profit_item("B", 20, 10, 1, sid=3),
    _profit_item("B", 20, 10, 1, currencyCode="CNY"), _profit_item("B", 20, 10, 1, postedDateLocale="2026-12-01"),
    _profit_item("B", 10, None, 1), lx.LingXingError("error"),
])
def test_incomplete_profit_never_publishes_product_sum(profit_reports, invalid):
    _, batch = profit_reports
    batch["asin"] = [_profit_item("A", 100, -20, -2), invalid]
    result = asyncio.run(store.profit())
    card, = result["stores"]
    assert card["detail_gap"] and card["source"] == "missing" and card["profit"] is None
    assert card["losing"] is None and result["summary"]["losing"] is None
    assert result["rows"][0]["partial"] and result["rows"][0]["profit"] == -20
    batch["seller"] = [_profit_item("", 100, 40, -2)]
    card, = asyncio.run(store.profit(force=True))["stores"]
    assert card["source"] == "store" and card["profit"] == 40 and card["detail_gap"]


@pytest.mark.parametrize("fields", [
    {}, {"dataDate": None}, {"dataDate": ""}, {"dataDate": "2026-12-14"},
    {"dataDate": "2026-12-16"}, {"dataDate": "2026-12-15", "postedDateLocale": "2026-12-14"},
])
def test_profit_missing_or_wrong_asin_day_blocks_only_detail(profit_reports, fields):
    _, batch = profit_reports
    batch["seller"] = [_profit_item("", 100, 5, -1, postedDateLocale="2026-12-15")]
    batch["asin"] = [_profit_item("TEST01", 100, 5, -1, **fields)]
    result = asyncio.run(store.profit(days=1))
    card, = result["stores"]
    assert card["source"] == "store" and card["profit"] == 5 and card["detail_gap"]
    assert card["losing"] is None and not result["rows"]
    assert not store.cached_for_asin("TEST01")["profit"]


def test_profit_rechecks_asin_day_in_complete_cache_and_detail(profit_reports):
    calls, batch = profit_reports
    batch["asin"] = [_profit_item("TEST01", "15.99", "3.66", -1, dataDate="2026-12-15", grossRate=.2291)]
    current = asyncio.run(store.profit(days=1))
    assert current["rows"][0]["margin"] == .2291
    assert store.cached_for_asin("TEST01")["profit"][0]["margin"] == .2291
    assert asyncio.run(store.profit(days=1)) == current
    assert len(calls) == 2
    db = lx.connect()
    try:
        db.execute("UPDATE lingxing_cache SET payload_json=replace(payload_json,?,?) WHERE dataset=?",
                   ("2026-12-15", "2026-12-14", store._ASIN_CACHE))
        db.commit()
    finally:
        db.close()
    assert not store.cached_for_asin("TEST01")["profit"]
    batch["asin"] = [lx.LingXingError("error")]
    result = asyncio.run(store.profit(days=1))
    assert not result["rows"] and result["stores"][0]["detail_gap"]


def test_profit_asin_period_checks_date_when_present(profit_reports):
    _, batch = profit_reports
    batch["asin"] = [_profit_item("TEST01", 20, 5, -1, dataDate="2026-12-15")]
    assert asyncio.run(store.profit(days=7))["rows"]
    batch["asin"][0]["dataDate"] = "2026-12-08"
    assert asyncio.run(store.profit(days=3))["stores"][0]["detail_gap"]


def test_profit_stale_cache_is_scoped_to_exact_window(profit_reports):
    _, batch = profit_reports
    batch["asin"] = [_profit_item("A", 100, 10, -1)]
    asyncio.run(store.profit())
    batch["asin"] = [lx.LingXingError("error")]
    stale = asyncio.run(store.profit(force=True))
    assert stale["stale"] and stale["rows"][0]["partial"] and stale["stores"][0]["profit"] is None
    reopened = asyncio.run(store.profit())
    assert reopened["stale"] and reopened["stores"][0]["profit"] is None
    assert not asyncio.run(store.profit(force=True, days=1))["rows"]


def test_falls_back_to_cache_and_says_why(monkeypatch):
    async def boom(*_a, **_k):
        raise lx.LingXingError("令牌接口错误 2001013: app authentication failed")

    monkeypatch.setattr(lxd, "fetch_dataset", boom)
    monkeypatch.setattr(store, "_recently_failed", lambda *_a: False)
    monkeypatch.setattr(lxd, "latest_cached", lambda ds, match=None: {
        "rows": [_stock(afn_fulfillable_quantity=10, historical_days_of_supply="5")]
        if ds == "fba_stock" else [{"sid": 7, "name": "欧洲-UK", "marketplace_id": "A1F83G8C2ARO7P"}],
        "synced_at": "2026-09-04T07:03:53+00:00", "params": {}})
    res = asyncio.run(store.inventory())
    assert "2001013" in res["stale"]
    assert res["synced_at"].startswith("2026-09-04")
    assert res["rows"] and res["rows"][0]["status"] == "low"


def test_no_cache_means_real_error(monkeypatch):
    async def boom(*_a, **_k):
        raise lx.LingXingError("令牌接口错误")

    monkeypatch.setattr(lxd, "fetch_dataset", boom)
    monkeypatch.setattr(lxd, "latest_cached", lambda *a, **k: None)
    with pytest.raises(lx.LingXingError):
        asyncio.run(store.inventory())


# ── 收件箱 ──────────────────────────────────────────────────────────────────

@pytest.fixture
def inbox_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(inbox, "_state_path", lambda: tmp_path / "inbox_state.json")
    return tmp_path


def _item(i, **kw):
    d = {"id": f"x:{i}", "kind": "alert", "level": "info", "title": f"t{i}", "body": "", "ts": i, "link": "/"}
    d.update(kw)
    return d


def test_one_broken_source_does_not_break_inbox(inbox_dir, monkeypatch):
    monkeypatch.setattr(inbox, "_approvals", lambda p: [_item(1, kind="approval", level="warn", sticky=True)])
    monkeypatch.setattr(inbox, "_connections", lambda a: (_ for _ in ()).throw(RuntimeError("探测挂了")))
    monkeypatch.setattr(inbox, "_alerts", lambda: [_item(2)])
    monkeypatch.setattr(inbox, "_schedule_runs", lambda p, a: [])
    monkeypatch.setattr(inbox, "_tickets", lambda: [])
    res = inbox.collect("me", True)
    assert [x["id"] for x in res["items"]] == ["x:1", "x:2"]
    assert "connections" in res["errors"]


def test_sticky_items_cannot_be_read_away(inbox_dir, monkeypatch):
    monkeypatch.setattr(inbox, "_approvals", lambda p: [_item(1, level="warn", sticky=True)])
    monkeypatch.setattr(inbox, "_connections", lambda a: [_item(3, level="crit", sticky=True)])
    monkeypatch.setattr(inbox, "_alerts", lambda: [_item(2)])
    monkeypatch.setattr(inbox, "_schedule_runs", lambda p, a: [])
    monkeypatch.setattr(inbox, "_tickets", lambda: [])
    inbox.mark_read(["x:1", "x:2", "x:3"])
    res = inbox.collect("me", True)
    state = {x["id"]: x["read"] for x in res["items"]}
    assert state == {"x:1": False, "x:2": True, "x:3": False}
    assert res["unread"] == 2
    # 未读在前，同为未读时 crit 在 warn 前
    assert [x["id"] for x in res["items"]] == ["x:3", "x:1", "x:2"]


def test_read_ids_are_capped(inbox_dir):
    inbox.mark_read([f"id{i}" for i in range(inbox._READ_CAP + 50)])
    data = json.loads((inbox_dir / "inbox_state.json").read_text("utf-8"))
    assert len(data["read"]) == inbox._READ_CAP


# ── 连接失败通知 ────────────────────────────────────────────────────────────

def test_connection_failure_notifies_once(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    sent = []
    monkeypatch.setattr(lo, "_notify_failure", lambda err, acct=None: sent.append(err))
    lo._conn_state.update(ok=None, error="", checked_at=0)
    lo._mark_connection(False, "e1")
    lo._mark_connection(False, "e1")    # 仍然失败：不是翻转，不推
    assert sent == ["e1"]
    lo._mark_connection(True)
    lo._mark_connection(False, "e2")    # 恢复后再坏：再推
    assert sent == ["e1", "e2"]
    assert lo.connection_state()["hint"]


def test_failure_dedup_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    pushed = []

    async def fake_send(event, title, body="", **kw):
        pushed.append(event)
        return True

    from app.services import notify
    monkeypatch.setattr(notify, "send", fake_send)

    async def go():
        lo._conn_state.update(ok=None)
        lo._mark_connection(False, "same error")
        await asyncio.sleep(0)
        lo._conn_state.update(ok=None)   # 模拟重启：状态回到未知
        lo._mark_connection(False, "same error")
        await asyncio.sleep(0)

    asyncio.run(go())
    assert pushed == ["connection.failed"]


def test_hint_translates_known_errors():
    assert "AppSecret" in lo.connection_hint("令牌接口错误 2001013: app authentication failed")
    assert lo.connection_hint("something odd")


# ── ASIN 详情 ───────────────────────────────────────────────────────────────

def test_asin_detail_rejects_bad_input():
    from fastapi import HTTPException

    from app.routers import asin
    with pytest.raises(HTTPException) as ei:
        asin.asin_detail("not-an-asin", "", "admin")
    assert ei.value.status_code == 400


def test_asin_detail_isolates_failing_sources(monkeypatch):
    from app.core.security import current_user
    from app.routers import asin
    current_user.set({"id": "u1", "role": "user"})
    monkeypatch.setattr(asin, "_monitor", lambda a, m: {"watch": [], "history": [], "latest": {}, "changes": []})
    monkeypatch.setattr(asin, "_listing", lambda a: (_ for _ in ()).throw(RuntimeError("库坏了")))
    monkeypatch.setattr(asin, "_analyses", lambda a: [])
    monkeypatch.setattr(asin, "_audits", lambda a: [])
    res = asin.asin_detail("b0test0001", "us", "u1")
    assert res["asin"] == "B0TEST0001" and res["marketplace"] == "US"
    assert res["listing"] == [] and "listing" in res["errors"]
    # 非管理员拿不到店铺经营数据
    assert "store" not in res
