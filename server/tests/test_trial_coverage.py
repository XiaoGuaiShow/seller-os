"""限期只读试用的经营归属和投放覆盖缺口。仅用隔离店铺及合成的经营记录。"""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.services import lingxing_profit as profit
from app.services.bi import warehouse
from test_ad_profit_specialist import product, store as _store

store = _store
TRIAL = {"lingxing_profit_trial": True, "lingxing_profit_trial_until": 2100000000}


def _seed(store, days=30, *, changed=(0,), stable=True):
    for offset in range(days):
        parent = "PARENT0002" if offset in changed else "PARENT0001"
        rows = [
            product("EXAMPLE001", parent, -300),
            product("EXAMPLE002", "PARENT0001", 100),
            product("EXAMPLE003", "PARENT0002", 200),
        ]
        if stable:
            rows += [product("EXAMPLE004", "PARENT0003", -2), product("EXAMPLE005", "PARENT0004", 8)]
        warehouse.replace_day(101, str(store.day - timedelta(days=offset)), "USD", rows)


def _scan(store, cfg=TRIAL):
    return profit.inspect_business(store.shop, 7, datetime.now(timezone.utc), 7, cfg)


def test_isolate_entire_families_without_hiding_healthy_members_or_weakening_execution(store):
    _seed(store)
    with pytest.raises(ValueError, match="更换了父体"):
        profit.family_window(store.shop, store.day - timedelta(days=6), store.day)
    for cfg in ({}, {"lingxing_profit_trial": True}, {**TRIAL, "lingxing_profit_trial": False},
                {**TRIAL, "lingxing_profit_trial_until": True}, {**TRIAL, "lingxing_profit_trial_until": 0}):
        card, _, _, snapshot = _scan(store, cfg)
        assert snapshot is None and "更换了父体" in card["gap"]
        assert "portfolio" not in card

    card, _, _, (families, parents, profiles) = _scan(store)
    port = card["portfolio"]
    assert card["partial_portfolio"] and "EXAMPLE001" in card["coverage_notes"][0]
    assert "2 个父体及 3 个子体" in card["coverage_notes"][0]
    assert set(families) == set(port["parents"]) == set(profiles) == {"PARENT0003", "PARENT0004"}
    assert set(port["children"]) == set(parents) == {"EXAMPLE004", "EXAMPLE005"}
    assert profiles["PARENT0003"]["pnl"] == {"7": -14, "14": -28, "30": -60}
    assert [r["parent"] for r in card["losses"]] == ["PARENT0003"]
    p = port["parents"]["PARENT0003"]
    assert p["old"]["profit"] == p["profit"] == port["children"]["EXAMPLE004"]["profit"] == -14
    assert p["ads"] == 225.05 and p["units"] == 21
    assert port["children"]["EXAMPLE004"]["old"]["parent_asin"] == p["parent"]


def test_past_conflict_cannot_make_old_results_or_trends_for_affected_family(store):
    _seed(store, changed=(8,))
    card, _, _, (_, _, profiles) = _scan(store)
    port = card["portfolio"]
    assert not card.get("partial_portfolio") and card["coverage_notes"]
    assert port["parents"]["PARENT0001"]["old"] is None
    assert port["parents"]["PARENT0002"]["old"] is None
    assert "old" not in port["children"]["EXAMPLE002"]
    assert profiles["PARENT0002"]["pnl"] == {"7": 1400, "14": None, "30": None}
    assert port["parents"]["PARENT0003"]["old"]["profit"] == -14
    assert profiles["PARENT0003"]["pnl"]["30"] == -60


def test_no_trusted_parent_is_a_gap_not_zero_sales(store):
    _seed(store, days=7, stable=False)
    card, _, _, snapshot = _scan(store)
    assert snapshot is None and "portfolio" not in card and card["partial_portfolio"]
    assert "全部父体" in card["gap"]


@pytest.mark.parametrize("bad", [
    "UPDATE bi_sync_days SET rows = rows + 1 WHERE sid=101 AND day=?",
    "UPDATE bi_asin_daily SET currency='EUR' WHERE sid=101 AND asin='EXAMPLE001' AND day=?",
    "UPDATE bi_asin_daily SET spend='invalid' WHERE sid=101 AND asin='EXAMPLE002' AND day=?",
])
def test_full_source_checks_still_cover_excluded_rows(store, bad):
    _seed(store, days=7)
    with warehouse.connect() as db:
        db.execute(bad, (str(store.day),))
        db.commit()
    card, _, _, snapshot = _scan(store)
    assert snapshot is None and card["gap"] and "portfolio" not in card


def test_trial_sp_blockers_are_exclusive_with_verifiable_campaign_ids(store, monkeypatch):
    _seed(store)
    rows = [{"profile_id": "3", "campaign_id": str(i), "spend": 2 if i < 7 else 0, "sales": 4}
            for i in range(1, 8)]

    async def config(shop, name, caller):
        assert shop == store.shop and name == "sp_product_ads" and caller == "lingxing_automation"
        entries = [(1, "EXAMPLE004", "enabled"), (2, "EXAMPLE001", "enabled"),
                   (3, "EXAMPLE004", "enabled"), (3, "EXAMPLE005", "enabled"),
                   (4, "EXAMPLE004", "paused"), (5, "EXAMPLE004", "invalid"),
                   (6, "EXAMPLE004", "archived")]
        return {n: {"profile_id": 3, "campaign_id": i, "ad_group_id": 8, "ad_id": n, "asin": a, "state": s}
                for n, (i, a, s) in enumerate(entries)}

    monkeypatch.setattr(profit.data, "ad_config", config)
    card = asyncio.run(profit.inspect_store(store.shop, rows, 7, datetime.now(timezone.utc), 7, TRIAL))
    assert (card["active"], card["mapped"]) == (6, 1)
    assert card["portfolio"]["parents"]["PARENT0003"]["sp"] == {"count": 1, "spend": 2, "sales": 4}
    assert "sp" not in card["portfolio"]["parents"]["PARENT0004"]
    notes = [s for s in card["coverage_notes"] if "SP 活动" in s]
    assert len(notes) == 5
    for n, reason in enumerate(["缺少本期可核实", "跨多个父体", "无启用", "状态待核", "未归档"], 2):
        assert any(reason in s and f"示例 {n}）" in s for s in notes)
    assert not store.writes and not store.prompts
