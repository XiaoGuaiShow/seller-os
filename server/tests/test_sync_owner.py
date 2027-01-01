"""同一组内置循环只给指定的个人仓取数。临时库、独立目录、模拟统一登录和领星。"""
import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.core import audit, hub_settings, security, tradeos, users
from app.services import ads_board_service, cockpit_sync, lingxing_data, promotions_service, sync_owner
from app.services import lingxing_openapi as api
from app.services import lingxing_service as gateway
from app.services.bi import scope, source, sync, warehouse

ISSUER = "https://trade.test"
STORES = [
    {"sid": 3, "seller_id": "west", "name": "West", "marketplace_id": "ATVPDKIKX0DER",
     "has_ads_setting": 1},
    {"sid": 7, "seller_id": "east", "name": "East", "marketplace_id": "A1VC38T7YXB528"},
]


@contextmanager
def personal(uid=1):
    token = security.current_user.set({"role": "user", "email": f"tradeos:{uid}", "id": uid})
    try:
        yield
    finally:
        security.current_user.reset(token)


def catalog(rows=STORES):
    lingxing_data._cache_put("sellers", lingxing_data._params_hash("sellers", {}), {},
                             {"code": 0, "data": rows})


@pytest.fixture
def assigned(tmp_path, monkeypatch):
    from app.core.config import settings

    for module in (users, security, tradeos, cockpit_sync, sync_owner):
        monkeypatch.setattr(module, "settings", settings)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "tradeos_enabled", True)
    monkeypatch.setattr(settings, "tradeos_issuer", ISSUER)
    monkeypatch.setattr(users, "_DB", tmp_path / "users.sqlite3")
    monkeypatch.setattr(tradeos, "task_account_active", lambda sub: sub == "first")
    monkeypatch.setattr(api, "_conn_states", {})
    monkeypatch.setattr(sync, "_states", {})
    monkeypatch.setattr(sync, "_CALL_GAP_S", 0)
    monkeypatch.setattr(cockpit_sync, "_locks", {})
    monkeypatch.setattr(gateway, "_openapi_limiters", {})
    token = security.current_user.set(None)
    users.init_db()
    audit.init_db()
    for sub in ("first", "second"):
        users.tradeos_user(ISSUER, sub, f"{sub}@test.example")
    hub_settings.save({"bi_sync_enabled": True, "cockpit_sync_enabled": True})
    cockpit_sync._write_state({"last_trigger": "old"})
    with personal():
        hub_settings.save({"lingxing_enabled": True, "lingxing_openapi_appid": "own",
                           "lingxing_openapi_secret": "test", "bi_sync_enabled": True,
                           "cockpit_sync_enabled": True})
        catalog()
        warehouse.save_stores(list(scope.catalog()["stores"].values()))
        bound = sync_owner.binding()
        monkeypatch.setenv(sync_owner.OWNER_ENV, bound)
    try:
        yield bound
        assert security.current_user.get() is None and gateway.scheduled_read_check.get() is None
        assert cockpit_sync._read_state() == {"last_trigger": "old"}
        assert warehouse.stores() == {} and not gateway.recent_audit()
        assert not (tmp_path / "users/2/bi.sqlite3").exists()
    finally:
        security.current_user.reset(token)


def test_complete_windows_in_two_zones_and_first_closed_refresh(assigned, monkeypatch):
    # 美国刚结束夏令时，东京已跨日。用 UTC 同一时刻验证两个真实当地日期。
    now = datetime(2026, 11, 2, 15, 5, tzinfo=timezone.utc)
    monkeypatch.setattr(scope, "_today", lambda tz: now.astimezone(ZoneInfo(tz)).date())
    with personal():
        stores = scope.catalog(complete=True)["stores"]
        assert sync_owner.binding() == assigned
        plan = sync.completed_plan(stores, "USD", sync.backfill_days())
    assert len(set(plan)) == len(plan) == 180
    assert plan[0] == (7, "2026-11-02")
    assert (3, "2026-11-02") not in plan and (7, "2026-11-03") not in plan
    assert plan[-1] == (3, (date(2026, 11, 1) - timedelta(days=89)).isoformat())
    assert (7, (date(2026, 11, 2) - timedelta(days=90)).isoformat()) not in plan
    yesterday = date(2026, 11, 2)
    key = (7, yesterday.isoformat())
    first_closed = now.replace(minute=0).timestamp()
    states = {key: {"status": "ok", "currency": "USD", "synced_at": first_closed - 1}}
    monkeypatch.setattr(warehouse, "sync_states", lambda *args: states)

    def latest():
        return sync.plan([7], today=yesterday, days=1, cur="USD", closed_zone=ZoneInfo("Asia/Tokyo"),
                         now=now.timestamp())

    assert latest() == [key]
    states[key]["synced_at"] = first_closed
    assert latest() == []


