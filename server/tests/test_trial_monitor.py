"""经营助理从同一排程入口日巡、周检，跟进和确认收益分离。"""

import asyncio
import time
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app.core import hub_settings
from app.services import lingxing_automation as auto, lingxing_brief as brief, lingxing_profit as profit
from app.services import lingxing_research as research, lingxing_trial as trial
from test_ad_profit_specialist import store as _store

store = _store


def test_same_clock_daily_weekly_and_expiry(monkeypatch):
    mon = datetime(2027, 1, 4, 9, 0)
    tue = mon + timedelta(days=1)
    monkeypatch.setattr(auto, "advisory_time", lambda: (0, 9, 0))
    assert auto.due(mon, None) and auto.due(mon, None, daily=True)
    assert not auto.due(tue, None) and auto.due(tue, None, daily=True)
    assert not auto.due(tue, "2027-01-05", daily=True)
    assert not auto.due(tue - timedelta(minutes=1), None, daily=True)
    assert not auto.due(tue + timedelta(hours=1), None, daily=True)
    end = int(tue.timestamp())
    cfg = {"lingxing_profit_trial_until": end, "lingxing_profit_trial": True, "lingxing_operate_enabled": False}
    assert auto.daily_trial(cfg) and auto.schedule_open(cfg, mon)
    assert not auto.schedule_open(cfg, tue)
    assert not auto.daily_trial(dict(cfg, lingxing_profit_trial=False))
    assert not auto.daily_trial(dict(cfg, lingxing_operate_enabled=True))
    assert not auto.daily_trial(dict(cfg, lingxing_profit_trial_until=0))
    assert "无后续" in brief.next_check(mon, (0, 9, 0), end, True, daily=True)
    assert "无后续" in brief.next_check(mon, (0, 9, 0), end + 60, True)
    assert "北京时间" in brief.next_check(mon, (0, 9, 0), end + 60, True, daily=True)


def enable(monkeypatch, weekly=False):
    now = datetime.now()
    stop = int(time.time()) + 3000
    weekday = (now.weekday() + int(not weekly)) % 7
    hub_settings.save(
        {
            "lingxing_profit_trial": True,
            "lingxing_profit_trial_until": stop,
            "lingxing_auto_enabled": True,
            "lingxing_operate_enabled": False,
            "lingxing_fast_lane_enabled": False,
        }
    )
    monkeypatch.setattr(auto, "advisory_time", lambda: (weekday, now.hour, 0))
    return stop


@pytest.mark.parametrize("weekly", [True, False])
def test_real_scheduler_and_report(store, monkeypatch, weekly):
    stop = enable(monkeypatch, weekly)
    judge = AsyncMock()
    monkeypatch.setattr(research, "assess", judge)

    class End(Exception):
        pass

    async def stop_loop(seconds):
        if seconds == 60:
            raise End

    with monkeypatch.context() as mp:
        from types import SimpleNamespace

        mp.setattr(auto, "asyncio", SimpleNamespace(sleep=stop_loop))
        with pytest.raises(End):
            asyncio.run(auto.scheduler_loop())
    assert len(auto.list_runs()) == 1
    run = auto.get_run(auto.list_runs()[0]["id"])
    assert run["status"] == "done" and not run["proposals"] and not run["metrics"]
    assert run["scope"]["cadence"] == ("weekly" if weekly else "daily")
    assert judge.await_count == int(weekly)
    assert not store.writes and not store.prompts
    rep = profit.report(run, {})
    b = rep["brief"]
    assert b["next_daily"] and b["next_check"]
    assert b["highlights"][0]["parent"] == "EXAMPLE000"
    assert "17.51 USD" in b["highlights"][0]["impact"]
    assert not b["alerts"]
    assert not any(i["actions"] for i in rep["items"])
    assert asyncio.run(auto.run_once("scheduled", trial_deadline=stop))["id"] == run["id"]
    assert judge.await_count == int(weekly)
    assert profit.report(auto.get_run(run["id"]), {})["brief"] == b


@pytest.mark.parametrize(
    "setting",
    [
        {"lingxing_profit_trial_until": 1},
        {"lingxing_profit_trial": False, "lingxing_profit_trial_until": 0},
        {"lingxing_auto_enabled": False},
        {"lingxing_operate_enabled": True},
    ],
)
def test_schedule_cannot_escape_trial_while_waiting(store, monkeypatch, setting):
    stop = enable(monkeypatch)
    hub_settings.save(setting)
    assert asyncio.run(auto.run_once("scheduled", trial_deadline=stop))["status"] == "skipped"
    assert not auto.list_runs() and not store.writes


def sample(start="2027-01-01", amount=-15.0):
    end = str(datetime.fromisoformat(start).date() + timedelta(days=6))
    p = {"members": "one", "currency": "USD", "profit": amount, "units": 3, "ads": 4}
    child = {"parent_asin": "P", "days": 7, "stock": 3, "refunds": 1, "units": 3, "returns_n": 0}
    memo = {"ids": ["I"], "members": "one", "currency": "USD", "asin": "A", "advice": "复核退款", "review": "确认单据"}
    card = {
        "sid": 2,
        "name": "shop",
        "start": start,
        "end": end,
        "owner": {"seller": "user", "sid": "2"},
        "group_key": "one",
        "inquiry": {"watch": {"P": memo}},
        "sp_scanned": True,
        "active": 2,
        "mapped": 1,
        "portfolio": {"days": 7, "parents": {"P": p}, "children": {"A": child}},
    }
    s = {"cadence": "daily", "trial": True, "diagnostic_only": True, "trial_until": 42, "stores": [card]}
    return s, card, p, child


