"""Offline protocol, provider and paid-option contracts."""
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from app.services import custom_source_mcp as mcp
from app.services import sellersprite_service as seller
from app.services.selection import source_xiyou, sources


@pytest.mark.asyncio
@pytest.mark.parametrize("modern", [False, True])
async def test_handshake_and_pagination(modern):
    seen = []

    def reply(request):
        body = json.loads(request.content)
        method = body["method"]
        seen.append(method)
        assert request.url.query == b"" and request.headers["secret-key"] == "test"
        if method == "initialize":
            if modern:
                return httpx.Response(400, json={"id": 0, "error": {
                    "code": -32022, "data": {"supported": [mcp.MODERN_VERSION]}}})
            return httpx.Response(200, json={"id": 0, "result": {"protocolVersion": "2025-06-18"}},
                                  headers={"Mcp-Session-Id": "session"})
        if modern:
            assert request.headers["Mcp-Method"] == method
            assert body["params"]["_meta"][mcp.VERSION_KEY] == mcp.MODERN_VERSION
        else:
            assert request.headers["Mcp-Session-Id"] == "session"
            assert request.headers["Mcp-Protocol-Version"] == "2025-06-18"
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/call":
            if modern:
                assert request.headers["Mcp-Name"] == "asin_list"
            data = {"structuredContent": {"data": {"items": []}}}
        elif body["params"].get("cursor"):
            data = {"tools": [{"name": "second"}]}
        else:
            data = {"tools": [{"name": "first"}], "nextCursor": "p2"}
        event = json.dumps({"id": body["id"], "result": data})
        return httpx.Response(200, text='data: {"method":"notifications/progress"}\n\ndata: ' + event)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        state = {"client": client, "cfg": seller.config("test"), "seq": 0}
        await mcp._initialize(state)
        assert [t["name"] for t in await mcp.list_tools(state)] == ["first", "second"]
        assert await mcp.call_tool(state, "asin_list", {}) == {"data": {"items": []}}
    assert seen.count("tools/call") == 1 and seen.count("tools/list") == 2
    assert seen.count("notifications/initialized") == int(not modern)


@pytest.mark.asyncio
async def test_cursor_loop_is_not_a_success():
    async def repeated(_):
        return {"tools": [], "nextCursor": "repeated"}
    with pytest.raises(mcp.CustomSourceError, match="重复"):
        await mcp.collect_pages(repeated)


@pytest.mark.asyncio
async def test_seller_v2_market_and_pipelines(monkeypatch):
    asin = "B012345678"
    seen = set()
    replies = {
        "asin_list": {"items": [{"asin": "incorrect", "monthlySales": 99},
                                {"asin": asin, "monthlySales": 0, "reviewCount": 0, "price": 12}]},
        "asin_detail": {"items": [{"asin": asin, "categoryId": "1:2", "categoryPath": ["Mats"]}]},
        "asin_sales_trend": {"series": {"childSales": [{"date": "2026-08", "value": 7}],
                                        "parentSales": [{"date": "2026-09", "value": 0}]}},
        "keyword_asin_list": {"items": [{"keyword": "mats"}]},
        "keyword_trend": {"series": {"searchVolume": [{"date": "2026-10", "value": 0}]}},
        "keyword_aba_trend": {"series": {"abaRank": []}},
        "keyword_batch_info": {"items": [{"keyword": "mats", "searchVolume": 0, "purchaseVolume": 0,
                                          "bid": 1, "avgPrice": 23}]},
        "keyword_related_list": {"items": [{"keyword": "matting", "ppcBid": 1, "purchaseVolume": 0}]},
        "category_search": {"items": [{"name": "Mats", "categoryId": "1:2"}]},
        "category_top_list": {"items": [{"asin": asin, "sales": 0, "reviews": 0, "avgPrice": 15}]},
        "category_report_detail": {"totalSales": 0, "periodEnd": "2026-09-30"},
    }

    @asynccontextmanager
    async def session(cfg):
        assert cfg["url"].endswith("/v2/mcp")
        yield {}

    async def call(_, tool, args):
        assert args["marketplace"] == "UK" and "month" not in args
        if tool.startswith("category_") and tool != "category_search":
            assert args["categoryId"] == "1:2"
        seen.add(tool)
        return {"data": replies[tool], "billing": {}}

    async def progress(*args):
        pass

    monkeypatch.setattr(seller, "_key", lambda: "demo")
    monkeypatch.setattr(mcp, "session", session)
    monkeypatch.setattr(mcp, "call_tool", call)
    assert not (await seller.asin_pipeline(asin, "GB", progress))[1]
    assert not (await seller.keyword_pipeline("mats", "GB", progress))[1]
    assert (await seller.home_asin_pulse(asin, "GB"))["est_sales"] == 0
    assert (await seller.home_asin_pulse("B000000000", "GB"))["error"]
    assert (await seller.home_keyword_pulse("mats", "GB"))["detail"]["searchVolume"] == 0
    assert (await seller.home_keyword_pulse("another", "GB"))["detail"] is None
    assert (await seller.home_keyword_extends("mats", "GB"))[0][0]["evidence_sales"] == 0
    assert await seller.home_keyword_purchase_evidence("mats", "GB") == 0
    assert (await seller.home_category(asin, "GB"))["summary"]["avg_price"] == 15
    assert (await seller.home_category("mats", "GB", "keyword"))["summary"]["total_sales"] == 0
    assert (await seller.home_market_metrics("mats", "GB"))["total_sales"] == 0
    assert (await seller.home_product_trend_series(asin, "GB"))[0] == [("2026-09-01", 0)]
    assert (await seller.home_keyword_trend_series("mats", "GB"))[0] == [("2026-10-01", 0)]
    assert seen == seller.REQUIRED_TOOLS


