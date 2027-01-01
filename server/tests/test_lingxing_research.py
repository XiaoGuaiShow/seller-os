"""只读研判的边界用隔离服务和真实周检入口验证。"""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from copy import deepcopy

import pytest

from app.core import hub_settings
from app.services import lingxing_research as research, sync_owner, lingxing_automation as auto
from app.services.agent_backends import ivyea
from app.services.agent_backends.protocol import AgentError, TextRequest
from test_ad_profit_specialist import analyze, store as _store

store = _store


class Model:
    def __init__(self):
        self.requests = []
        self.replies = [
            {"plan": [{"id": "C1", "tools": ["trend", "ads"]}]},
            {
                "judgments": [
                    {
                        "id": "C1",
                        "finding": "父体出现亏损，先核对费用。",
                        "advice": "保留现有预算。",
                        "risk": "当前缺少长期证据。",
                        "review": "下期再查同期毛利。",
                        "sources": ["trend"],
                    }
                ]
            },
        ]

    def isolated_model(self):
        return "trial-text"

    async def generate(self, req):
        self.requests.append(req)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        yield json.dumps(reply, ensure_ascii=False)


@pytest.fixture
def enabled(store, monkeypatch):
    stop = int(time.time()) + 600
    hub_settings.save({"lingxing_profit_trial": True, "lingxing_profit_trial_until": stop})
    monkeypatch.setenv(research._SWITCH, str(stop))
    monkeypatch.setattr(research.inventory_data, "connection", lambda: "conn")
    backend = Model()
    monkeypatch.setattr(research.registry, "current", lambda: backend)

    @asynccontextmanager
    async def verified(stores):
        yield object()

    monkeypatch.setattr(sync_owner, "trial_warehouse", verified)
    return backend


def test_run_persist_replay_and_cost_gate(store, enabled):
    run, report, path = analyze(store)
    brief = report["brief"]
    info = brief["analysis"]
    assert info["status"] == "complete", info
    assert info["calls"] == info["limit"] == 2 and info["reads"] == 2
    assert "未调用模型" not in str(report["notes"])
    case = brief["tracking"][0]
    assert case["judgment"]["sources"][0].startswith(research._TOOLS["trend"])
    assert store.host.get(path).json()["report"]["brief"] == brief
    assert not run["proposals"] and not store.writes and not store.prompts
    assert all(
        not req.retrieval
        and req.isolated
        and "EXAMPLE" not in req.prompt
        and "example-seller" not in req.prompt
        and "Sandbox" not in req.prompt
        for req in enabled.requests
    )
    clone = deepcopy(brief)
    clone["tracking"][0].pop("judgment")
    clone["tracking"][0]["sid"] = 202
    research.attach(run["scope"], clone)
    assert "judgment" not in clone["tracking"][0]
    clone["tracking"][0]["sid"] = case["sid"]
    clone["tracking"][0]["item_ids"] = []
    research.attach(run["scope"], clone)
    assert "judgment" not in clone["tracking"][0]
    assert analyze(store)[1]["brief"]["analysis"]["status"] == "skipped"
    assert len(enabled.requests) == 2


@pytest.mark.parametrize("condition", ["expired", "disabled", "wrong_trial", "personal", "no_sync", "budget", "write"])
def test_trial_fences(store, enabled, monkeypatch, condition):
    if condition == "disabled":
        monkeypatch.delenv(research._SWITCH)
    elif condition == "expired":
        stop = int(time.time()) - 1
        monkeypatch.setenv(research._SWITCH, str(stop))
        hub_settings.save({"lingxing_profit_trial_until": stop})
    elif condition == "wrong_trial":
        monkeypatch.setenv(research._SWITCH, "1")
    elif condition == "budget":
        monkeypatch.setattr(research.budget, "auto_tasks_paused", lambda: True)
    elif condition == "write":
        hub_settings.save({"lingxing_operate_enabled": True})
    elif condition == "personal":
        monkeypatch.setattr(research, "connection_key", lambda: None)
    elif condition == "no_sync":

        @asynccontextmanager
        async def empty(stores):
            yield None

        monkeypatch.setattr(sync_owner, "trial_warehouse", empty)
    run, report, _ = analyze(store)
    assert not run["proposals"] and not store.writes and not enabled.requests
    assert report["brief"].get("analysis", {}).get("calls", 0) == 0