def test_real_scheduler_writes_only_closed_days_after_catalog_expiry(assigned, monkeypatch):
    requests = []
    with personal():
        with gateway.connect() as db:
            db.execute("UPDATE lingxing_cache SET synced_at='2020-01-01T00:00:00+00:00'")
            db.commit()
        warehouse.replace_day(7, "2026-12-30", "USD", [])
        today = warehouse.sync_states([7], ["2026-12-30"])
    monkeypatch.setattr(scope, "_today", lambda tz: date(2026, 12, 30 if tz == "Asia/Tokyo" else 29))
    monkeypatch.setattr(sync, "backfill_days", lambda: 1)

    async def provider(route, params, *, acct, method):
        assert security.workspace_id() == 1 and acct.appid == "own"
        who = security.current_user.get()
        assert who["role"] == "user" and not who["permissions"] and who["personal_workspace"]
        if route != source.ROUTE:
            assert method == "GET" and route.endswith("/seller/lists")
            requests.append("directory")
            return {"code": 0, "data": STORES}
        requests.append((int(params["sid"]), params["start_date"]))
        row = dict.fromkeys(warehouse.SUM_METRICS, 0)
        row.update(sid=params["sid"], asin="B000000001", currency_code="USD")
        return {"code": 0, "data": {"total": 1, "list": [row]}}

    monkeypatch.setattr(api, "call", provider)
    assert asyncio.run(sync.scheduled_once()) == {"done": 2, "total": 2}
    assert requests == ["directory", (7, "2026-12-29"), (3, "2026-12-28")]
    with personal():
        states = warehouse.sync_states([3, 7], ["2026-12-28", "2026-12-30"])
        assert states.pop((7, "2026-12-30")) == today[7, "2026-12-30"]
        assert set(states) == set(requests[1:])
        assert all(row["rows"] == 1 for row in states.values())


@pytest.mark.parametrize("change", ["local", "remote", "bad", "empty", "identity", "directory",
                                    "extra", "config", "disabled", "provider"])
def test_never_falls_back_or_fetches_business_data(assigned, monkeypatch, change):
    calls = []

    async def provider(route, params, **kwargs):
        calls.append(route)
        return {"code": 0, "data": STORES}

    monkeypatch.setattr(api, "call", provider)
    with personal():
        if change == "local":
            users.set_linked_access(users.settings.tradeos_issuer, users.linked_subject(1, users.settings.tradeos_issuer), False)
        elif change == "remote":
            monkeypatch.setattr(tradeos, "task_account_active", lambda sub: False)
        elif change in ("bad", "empty", "identity"):
            value = {"bad": "tradeos:1", "empty": "", "identity": assigned.replace(":1:", ":2:")}[change]
            monkeypatch.setenv(sync_owner.OWNER_ENV, value)
        elif change == "directory":
            catalog([dict(STORES[0], seller_id="another", seller_account_id="west"), STORES[1]])
        elif change == "extra":
            catalog([*STORES, dict(STORES[1], sid=12)])
            monkeypatch.setattr(sync_owner.connection, "verify_catalog", fail_catalog)
        elif change == "config":
            hub_settings.save({"lingxing_openapi_appid": "changed"})
        elif change == "disabled":
            hub_settings.save({"bi_sync_enabled": False, "cockpit_sync_enabled": False})
        elif change == "provider":
            hub_settings.save({"lingxing_openapi_host": "https://other.test"})
    for run in (sync.scheduled_once, cockpit_sync.scheduled_once):
        with pytest.raises((sync_owner.Stopped, ValueError)):
            asyncio.run(run())
    assert not calls


async def fail_catalog():
    raise ValueError("cannot verify")