@pytest.mark.asyncio
async def test_xiyou_opt_in_and_bounded_calls():
    class Session:
        schema = {"properties": {"country": {}, "asin": {}}}
        calls = []

        async def input_schema(self, tool):
            assert tool == "get_asin_reviews"
            return self.schema

        async def many(self, jobs):
            self.calls.extend(jobs)
            return [({"reviews": [{"rating": 1, "content": "bad fit"}, {"stars": 4, "content": "good"},
                                  {"stars": 2}, {"asin": "other", "body": "wrong", "stars": 2}]}, None)]
    session = Session()
    opts = ("asin_reviews",)
    assert await source_xiyou.XiyouSelection(session).voc(["a"], "US") == ([], [])
    selected = source_xiyou.XiyouSelection(session, opts)
    assert (await selected.voc(["a"], "US"))[1] and not session.calls
    session.schema["properties"]["page_size"] = {"type": "integer"}
    items, errors = await selected.voc(["a", "a"], "US")
    assert not errors and len(session.calls) == 1 and session.calls[0][1]["page_size"] == 10
    assert "bad fit" in items[0]["summary"] and "wrong" not in items[0]["summary"]
    assert items[0]["topics"][0]["negative"] == 1
    base = sources.estimate_cost({"voc_top": 3}, "xiyou")
    assert sources.estimate_cost({"voc_top": 3, "options": opts}, "xiyou") == base + 15


def test_sync_preserves_unrelated_entries_and_hides_headers(tmp_path, monkeypatch):
    from app.services import agent_mcp, hermes_config_sync
    monkeypatch.setenv("IVYEA_HOME", str(tmp_path))
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {
        "sellersprite": {"command": "python", "args": ["old"], "env": {"SELLERSPRITE_KEY": "old"}},
        "sif_mcp": {"headers": {"Authorization": "old", "Accept": "application/json"}},
        "custom": {"command": "local"}}}))
    hermes_config_sync.sync_agent_mcp({"sellersprite_key": "new", "sif_key": "second"})
    servers = json.loads(path.read_text())["mcpServers"]
    assert "old" not in path.read_text() and servers["custom"] == {"command": "local"}
    assert agent_mcp._redact(servers["sellersprite"])["headers"] == {"secret-key": "***"}
    assert servers["sif_mcp"]["headers"]["Accept"] == "application/json"


def test_capability_is_readonly_and_current(monkeypatch):
    from app.services import agent_mcp, ivyea_agent_service, skill_architect
    monkeypatch.setattr(ivyea_agent_service, "availability", lambda: {"available": True})
    server = {"name": "market", "trusted": True, "spec": {"readOnly": False}}
    monkeypatch.setattr(agent_mcp, "list_servers", lambda: [server])
    assert not skill_architect._detect_capabilities()["mcp_ready"]
    server["spec"]["readOnly"] = True
    assert skill_architect._detect_capabilities()["mcp_ready"]
    monkeypatch.setattr(ivyea_agent_service, "availability", lambda: {"available": False})
    assert not skill_architect._detect_capabilities()["mcp_ready"]


