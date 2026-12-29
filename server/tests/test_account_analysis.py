"""个人分析接入签名会话，模型和数据源均使用本地确定性替身。"""
import asyncio
import json
from contextlib import asynccontextmanager
from io import BytesIO

import pytest
from openpyxl import load_workbook

from app.core import hub_settings, security
from app.services import ad_audit, ai_synthesis_service as ai, asin_audit, ivyea_agent_service
from app.services import personal_analysis, sorftime_service as sorftime
from app.services.agent_backends import registry
from app.services.selection import engine
import test_account_business
from test_account_business import owner

clients = test_account_business.clients

SOURCE = "/api/amazon/source"
ASIN = "B001TEST01"
CSV = """Campaign Name,Customer Search Term,Impressions,Clicks,Spend,Orders,Sales
owner-1,test,100,20,12.5,2,45
"""


@pytest.fixture
def isolated(clients, monkeypatch, tmp_path):
    def blocked(*a, **k):
        pytest.fail("调用了共享工具或主机配置")

    monkeypatch.setattr(asin_audit, "AUDIT_ROOT", tmp_path / "amazon-audits")
    monkeypatch.setattr(ad_audit, "AD_AUDIT_ROOT", tmp_path / "ad-audits")
    monkeypatch.setattr(asin_audit, "_job_locks", {})
    monkeypatch.setattr(ivyea_agent_service, "chat_available", lambda: True)
    monkeypatch.setattr(registry.builtin(), "run_task", blocked)
    monkeypatch.setattr(ivyea_agent_service, "ensure_available", blocked)
    monkeypatch.setattr(ai, "synthesize_native", blocked)
    hub_settings.save({"sorftime_key": "deployment-only"})
    for i, c in enumerate(clients[:2], 1):
        assert c.get(SOURCE).json() == {"configured": False}
        for extra in ("url", "owner", "role"):
            r = c.put(SOURCE, json={"key": f"private-{i}", extra: "bad"})
            assert r.status_code == 400 and "private-" not in r.text
        assert c.put(SOURCE, json={"key": f"private-{i}"}).json() == {"configured": True}
        with owner(i):
            assert f"private-{i}" not in hub_settings._path().read_text()
            assert sorftime._url() == f"https://mcp.sorftime.com?key=private-{i}"

    @asynccontextmanager
    async def mock_client():
        assert sorftime.api_key() == f"private-{security.workspace_id()}"
        yield object()

    async def query(client, tool, args, call_id):
        uid = security.workspace_id()
        assert uid in (1, 2) and sorftime.api_key() == f"private-{uid}"
        return {"doc": {}, "data": {"asin": ASIN, "title": f"owner-{uid}", "credit_left": uid}}

    async def generate(prompt, *, inject_retrieval):
        uid = security.workspace_id()
        assert not inject_retrieval and f"owner-{uid}" in prompt
        assert f"owner-{3-uid}" not in prompt and "private-" not in prompt
        assert "deployment-only" not in prompt and str(tmp_path) not in prompt
        if "8-sheet workbook" in prompt:
            return json.dumps({"actions": [{"action": "核对花费"}], "negatives": {},
                               "boost": {}, "budget_redistribution": {}, "checklist": {}})
        return f"owner-{uid} 报告\n\n```json\n{{}}\n```"

    monkeypatch.setattr(sorftime, "_make_client", mock_client)
    monkeypatch.setattr(sorftime, "_call_tool", query)
    monkeypatch.setattr(ai, "generate_text", generate)
    return clients


def test_analysis_gate_and_keys(isolated):
    a, b, admin = isolated
    assert admin.get(SOURCE).status_code == 200
    assert a.get("/api/skill-tools/pinned").status_code == 403
    assert a.get("/api/ivyea-agent/chat/sessions").status_code == 403
    assert a.get("/api/selection/config").json()["credit_left"] == 1
    assert b.get("/api/selection/config").json()["credit_left"] == 2
    assert a.post("/api/selection/discover", json={"source": "xiyou", "query": "abc"}).status_code == 400
    assert a.post("/api/amazon/audit/start", json={"asin": ASIN, "runner": "claude"}).status_code == 400
    sources = a.get("/api/amazon/audit/sources").json()["sources"]
    assert [s["id"] for s in sources] == ["sorftime"]
    deep = [k for k in a.get("/api/insight/kinds").json()["kinds"] if k["key"].startswith("deep_")]
    assert len(deep) == 5 and all([s["id"] for s in k["sources"]] == ["sorftime"] for k in deep)
    for extra in ({"source": "helium10"}, {"agent": "model/private:paid"}, {"agent": "claude"}):
        assert a.post("/api/insight/estimate", json={"kind": "deep_keyword",
                      "params": {"keyword": "desk", **extra}}).status_code == 400
    assert a.post("/api/insight/estimate", json={"kind": "deep_keyword",
                  "params": {"keyword": "desk", "source": "sorftime"}}).status_code == 200
    assert a.delete(SOURCE).json() == {"configured": False}
    assert a.post("/api/amazon/audit/start", json={"asin": ASIN}).status_code == 400
    assert b.get(SOURCE).json() == {"configured": True}
    assert sorftime.api_key() == "deployment-only"