@pytest.mark.parametrize("event", ["wait", "return", "flag", "moved", "remote", "cancel"])
def test_inflight_change_never_replaces_a_day(assigned, monkeypatch, event):
    sent = []
    live = [True]
    monkeypatch.setattr(tradeos, "task_account_active", lambda sub: live[0])
    monkeypatch.setattr(sync_owner, "_RECHECK_SECONDS", 0)
    monkeypatch.setattr(sync, "backfill_days", lambda: 1)

    async def acquire(self):
        if event == "wait":
            users.set_linked_access(users.settings.tradeos_issuer, users.linked_subject(1, users.settings.tradeos_issuer), False)

    async def call(route, params, **kwargs):
        sent.append(route)
        if event == "return":
            users.set_linked_access(users.settings.tradeos_issuer, users.linked_subject(1, users.settings.tradeos_issuer), False)
        elif event == "flag":
            hub_settings.save({"bi_sync_enabled": False})
        elif event == "moved":
            catalog([dict(STORES[0], seller_id="another", seller_account_id="west"), STORES[1]])
        elif event == "remote":
            live[0] = False
        elif event == "cancel":
            raise asyncio.CancelledError
        return {"code": 0, "data": {"total": 0, "list": []}}

    monkeypatch.setattr(gateway._RateLimiter, "acquire", acquire)
    monkeypatch.setattr(api, "call", call)
    if event == "cancel":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(sync.scheduled_once())
    else:
        assert asyncio.run(sync.scheduled_once()) == {"skipped": "scope_changed"}
    assert sent == ([] if event == "wait" else [source.ROUTE])
    with personal():
        assert not sync.running()
        assert warehouse.sync_states([3, 7], ["2000-01-01", "2099-01-01"]) == {}


@pytest.mark.parametrize("failure", ["", "promo", "extra", "skipped", "ads", "old_promo", "old_ads"])
def test_board_prewarms_explicit_directory_in_private_state(assigned, monkeypatch, failure):
    calls = []

    async def promotions(*, sids, force):
        assert force and security.workspace_id() == 1
        assert cockpit_sync.status()["running"]
        with personal(2):
            assert not cockpit_sync.status()["running"]
        calls.append(("promo", sids))
        catalog()  # 另一任务只刷新时间，不应让同一目录失效。
        return {"freshness": {"stale": failure == "old_promo"},
                "scope": {"sids": sids}, "errors": ["test"] if failure == "promo" else [],
                "items": [{"sid": 66 if failure == "extra" else 7}]}

    async def ads(*, sids, days, ad_type, caller):
        assert caller == "cockpit_sync" and ad_type == "all" and security.workspace_id() == 1
        calls.append((days, sids))
        return {"cache_stale": failure == "old_ads",
                "scope": {"sids": [3], "skipped": [] if failure == "skipped" else [{"sid": 7}],
                          "store_count": 1}, "campaign_count": 5, "anomalies": [],
                "totals": {}, "prev_totals": {}, "coverage": [{"gaps": failure == "ads"}],
                "exchange": {"missing": {}}}

    monkeypatch.setattr(promotions_service, "board", promotions)
    monkeypatch.setattr(ads_board_service, "board", ads)
    assert asyncio.run(cockpit_sync.scheduled_once()) == 30
    with personal():
        state = cockpit_sync.status()
        assert state["last_result"]["ok"] is (not failure)
        assert not state["running"]
        assert calls[:2] == [("promo", [3, 7]), (7, [3, 7])]
        if failure in ("skipped", "ads", "old_ads"):
            assert state["ads_ready_at"] is None
        else:
            assert calls[-1] == (30, [3, 7])
            assert state["ads_ready_days"] == 30


def test_promo_wrong_sid_not_cached(assigned, monkeypatch):
    async def provider(route, params, **kwargs):
        return {"code": 0, "data": [{"sid": 9}]}

    monkeypatch.setattr(api, "call", provider)

    async def scenario():
        async with sync_owner.owner("cockpit_sync_enabled"):
            with pytest.raises(ValueError, match="店铺范围"):
                await lingxing_data.fetch_dataset("promo_listing", {"sids": [3, 7]}, force=True)
            assert not lingxing_data.latest_cached("promo_listing")

    asyncio.run(scenario())


def test_unconfigured_deployment_uses_existing_local_tasks(assigned, monkeypatch):
    calls = []

    async def run(*, trigger, owner):
        calls.append((security.workspace_id(), trigger, owner))

    monkeypatch.delenv(sync_owner.OWNER_ENV)
    monkeypatch.setattr(sync, "sync_once", run)
    monkeypatch.setattr(cockpit_sync, "sync_once", run)
    asyncio.run(sync.scheduled_once())
    asyncio.run(cockpit_sync.scheduled_once())
    assert calls == [(None, "scheduled", None)] * 2


