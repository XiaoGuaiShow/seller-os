"""经营分析范围验收。只使用临时目录和内存中的网关替身。"""
from __future__ import annotations

import asyncio
import csv
import io
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers import bi
from app.services import automation, lingxing_data, lingxing_openapi, lingxing_service, seller_os_tools, store_accounts
from app.services.bi import query, scope, source, sync, warehouse

_site_date = scope._today
START, END = "2026-12-09", "2026-12-15"
ARGS = {"sids": [11, 22], "start": START, "end": END}
PREV = "2026-12-14"


def product(sid, amount=100, asin="B000000001"):
    return {**dict.fromkeys(warehouse.SUM_METRICS, 0), "sid": str(sid), "currency_code": "USD",
            "asin": asin, "amount": amount}


def page(*rows):
    return {"code": 0, "data": {"total": len(rows), "list": list(rows)}}


@pytest.fixture
def local(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(scope, "_today", lambda tz: date(2026, 12, 16))
    monkeypatch.setattr(sync, "_states", {})
    monkeypatch.setattr(sync, "_CALL_GAP_S", 0)
    monkeypatch.setattr(sync, "currency", lambda: "USD")
    monkeypatch.setattr(lingxing_openapi, "is_configured", lambda: True)
    monkeypatch.setattr(lingxing_openapi, "connection_state", lambda: {"ok": None})
    monkeypatch.setattr(lingxing_service, "is_master_enabled", lambda: True)
    monkeypatch.setattr(lingxing_openapi, "check_connection", lambda: pytest.fail("unexpected probe"))
    monkeypatch.setattr(lingxing_data, "fetch_dataset", lambda *a, **kw: pytest.fail("unexpected sellers call"))
    monkeypatch.setattr(store_accounts, "active", lambda: [
        store_accounts.Account("main", 0, "样本连接", "lingxing", "test.invalid", "fake", "fake")])
    rows = [{"sid": sid, "seller_id": f"seller{sid}", "name": f"样本{sid}", "marketplace_id": "ATVPDKIKX0DER"}
            for sid in (11, 22, 33)]
    lingxing_service.init_db()
    lingxing_data._cache_put("sellers", lingxing_data._params_hash("sellers", {}), {}, {"data": rows})
    calls, failures = [], {}

    async def fake(route, params, method, caller):
        assert method == "POST" and caller == "bi" and route == source.ROUTE
        assert params["start_date"] == params["end_date"] and params["currency_code"] == "USD"
        target = (int(params["sid"]), params["start_date"])
        calls.append((*target, params["offset"]))
        if target in failures:
            error = failures[target]
            if isinstance(error, Exception):
                raise error
            return error
        return page(product(target[0]))

    monkeypatch.setattr(lingxing_service, "call_openapi_read", fake)
    app = FastAPI()
    app.include_router(bi.router)
    app.dependency_overrides[bi.require_bi] = lambda: True
    with TestClient(app) as client:
        yield client, calls, failures, rows


def run(client, mode="missing", args=ARGS):
    body = dict(args, mode=mode)
    preview = client.post("/sync", json=body)
    assert preview.status_code == 200, preview.text
    batch = preview.json()
    if batch["total"]:
        res = client.post("/sync", json={**body, "preview_id": batch["preview_id"]})
        assert res.status_code == 200, res.text
        client.portal.call(lambda: asyncio.shield(sync.current_state().manual_task))
    return batch


def test_empty_preview_confirm_and_retry(local):
    client, calls, failures, _ = local
    state = client.get("/status").json()
    assert len(state["stores"]) == 3 and not state["enabled"]
    preview = client.post("/sync", json=ARGS).json()
    assert not calls and preview["total"] == 14 and not warehouse.stores()
    assert client.post("/sync", json={**ARGS, "sids": [33], "preview_id": preview["preview_id"]}).status_code == 400
    assert not calls
    run(client)
    assert set(calls) == {(sid, f"2026-12-{d:02}", 0) for sid in (11, 22) for d in range(9, 16)}
    assert len(calls) == 14 and not run(client)["total"] and len(calls) == 14
    assert not client.get("/status").json()["enabled"]
    old = warehouse.sync_states([11, 22], [START, END])
    failures[11, END] = TimeoutError()
    failures[22, START] = page(product(22, None))
    assert run(client, "refresh")["total"] == 14
    assert len(calls) == 28
    after = warehouse.sync_states([11, 22], [START, END])
    assert {k for k, v in after.items() if v["error"]} == set(failures)
    assert all(after[k]["synced_at"] == old[k]["synced_at"] for k in failures)
    assert query.totals(START, END, None)["amount"] == 1400
    assert client.post("/sync", json={**ARGS, "sids": [11, 33], "mode": "retry"}).status_code == 400
    failures.clear()
    assert run(client, "retry")["total"] == 2
    assert len(calls) == 30 and calls[-2:] == [(11, END, 0), (22, START, 0)]
    assert query.coverage(START, END, None)["complete"] == 14


def test_invalid_inputs_and_unscoped_entries(local, monkeypatch):
    client, calls, _, rows = local
    for body in ({}, {"enable": True}, *({**ARGS, **bad} for bad in [
            {"sids": x} for x in [[], [11, 11], [0], [-1], [True], ["11"], [44], [11, 100000011]]]),
            {**ARGS, "start": "2026-02-30"}, {**ARGS, "start": "2026-12-18"},
            {**ARGS, "end": "2099-01-01"}, {**ARGS, "mode": "bad"}):
        assert client.post("/sync", json=body).status_code in (400, 422)
    for endpoint in ("overview", "table", "export"):
        assert client.get(f"/{endpoint}?sids=bad,11").status_code == 400
        assert client.get(f"/{endpoint}?start=wrong").status_code == 400
    with pytest.raises(automation.StepError, match="经营分析"):
        asyncio.run(automation.run_now("bi_sync"))
    with pytest.raises(ValueError):
        asyncio.run(sync.sync_once(trigger="manual"))
    with pytest.raises(ValueError):
        asyncio.run(seller_os_tools._bi_query({"sids": "garbage"}))
    rows[0]["country"] = "加拿大"
    lingxing_data._cache_put("sellers", lingxing_data._params_hash("sellers", {}), {}, {"data": rows})
    assert client.post("/sync", json=ARGS).status_code == 400
    monkeypatch.setattr(lingxing_openapi, "connection_state", lambda: {"ok": False})
    assert client.post("/sync", json={**ARGS, "sids": [22]}).status_code == 400
    monkeypatch.setattr(lingxing_openapi, "connection_state", lambda: {"ok": None})
    with lingxing_service.connect() as conn:
        conn.execute("UPDATE lingxing_cache SET synced_at=?", ((datetime.now(timezone.utc)-timedelta(hours=2)).isoformat(),))
    assert client.get("/status").json()["catalog_error"] and not calls
    assert client.post("/sync", json={**ARGS, "sids": [22]}).status_code == 400
    assert not calls


@pytest.mark.parametrize("utc,last_day", [("2026-03-09T06:59", "2026-03-07"), ("2026-03-09T07:00", "2026-03-08"),
                                          ("2026-11-02T07:59", "2026-10-31"), ("2026-11-02T08:00", "2026-11-01")])
def test_business_day_boundary(local, monkeypatch, utc, last_day):
    client, calls, _, _ = local

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz == timezone.utc:
                return datetime.now(tz)
            return datetime.fromisoformat(utc + "+00:00").astimezone(tz)

    monkeypatch.setattr(scope, "_today", _site_date)
    monkeypatch.setattr(scope, "datetime", Clock)
    assert client.get("/status").json()["stores"][0]["last_day"] == last_day
    assert client.get("/overview").json()["end"] == last_day
    assert client.post("/sync", json={**ARGS, "start": last_day, "end": utc[:10]}).status_code == 400
    assert not calls


@pytest.mark.parametrize("bad", [{}, {"data": {"list": []}}, {"data": {"total": 2, "list": []}},
                                 page(product(22)), page(product(11, "NaN")), page(product(11, None)),
                                 page(product(11), product(11, 200)), page({**product(11), "date": START}),
                                 page({**product(11), "currency_code": "CNY"}), page(None)])
def test_bad_response_preserves_success(local, bad):
    client, calls, failures, _ = local
    warehouse.replace_day(11, END, "USD", [product(11, 321)])
    failures[11, END] = bad
    run(client, "refresh", {"sids": [11], "start": END, "end": END})
    assert len(calls) == 1
    assert query.totals(END, END, [11])["amount"] == 321
    assert query.coverage(END, END, [11])["days"][0]["state"] == "retained"


def test_duplicates_empty_and_pagination(local, monkeypatch):
    client, calls, failures, _ = local
    args = {"sids": [11], "start": END, "end": END}
    failures[11, END] = page(product(11), product(11))
    run(client, "missing", args)
    assert query.totals(END, END, [11])["amount"] == 100
    monkeypatch.setattr(source, "PAGE", 1)
    failures[11, END] = {"data": {"total": 2, "list": [product(11, 777)]}}
    run(client, "refresh", args)
    assert calls[-1][2] == 1 and query.totals(END, END, [11])["amount"] == 100
    failures[11, END] = page()
    run(client, "retry", args)
    assert query.coverage(END, END, [11])["complete"] == 1
    assert query.totals(END, END, [11])["amount"] == 0


def test_shared_coverage_and_missing_asin(local):
    client, calls, _, _ = local
    for sid in (11, 22):
        warehouse.replace_day(sid, PREV, "USD", [product(sid)])
    warehouse.replace_day(11, END, "USD", [product(11)])
    args = {"sids": "11,22", "start": END, "end": END}
    ov = client.get("/overview", params=args).json()
    ai = asyncio.run(seller_os_tools._bi_query(args))
    assert ov["totals"]["amount"] == ai["totals"]["amount"] == 100
    assert ov["coverage"] == ai["coverage"] and not ov["coverage"]["comparable"]
    assert "prev" not in ov and "movers" not in ai
    assert "delta_pts" not in asyncio.run(seller_os_tools._bi_margin_diagnosis(args))
    table = client.get("/table", params=args).json()
    assert "amount_delta" not in table["rows"][0]
    assert table["rows"][1]["pending"] and "amount_prev" not in table["rows"][1]
    text = client.get("/export", params=args).content.decode("utf-8-sig")
    row = next(csv.DictReader(io.StringIO(text)))
    assert row["完整店铺日"] == "1/2" and row["销售额环比"] == "" and row["销售额（USD）"] == "100.0"
    warehouse.replace_day(22, END, "USD", [product(22, 100)])
    assert client.get("/overview", params=args).json()["prev"]["totals"]["amount"] == 200
    warehouse.replace_day(22, PREV, "USD", [product(22), product(22, 50, "B000000002")])
    warehouse.replace_day(22, END, "USD", [product(22, 0)])
    ov = client.get("/overview", params=args).json()
    assert [r["amount_change"] for r in ov["movers"]["down"]] == [-1.0]
    rows = client.get("/table", params=args).json()["rows"]
    assert len(rows) == 3 and rows[-1]["pending"] and rows[-1]["amount"] is None
    assert "待核" in client.get("/export", params=args).content.decode("utf-8-sig")
    assert "待核" in asyncio.run(seller_os_tools._bi_margin_diagnosis(args))["summary"]
    assert not calls


def test_concurrent_confirmation_and_interruption(local, monkeypatch):
    client, calls, _, _ = local
    body = {**ARGS, "preview_id": client.post("/sync", json=ARGS).json()["preview_id"]}
    gate = asyncio.Event()

    async def disconnect(route, params, **kwargs):
        calls.append(params["sid"])
        await gate.wait()
        monkeypatch.setattr(lingxing_openapi, "connection_state", lambda: {"ok": False})
        raise lingxing_service.LingXingError("连接中断")

    monkeypatch.setattr(lingxing_service, "call_openapi_read", disconnect)
    try:
        assert client.post("/sync", json=body).status_code == 200
        assert client.post("/sync", json=body).status_code == 409
        assert client.portal.call(sync.sync_once)["skipped"] == "running"
    finally:
        client.portal.call(gate.set)
    client.portal.call(lambda: asyncio.shield(sync.current_state().manual_task))
    progress = client.get("/status").json()["progress"]
    assert calls == ["11"] and progress["failed"] == [[11, END]]
    assert len(progress["unattempted"]) == 13 and progress["done"] == 1
    assert progress["scope"]["sids"] == [11, 22]


def test_bound_to_account_and_currency(local, monkeypatch):
    client, calls, _, rows = local
    preview = client.post("/sync", json=ARGS).json()
    monkeypatch.setattr(sync, "currency", lambda: "CNY")
    assert client.post("/sync", json={**ARGS, "preview_id": preview["preview_id"]}).status_code == 400
    monkeypatch.setattr(sync, "currency", lambda: "USD")
    original = store_accounts.active()[0]
    extra = store_accounts.Account("other", 1, "样本二", "lingxing", "test.invalid", "fake2", "fake2")
    monkeypatch.setattr(store_accounts, "active", lambda: [original, extra])
    other = {**rows[0], "erp_account": "other", "sid": store_accounts.to_global(extra, 11)}
    catalog = [{**row, "erp_account": "main"} for row in rows] + [other]
    lingxing_data._cache_put("sellers", lingxing_data._params_hash("sellers", {}), {}, {"data": catalog})
    assert client.post("/sync", json={**ARGS, "preview_id": preview["preview_id"]}).status_code == 400
    assert client.post("/sync", json={**ARGS, "sids": [11, other["sid"]]}).status_code == 400
    selected = client.post("/sync", json={**ARGS, "sids": [other["sid"]]}).json()["stores"][0]
    assert selected["real_sid"] == 11 and selected["erp_account"] == "other"
    catalog[-1]["erp_account"] = "main"
    lingxing_data._cache_put("sellers", lingxing_data._params_hash("sellers", {}), {}, {"data": catalog})
    assert client.post("/sync", json={**ARGS, "sids": [other["sid"]]}).status_code == 400
    assert not calls


def test_currency_and_history_only(local, monkeypatch):
    client, calls, _, _ = local
    warehouse.replace_day(11, END, "CNY", [product(11, 700)])
    warehouse.replace_day(22, END, "USD", [product(22, 100)])
    args = {"start": END, "end": END, "sids": "11,22"}
    ov = client.get("/overview", params=args).json()
    assert ov["totals"]["amount"] == 100 and ov["coverage"]["days"][0]["state"] == "other_currency"
    assert "prev" not in ov
    assert client.get("/table", params={**args, "compare": False}).json()["rows"][0]["amount"] == 100
    assert "700.0" not in client.get("/export", params=args).content.decode("utf-8-sig")
    assert asyncio.run(seller_os_tools._bi_query(args))["totals"]["amount"] == 100
    monkeypatch.setattr(sync, "currency", lambda: "CNY")
    assert client.get("/overview", params=args).json()["totals"]["amount"] == 700
    assert not calls


def test_default_period_uses_common_closed_day(local, monkeypatch):
    client, calls, _, _ = local
    # 即使目录过期，历史报表仍可用已保存的站点，不能由此授权手动同步。
    warehouse.save_stores([{"sid": 11, "country": "美国"}, {"sid": 22, "country": "UK"}])
    monkeypatch.setattr(lingxing_openapi, "is_configured", lambda: False)
    monkeypatch.setattr(scope, "_today", lambda tz: date(2026, 12, 16 if tz == "America/Los_Angeles" else 17))
    status = client.get("/status").json()
    assert status["catalog_error"] and not any(s.get("verified") for s in status["stores"])
    assert [s["last_day"] for s in status["stores"]] == [END, "2026-12-16"]
    for ids, last in [("", END), ("11,22", END), ("11", END), ("22", "2026-12-16")]:
        res = client.get("/overview", params={"sids": ids}).json()
        assert res["end"] == last and res["start"] == str(date.fromisoformat(last) - timedelta(days=29))
        assert asyncio.run(seller_os_tools._bi_query({"sids": ids}))["end"] == last
    assert client.post("/sync", json=ARGS).status_code == 400
    assert not calls


def test_detail_store_and_export_match_page(local):
    client, calls, _, _ = local
    warehouse.replace_day(11, END, "USD", [product(11, 53), product(11, 38, "B000000002")])
    warehouse.replace_day(22, END, "USD", [product(22, 33)])
    args = {"sids": "11,22", "start": END, "end": END, "q": "B000000002", "compare": False}
    for dim, desc, expected in [("store", False, [33, 91]), ("store", True, [91, 33]), ("asin", True, [38])]:
        params = {**args, "dim": dim, "desc": desc}
        data = client.get("/table", params=params).json()
        assert [r["amount"] for r in data["rows"]] == expected
        export = client.get("/export", params=params).content.decode("utf-8-sig")
        assert [float(r["销售额（USD）"]) for r in csv.DictReader(io.StringIO(export))] == expected
    assert not calls


def test_export_ascending_and_missing_last(local):
    client, _, _, _ = local
    warehouse.replace_day(11, END, "USD", [product(11, 53), product(11, 38, "B000000002")])
    warehouse.replace_day(11, PREV, "USD", [product(11, 20, "B000000003")])
    export = client.get("/export", params={"start": END, "end": END, "sids": "11", "desc": False})
    rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
    assert [r["销售额（USD）"] for r in rows] == ["38.0", "53.0", ""]
    assert "待核" in rows[-1]["状态"]


def test_unknown_market_requires_dates_and_preserves_history(local, monkeypatch):
    client, calls, _, _ = local
    monkeypatch.setattr(lingxing_openapi, "is_configured", lambda: False)
    warehouse.save_stores([{"sid": 11, "country": "未知"}])
    warehouse.replace_day(11, END, "USD", [product(11, 53)])
    assert client.get("/overview").status_code == 400
    assert client.get("/table", params={"end": "0001-01-01"}).status_code == 400
    assert automation._facts_report("bi_sync", {"bi_sync_enabled": True})["verdict"] == "error"
    args = {"start": START, "end": END}
    assert client.get("/overview", params=args).json()["totals"]["amount"] == 53
    assert not calls
