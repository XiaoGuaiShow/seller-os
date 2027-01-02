"""产品线判断，真实试用入口使用隔离网关和临时仓，覆盖同店跨父体与只读回放。"""

from copy import deepcopy
from datetime import timedelta

import pytest

from app.services import lingxing_lines as lines, lingxing_brief as brief, lingxing_research as research
from app.services.bi import warehouse
from test_lingxing_restock import A, P, scenario as _scenario, enabled as _enabled, store as _store, product, analyze
from test_lingxing_brief import sample, stock_line

scenario, enabled, store = _scenario, _enabled, _store
B, Q = "EXAMPLE002", "PARENT0002"


def stock(asin, parent, qty, age):
    return dict(
        stock_line(asin),
        parent_asin=parent,
        category_id=31,
        category_name="演示类目",
        afn_fulfillable_quantity=qty,
        total_fulfillable_quantity=qty,
        afn_inbound_working_quantity=0,
        inv_age_0_to_90_days=qty - age,
        inv_age_91_to_180_days=0,
        inv_age_181_to_270_days=age,
        inv_age_271_to_365_days=0,
        inv_age_365_plus_days=0,
    )


def line_inputs():
    card = sample()
    port = card["portfolio"]
    port["parents"][Q] = dict(port["parents"][P], parent=Q)
    port["children"][B] = dict(port["children"][A], parent_asin=Q)
    periods = {
        A: {
            "v": [30, 34, 20],
            "sales": [120, 136, 80],
            "p": [5, 10, -3],
            "ads": 7,
            "settled": 10,
            "in_stock": False,
            "normal": True,
        },
        B: {
            "v": [1, 3, 1],
            "sales": [15, 30, 15],
            "p": [1, 2, 1],
            "ads": 0,
            "settled": 4,
            "in_stock": True,
            "normal": True,
        },
    }
    return card, [stock(A, P, 0, 0), stock(B, Q, 50, 49)], periods


def classify(card, raw, periods, prior=None):
    lines.collect(card, raw, periods, "sample", prior)
    b = {}
    lines.publish({"101": card}, b)
    return b.get("product_lines", [])


def test_coverage_groups_live_variants_without_borrowing_sold_out_demand():
    c, rows, periods = line_inputs()
    (l,) = classify(c, rows, periods)
    assert (l["members"], l["parents"], l["stock"], l["units"], l["profit"]) == (2, 2, 50, 89, 16)
    assert l["strategy"] == lines.EXIT and "30.0 个" in str(l["evidence"]) and "仍有" in l["counterpoint"]
    previous = deepcopy(c)
    assert not classify(c, rows, periods, ("sample", previous))[0].get("previous")
    c["end"] = "2026-11-16"
    assert lines.EXIT in classify(c, rows, periods, ("sample", previous))[0]["previous"]
    previous["owner"]["seller"] = "other"
    assert not classify(c, rows, periods, ("sample", previous))[0].get("previous")
    previous["owner"] = c["owner"]
    previous["line_snapshot"]["31"]["members"].pop(B)
    assert not classify(c, rows, periods, ("sample", previous))[0].get("previous")


@pytest.mark.parametrize(
    "defect",
    [
        "age",
        "null",
        "share",
        "parent",
        "duplicate",
        "category",
        "missing",
        "incomplete",
        "hold",
        "gap",
        "inactive",
        "supply",
    ],
)
def test_reject_overconfident_exit(defect):
    c, rows, periods = line_inputs()
    if defect == "age":
        rows[1]["inv_age_181_to_270_days"] = 1
    if defect == "null":
        rows[1]["afn_fulfillable_quantity"] = None
    if defect == "share":
        rows[1]["share_type"] = 2
    if defect == "parent":
        rows[1]["parent_asin"] = P
    if defect == "duplicate":
        rows.append(deepcopy(rows[0]))
    if defect == "category":
        rows[0]["category_name"] = "其他路径"
    if defect == "missing":
        periods[A] = None
    if defect == "incomplete":
        periods[B]["in_stock"] = False
    if defect == "hold":
        c["portfolio"]["parents"][P]["hold"] = True
    if defect == "gap":
        c["portfolio"]["revision_gap"] = "历史不齐"
    if defect == "inactive":
        periods[A]["v"][-1] = 0
    if defect == "supply":
        periods[B]["v"][-1] = 9
    result = classify(c, rows, periods)
    assert all(item["strategy"] not in (lines.EXIT, lines.GROW) for item in result)
    if defect in ("null", "share"):
        assert result[0]["stock"] is None
    if defect == "missing":
        assert result[0]["profit"] is None and result[0]["units"] is None
    if defect == "category":
        assert not result and c["line_gap"]