def test_two_simultaneous_audits_and_export(isolated):
    a, b, admin = isolated

    async def scenario():
        with owner(1):
            first = await asin_audit.start_job(ASIN, "US", "full")
            assert asin_audit.is_busy()
        with owner(2):
            assert not asin_audit.is_busy() and not asin_audit.cancel_job(first.job_id)
            second = await asin_audit.start_job(ASIN, "US", "full")
        for uid, job in enumerate([first, second], 1):
            with owner(uid):
                await asyncio.wait_for(asin_audit.audit_lock().acquire(), 5)
                asin_audit.audit_lock().release()
                assert job.status == "done", job.error
        return first, second

    first, second = asyncio.run(scenario())
    path = "/api/amazon/audit/" + first.job_id
    assert "owner-1" in a.get(path).text and "owner-1" in a.get(path + "/download?fmt=md").text
    for c in (b, admin):
        assert c.get(path).status_code == c.get(path + "/download?fmt=md").status_code == 404
        assert c.delete(path).status_code == 404
    assert "owner-2" in b.get("/api/amazon/audit/" + second.job_id).text
    assert a.get(path).status_code == 200


@pytest.mark.parametrize("mode", ["report", "xlsx_plan"])
def test_uploaded_ads_stay_local(isolated, mode):
    a, b, admin = isolated
    up = a.post("/api/ad-audit/upload", files={"file": ("SP_example.csv", CSV.encode(), "text/csv")})
    assert up.status_code == 200
    job_id = up.json()["job_id"]
    mixed = a.post("/api/ad-audit/upload", data={"job_id": job_id, "marketplace": "UK"},
                   files={"file": ("SP_uk.csv", CSV.encode(), "text/csv")})
    assert mixed.status_code == 400 and "站点" in mixed.text
    body = {"job_id": job_id, "asin": ASIN, "goal": "profit", "output_mode": mode}
    path = "/api/ad-audit/" + job_id
    for c in (b, admin):
        assert c.post("/api/ad-audit/start", json=body).status_code == 404
        assert c.get(path).status_code == 404

    async def scenario():
        with owner(1):
            job = await ad_audit.start_job(**body)
            await asyncio.wait_for(asin_audit.audit_lock().acquire(), 6)
            asin_audit.audit_lock().release()
            assert job.status == "done", job.error
    asyncio.run(scenario())
    url = path + "/download?fmt=" + ("xlsx" if mode == "xlsx_plan" else "md")
    assert b.get(url).status_code == 404
    result = a.get(url)
    assert result.status_code == 200
    if mode == "report":
        assert "owner-1" in result.text
    else:
        wb = load_workbook(BytesIO(result.content), read_only=True)
        assert len(wb.sheetnames) == 8 and ASIN in wb.worksheets[0]["A1"].value
        assert "原币" in wb.worksheets[0]["B4"].value
        assert "21天" not in wb.worksheets[5]["A3"].value
        assert "原币" in wb.worksheets[5]["B4"].value
        assert "未跨报告去重" in wb.worksheets[0]["A1"].value
        wb.close()


def test_selection_cancel_and_legacy_stream(isolated):
    a, b, _ = isolated

    async def scenario():
        with owner(1):
            task = asyncio.create_task(asyncio.Event().wait())
            engine._tasks[security.business_job_key("same")] = task
        with owner(2):
            assert not engine.cancel("same")
            assert "owner-2" in await personal_analysis._generate("test", {"product": "owner-2"})
        with owner(1):
            assert engine.cancel("same")
            engine._tasks.pop(security.business_job_key("same"))
            with pytest.raises(asyncio.CancelledError):
                await task
    asyncio.run(scenario())
    r = a.post("/api/deep-analysis/reviews", json={"asin": ASIN})
    assert "owner-1" in r.text
    with owner(2):
        from app.services import deep_analysis
        assert deep_analysis.list_history() == []

def test_personal_plan_no_denominator_no_shared_defaults(tmp_path):
    from types import SimpleNamespace

    job = SimpleNamespace(asin=ASIN, goal="profit", marketplace="UK", product_notes="", protected_keywords=[])
    sources = []
    for ad_type in ["SP", "SB"]:
        file = tmp_path / f"{ad_type}_same.csv"
        csv = CSV.replace("owner-1,test,100,20,12.5,2,45", "=same,=term,100,20,12.5,0,0")
        if ad_type == "SB":
            csv = csv.replace("Customer Search Term", "Search Term")
        file.write_text(csv)
        sources.append(({"file_name": file.name}, file))
    _, summary = personal_analysis._parse_reports(job, sources, ad_audit._bundled_script)
    text = json.dumps({"actions": [{"action": "=A1"}], "negatives": {},
                       "boost": {}, "budget_redistribution": {}, "checklist": {}})
    root = tmp_path / "plan"
    personal_analysis._write_plan(job, summary, text, root, ad_audit._bundled_script)
    wb = load_workbook(root / "plan.xlsx", read_only=True)
    try:
        sheet = wb.worksheets[0]
        assert {sheet["A5"].value, sheet["A6"].value} == {"SP · =same", "SB · =same"}
        for row in (5, 6, 7):
            assert sheet[f"D{row}"].value == sheet[f"E{row}"].value == "—"
        for ws in wb:
            for cells in ws.iter_rows():
                for cell in cells:
                    assert cell.data_type != "f"
                    assert not any(s in str(cell.value) for s in ("21天", "trail cam", "($)"))
    finally:
        wb.close()