def test_outcomes_feedback_and_overlap():
    old, *_ = sample()
    s, c, *_ = sample("2027-01-03")
    feedback = {"run_id": "lx:first", "sid": "2", "parent": "P", "asin": "A", "item_id": "I", "verdict": "correct"}
    history = [("first", old), ("duplicate", deepcopy(old))]
    trial.compare(s, history, [feedback])
    assert len(s["outcomes"]) == 1 and not s["outcomes"][0]["after"]
    assert "重叠" in s["outcomes"][0]["status"]
    assert s["outcomes"][0]["feedback"] == "判断合理"
    s, c, *_ = sample("2027-01-08", 1.61)
    trial.compare(s, history, [dict(feedback, sid="3")])
    b = {"decisions": [], "tracking": [], "gaps": []}
    trial.present(s, b, {"2": c}, False, {})
    entry = b["outcomes"][0]
    assert "16.61 USD" in entry["status"] and "未归因" in entry["status"]
    assert "尚无" in entry["feedback"] and "销量 3" in entry["after"]
    trial.present(s, b, {"2": c}, False, {"I": True})
    assert not b["outcomes"]


@pytest.mark.parametrize("field", ["owner", "group", "expires", "members", "currency", "days", "asin", "hold"])
def test_no_unverified_comparisons(field):
    old, *_ = sample()
    s, c, p, child = sample("2027-01-08", -30)
    if field == "owner":
        c["owner"]["seller"] = "other"
    elif field == "group":
        c["group_key"] = "other"
    elif field == "expires":
        s["trial_until"] += 1
    elif field == "days":
        child["days"] -= 1
    elif field == "asin":
        child["parent_asin"] = "other"
    else:
        p[field] = "changed"
    trial.compare(s, [("older", old)], [])
    assert not c.get("rolling_changes")
    if field in ("owner", "group", "expires"):
        assert not s["outcomes"]
    else:
        assert "不可比" in s["outcomes"][0]["status"] and not s["outcomes"][0]["after"]


@pytest.mark.parametrize("signal", ["loss", "refunds", "stock", "unchanged", "same_day"])
def test_only_rolling_events_are_sent_to_model(signal):
    old, *_ = sample()
    s, c, p, child = sample("2027-01-01" if signal == "same_day" else "2027-01-02")
    if signal == "refunds":
        child["refunds"] += 1
    if signal == "stock":
        child["stock"] = 0
    if signal in ("loss", "same_day"):
        p["profit"] -= 1
    trial.compare(s, [("older", old)], [])
    case = {"key": "k", "sid": 2, "parent": "P", "asin": "A", "item_ids": ["I"], "title": "复核"}
    trial.rank([(0, (), "2", "P", "tracking", case, [])], {"2": c})
    b = {"decisions": [], "tracking": [case], "gaps": []}
    trial.present(s, b, {"2": c}, False, {})
    candidates, packet = research._candidates(b, s, {})
    expected = signal not in ("unchanged", "same_day")
    assert bool(candidates) == bool(packet["required"]) == bool(b["alerts"]) == expected
    assert not research._candidates(b, s, {"I": True})[0]


def test_different_currencies_are_not_added_or_ranked_against_each_other():
    cards, entries = {}, []
    for i, (amount, currency) in enumerate([(-10, "USD"), (-14, "USD"), (-1, "CAD"), (-2, "CAD"), (10, "USD")]):
        _, c, p, _ = sample(amount=amount)
        p["currency"] = currency
        cards[str(i)] = c
        entries.append((0, (), str(i), "P", "tracking", {}, []))
    assert [x[2] for x in trial.rank(entries, cards)] == ["3", "1", "2", "0", "4"]


@pytest.mark.parametrize("event", ["stock", "refund"])
def test_visible_rolling_signal_even_without_prior_independent_week(event):
    from app.services import lingxing_products as products

    old, *_ = sample()
    s, c, p, child = sample("2027-01-02", 10)
    child.update(
        kind="",
        amount=10,
        units=0,
        profit=10,
        ads=2,
        refunds=int(event == "refund") * 2,
        stock=0 if event == "stock" else 3,
    )
    p.update(margin=1)
    c["portfolio"].update(floor=0, previous="earlier")
    c["inquiry"].update(prior={}, after={}, stock={})
    trial.compare(s, [("first", old)], [])
    items = []
    products._card_items(c, items, set())
    report = brief.build(s, items, freeze=True)
    assert len(items) == len(report["highlights"]) == len(report["alerts"]) == 1
    assert "未动销" not in report["highlights"][0]["title"]
    assert c["inquiry"]["watch"]["P"]["advice"]