@pytest.mark.parametrize(
    "problem", ["tool", "foreign", "numbers", "claim", "quota", "partial", "repeat", "timeout", "off"]
)
def test_invalid_paths_keep_the_report_without_retry(store, enabled, problem, monkeypatch):
    plan = enabled.replies[0]["plan"][0]
    row = enabled.replies[1]["judgments"][0]
    if problem == "tool":
        plan["tools"] = ["trend", "putSpTarget"]
    elif problem == "foreign":
        row["sources"] = ["C2.trend"]
    elif problem == "numbers":
        row["finding"] = "亏损 98765 元"
    elif problem == "claim":
        row["advice"] = "已下单。"
    elif problem == "repeat":
        enabled.replies[0]["plan"].append(plan.copy())
    elif problem == "quota":
        enabled.replies[0] = AgentError("model", "secret", kind="quota")
    elif problem == "timeout":
        enabled.replies[0] = TimeoutError()
    elif problem == "partial":
        plan["tools"] = ["trend", "after"]
    else:

        async def changing(*args):
            monkeypatch.delenv(research._SWITCH)
            return "数据", {"profit": 1}

        monkeypatch.setattr(research, "_read", changing)
    run, report, _ = analyze(store)
    b = report["brief"]
    assert b["analysis"]["status"] == ("partial" if problem == "partial" else "unavailable")
    assert len(enabled.requests) == (2 if problem in {"partial", "numbers", "claim", "foreign"} else 1)
    assert bool(b["tracking"][0].get("judgment")) == (problem == "partial")
    assert not store.writes and not run["proposals"] and "secret" not in str(b)
    assert auto.get_run(run["id"])["status"] == "done"


def test_history_exact_and_minimal():
    memo = {"key": "k", "asin": "A", "run": "prior", "ids": ["i"], "pnl": -5, "title": "期末缺货", "review": "复查可售"}
    card = {"sid": 1, "inquiry": {"prior": {"p": memo}}}
    case = {"parent": "p", "asin": "A", "repeat": True, "key": "k"}
    record = {
        "item_id": "i",
        "run_id": "lx:prior",
        "sid": "1",
        "parent": "p",
        "asin": "A",
        "verdict": "wrong",
        "note": "secret",
    }
    result = research._prior(card, case, [record, dict(record, sid="2"), dict(record, run_id="lx:x")])
    assert result["原诊断人工反馈"] == ["wrong"] and "secret" not in str(result)
    assert not research._prior(card, dict(case, repeat=False), [record])


def test_adapter_no_tools_memory_or_retrieval(monkeypatch):
    async def ready(*, isolated):
        assert isolated
        return "local", {}

    async def read(client, url, payload, headers):
        assert not any(payload[k] for k in ("use_tools", "inject_retrieval", "persist"))
        assert payload["no_memory"] and payload["plan_mode"] and payload["max_steps"] == 1
        yield "token", {"text": "ok"}

    backend = ivyea.IvyeaBackend()
    monkeypatch.setattr(backend, "_ready", ready)
    monkeypatch.setattr(ivyea, "_sse", read)

    async def collect():
        return [s async for s in backend.generate(TextRequest("test", isolated=True))]

    assert asyncio.run(collect()) == ["ok"]


@pytest.mark.parametrize("fault", ["wrong_shop", "unknown_asin", "many_skus", "ok"])
def test_shipping_evidence_restricted_to_verified_store(store, enabled, monkeypatch, fault):
    enabled.replies[0]["plan"][0]["tools"] = ["trend", "shipments"]

    async def read(catalog, today):
        assert catalog == {"101"}
        row = {
            "sid": 202 if fault == "wrong_shop" else 101,
            "asin": "" if fault == "unknown_asin" else "EXAMPLE001",
            "msku": "SENSITIVE_SKU",
            "status": "SHIPPED",
            "sent": 17,
            "received": 3,
            "shipment": "private-shipment",
        }
        return [row, dict(row, msku="other")] if fault == "many_skus" else [row]

    monkeypatch.setattr(research.inventory_data, "shipments", read)
    run, rep, _ = analyze(store)
    dossier = json.loads(enabled.requests[1].prompt.splitlines()[-1])["C1"]
    assert ("shipments" in dossier["evidence"]) == (fault == "ok")
    if fault == "ok":
        assert dossier["evidence"]["shipments"]["非取消或删除的匹配行数"] == 1
    assert "SENSITIVE_SKU" not in str(enabled.requests) and "private-shipment" not in str(run["scope"]["research"])
    assert not store.writes and rep["brief"]["analysis"]["calls"] == 2


def test_scope_and_plan_requirements(store, enabled, monkeypatch):
    scope = {
        "trial": True,
        "trial_until": hub_settings.get("lingxing_profit_trial_until"),
        "diagnostic_only": True,
        "verified_sync": True,
    }
    monkeypatch.setattr(research.security, "workspace_id", lambda: 11)
    with pytest.raises(research.Stop):
        research._guard(scope, "conn")
    with pytest.raises(ValueError):
        research._parse_plan([{"id": "C2", "tools": ["stock", "trend"]}], {"C1", "C2"}, ["C1"])