def test_site_isolation_when_category_matches_and_foreign_rows_rejected():
    c, rows, periods = line_inputs()
    rows[1]["sid"] = 202
    with pytest.raises(ValueError):
        classify(c, rows, periods)
    rows[1]["sid"] = 101
    classify(c, rows, periods)
    other = deepcopy(c)
    other["sid"] = 202
    other["owner"] = {"sid": "202"}
    for r in rows:
        r["sid"] = 202
    rows[1]["share_type"] = 1
    classify(other, rows, periods)
    b = {}
    lines.publish({"101": c, "202": other}, b)
    assert [(l["sid"], l["stock"]) for l in b["product_lines"]] == [(101, 50), (202, None)]


@pytest.mark.parametrize(
    "p,v,expect",
    [
        ([1, 3, 7], [1, 2, 3], lines.GROW),
        ([3, 3, 3], [1, 2, 3], lines.KEEP),
        ([1, 1, -1], [3, 2, 1], lines.REPAIR),
        ([3, 3, 3], [0, 0, 0], lines.WATCH),
        ([-1, -2, -3], [1, 2, 1], lines.EXIT),
    ],
)
def test_five_directions(p, v, expect):
    c, rows, periods = line_inputs()
    hist = periods[B]
    hist.update(v=v, p=p, settled=sum(p))
    del periods[A]
    del c["portfolio"]["children"][A]
    (l,) = classify(c, [stock(B, Q, 50, 49) if expect == lines.EXIT else stock(B, Q, 3, 0)], periods)
    assert l["strategy"] == expect


@pytest.mark.parametrize("fault", ["none", "invalid", "excess", "no_ref", "claims", "conservative", "missing_history"])
def test_read_only_chain_and_model_limits(store, enabled, scenario, monkeypatch, fault):
    for i in range(90):
        x = product(A, P, 5 if i >= 30 else -1)
        x.update(volume=0 if i < 6 else 3, afn_fulfillable_quantity=0 if i < 6 else 5, gross_profit=1)
        y = product(B, Q, 1)
        y.update(volume=int(i == 10), afn_fulfillable_quantity=50, gross_profit=1)
        warehouse.replace_day(
            101, str(store.day - timedelta(days=i)), "USD", [x, y] if i != 65 or fault != "missing_history" else [x]
        )
    orig = brief.gateway.call_openapi_read
    scenario["stock"].update(stock(A, P, 0, 0))

    async def read(route, args, **kw):
        if route == brief._STOCK:
            return {"code": 0, "data": {"list": [scenario["stock"], stock(B, Q, 50, 48)], "total": 2}}
        return await orig(route, args, **kw)

    monkeypatch.setattr(brief.gateway, "call_openapi_read", read)
    proposal = enabled.replies[1]["judgments"][0]
    proposal.update(
        strategy=lines.EXIT,
        reason="存量款积压且主力款近期亏损。",
        sources=["supply", "trend", "line"],
        verdict="暂缓补货",
        advice="先核实主力款利润。",
        finding="变体销售分化。",
    )
    if fault == "invalid":
        proposal["strategy"] = lines.GROW
    if fault == "excess":
        proposal["verdict"] = "小批量补货"
    if fault == "claims":
        proposal["advice"] = "建议下批补货。"
    if fault == "no_ref":
        proposal["sources"].remove("line")
    if fault == "conservative":
        proposal["strategy"] = lines.WATCH
    run, rep, path = analyze(store)
    b = rep["brief"]
    assert not b["decisions"] and not store.writes and not run["proposals"]
    assert len(enabled.requests) == 2 and all(
        "演示类目" not in req.prompt and A not in req.prompt for req in enabled.requests
    )
    assert store.host.get(path).json()["report"]["brief"] == b
    (line,) = b["product_lines"]
    if fault == "missing_history":
        assert line["strategy"] == lines.WATCH and line["profit"] is None
        return
    focus = b["tracking"][0]
    assert focus["restock"]["verdict"] == "暂缓补货"
    assert line["strategy"] == (lines.WATCH if fault == "conservative" else lines.EXIT)
    assert line["strategy"] in focus["line_context"]
    assert "产品线选项" in enabled.requests[1].prompt
    assert line["source"] == ("model" if fault in ("none", "conservative") else "rules")
    if fault == "none":
        scope = run["scope"]
        snapshot = scope["stores"][0]["line_snapshot"]["31"]
        snapshot["members"][B] = P
        replay = deepcopy(b)
        replay["product_lines"] = [deepcopy(snapshot["line"])]
        research.attach(scope, replay)
        assert replay["product_lines"][0]["source"] == "rules"