def test_intervals_skip_overruns_without_catchup(monkeypatch):
    monkeypatch.setattr(sync_owner.time, "monotonic", lambda: 2081.0)
    monkeypatch.delenv(sync_owner.OWNER_ENV, raising=False)
    assert sync_owner.next_delay(2000, 1800) == 1800
    monkeypatch.setenv(sync_owner.OWNER_ENV, "assigned")
    assert sync_owner.next_delay(2000, 1800) == 1719
    assert sync_owner.next_delay(100, 600) == 419


def test_refresh_just_before_directory_expiry_and_reuse_new_stamp(assigned, monkeypatch):
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(minutes=29, seconds=59)

    calls = []

    async def renew():
        calls.append(security.workspace_id())
        catalog()

    monkeypatch.setattr(scope, "datetime", Later)
    monkeypatch.setattr(lingxing_data, "datetime", Later)
    monkeypatch.setattr(sync_owner.connection, "verify_catalog", renew)

    async def scenario():
        for flag in ("cockpit_sync_enabled", "bi_sync_enabled"):
            async with sync_owner.owner(flag) as job:
                assert sorted(job.stores) == [3, 7]
                job.check()

    asyncio.run(scenario())
    assert calls == [1]


def test_failed_refetch_keeps_closed_day_and_open_day_outside_batch(assigned, monkeypatch):
    with personal():
        stores = scope.catalog(complete=True)["stores"]
        closed = stores[3]["last_day"]
        local = date.fromisoformat(closed) + timedelta(days=1)
        before = datetime.combine(local, datetime.min.time(), ZoneInfo(stores[3]["tz"])).timestamp() - 1
        row = {**dict.fromkeys(warehouse.SUM_METRICS, 0), "asin": "B000000001", "amount": 23}
        for day in (closed, local.isoformat()):
            warehouse.replace_day(3, day, "USD", [row])
        with warehouse.connect() as db:
            db.execute("UPDATE bi_sync_days SET synced_at=? WHERE day=?", (before, closed))
            db.commit()

    async def fail(sid, day, cur, *, check):
        check()
        if sid == 3:
            assert day == closed
            raise ValueError("private upstream error")
        return []

    monkeypatch.setattr(source, "fetch_store_day", fail)
    monkeypatch.setattr(sync, "backfill_days", lambda: 1)
    asyncio.run(sync.scheduled_once())
    with personal():
        result = sync.current_state().progress
        assert result["retained"] == result["failed"] == [[3, closed]]
        assert "private upstream" not in result["last_error"]
        with warehouse.connect() as db:
            assert [tuple(r) for r in db.execute(
                "SELECT day, amount FROM bi_asin_daily WHERE sid=3 ORDER BY day"
            )] == [(closed, 23), (local.isoformat(), 23)]
        assert (3, closed) in sync.completed_plan(stores, "USD", 90)


@pytest.mark.parametrize("event", ["ok", "manual", "different_admin", "wrong_actor", "personal",
                                    "other_app", "wrong_site", "unbound", "off", "changed"])
def test_trial_uses_only_same_administrator_and_same_connection(assigned, monkeypatch, event):
    from app.core import host_access, marketplaces
    from app.core.config import settings
    monkeypatch.setattr(host_access, "settings", settings)
    monkeypatch.setattr(settings, "host_admin", host_access.binding(1, ISSUER, "other" if event == "different_admin" else "first"))
    hub_settings.save({"lingxing_enabled": True, "lingxing_profit_trial": event != "off",
                       "lingxing_openapi_appid": "own" if event != "other_app" else "other",
                       "lingxing_openapi_secret": "test"})
    stores = {row["sid"]: marketplaces.store_meta(row) for row in STORES}
    if event == "wrong_site":
        stores[3]["marketplace_id"] = "changed"
    if event == "unbound":
        monkeypatch.setenv(sync_owner.OWNER_ENV, "")
    caller = None
    if event in ("manual", "wrong_actor"):
        caller = {"role": "admin", "host_actor": "tradeos:1" if event == "manual" else "tradeos:2"}
    if event == "personal":
        caller = {"role": "user", "personal_workspace": True, "id": 1}
    async def check():
        async with sync_owner.trial_warehouse(stores) as job:
            assert event in ("ok", "manual", "changed")
            assert security.workspace_id() == 1 and job.uid == 1
            assert set(warehouse.stores()) == set(stores)
            if event == "changed":
                hub_settings.save({"bi_sync_enabled": False})
    token = security.current_user.set(caller)
    try:
        if event in ("ok", "manual"):
            asyncio.run(check())
        else:
            with pytest.raises(sync_owner.Stopped):
                asyncio.run(check())
        assert security.current_user.get() == caller
    finally:
        security.current_user.reset(token)