@pytest.mark.asyncio
async def test_lingxing_discovery_paginates_and_never_replays(monkeypatch):
    from app.services import lingxing_service as lx
    methods = []

    def handle(request):
        assert request.headers["X-Mcp-Key"] == "demo"
        msg = json.loads(request.content)
        method = msg["method"]
        methods.append(method)
        if method == "initialize":
            return httpx.Response(400, json={"id": msg["id"], "error": {"code": -32020}})
        assert request.headers["MCP-Protocol-Version"] == mcp.MODERN_VERSION
        if method == "server/discover":
            res = {"supportedVersions": [mcp.MODERN_VERSION]}
        elif method == "tools/list":
            res = {"tools": [{"name": "read_a"}], "nextCursor": "p2"}
            if "cursor" in msg["params"]:
                res = {"tools": [{"name": "read_b"}]}
        else:
            return httpx.Response(429, text="rate limited")
        return httpx.Response(200, json={"id": msg["id"], "result": res})

    factory = httpx.AsyncClient
    monkeypatch.setattr(lx, "_url", lambda: "https://example.test/mcp")
    monkeypatch.setattr(lx, "_key", lambda: "demo")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: factory(transport=httpx.MockTransport(handle), **kw))
    async with lx._McpSession(rate_limited=False) as session:
        assert len(await session.list_tools()) == 2
        with pytest.raises(lx.LingXingError, match="429"):
            await session.call_tool("read_a", {})
    assert methods == ["initialize", "server/discover", "tools/list", "tools/list", "tools/call"]


@pytest.mark.asyncio
async def test_probe_verifies_v2_names_without_charging(monkeypatch):
    from app.services import settings_test

    @asynccontextmanager
    async def fake(cfg):
        assert cfg["auth"]["name"] == "secret-key"
        yield {}

    entries = [{"name": "keyword_research"}]

    async def directory(_):
        return entries

    monkeypatch.setattr(mcp, "session", fake)
    monkeypatch.setattr(mcp, "list_tools", directory)
    assert not (await settings_test._probe_sellersprite("demo"))["ok"]
    # 工具发现实际返回的 MCP 名称，独立于被测代码。文档中的点号名不能通过。
    names = ("asin_detail asin_list asin_sales_trend category_report_detail category_search "
             "category_top_list keyword_aba_trend keyword_asin_list keyword_batch_info "
             "keyword_related_list keyword_trend").split()
    entries[:] = [{"name": t.replace("_", ".")} for t in names]
    assert not (await settings_test._probe_sellersprite("demo"))["ok"]
    entries[:] = [{"name": t} for t in names]
    got = await settings_test._probe_sellersprite("demo")
    assert got["ok"] and "业务权限待验证" in got["detail"]


@pytest.mark.asyncio
async def test_legacy_managed_sif_header_only_on_official_host():
    cfg = {"id": "sif-mcp", "url": "https://mcp.sif.com/mcp", "handshake": False,
           "auth": {"mode": "bearer", "value": "demo"}}
    async with mcp.session(cfg) as state:
        headers = mcp._headers(state["cfg"])
        assert headers["secret-key"] == "demo" and "Authorization" not in headers
    assert cfg["auth"]["mode"] == "bearer"
    async with mcp.session({**cfg, "url": "https://example.test/mcp"}) as state:
        assert mcp._headers(state["cfg"])["Authorization"] == "Bearer demo"


def test_market_price_band_boundaries_zero_and_absent_values():
    rows = [{"price": price, "est_sales": sales}
            for price, sales in [(1, 0), (2, 7), (3, None), (None, 11)]]
    bands = seller._price_bands(rows, buckets=2)
    assert [(b["count"], b["sales"]) for b in bands] == [(1, 0), (2, 7)]
    assert seller._price_bands([rows[0], rows[-1]])[0]["sales"] == 0
    assert seller._price_bands(rows[2:])[0]["sales"] is None
