"""Execution-history store tests (skill_runs) + param substitution."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from app.services import skill_runs
from app.services import skill_tools as st


@pytest.fixture
def execute(monkeypatch, tmp_path):
    from app.services import ivyea_agent_service as agent

    monkeypatch.setattr(skill_runs, "STUDIO_ROOT", tmp_path)
    monkeypatch.setattr(st.agent_skills, "skill_dir", lambda name: "")
    monkeypatch.setattr(agent, "ensure_available", lambda: {"available": True})

    def run(upstream, runtime=""):
        detail = SimpleNamespace(name="test/report", content_body="任务", frontmatter={"tool": {"runtime": runtime}})
        monkeypatch.setattr(st.skill_repo, "get_skill", lambda name: detail)
        monkeypatch.setattr(agent, "chat_stream_events", lambda payload: iter(upstream))

        async def collect():
            return [ev async for ev in st.run_events(detail.name, {}, "tester")]

        events = asyncio.run(collect())
        runs = skill_runs.list_runs(detail.name)
        assert len(runs) <= 1
        return events, skill_runs.get_run(detail.name, runs[0]["id"]) if runs else None

    return run


@pytest.mark.parametrize("tokens", [[], ["草稿", "草稿"]])
def test_final_replaces_preview_and_preserves_citations(execute, tokens):
    # 最终答案内有意重复的段落、引用编号、空白都要原样交付。
    text = "正文 [K4]\n\n正文 [K4]\n\n引用知识：\n- [K4] [K15](https://example.org/doc)\n"
    events, run = execute([
        *(("token", {"text": t}) for t in tokens),
        ("final", {"ok": True, "text": text}),
        ("token", {"text": "迟到的片段"}),
    ])
    assert [e["type"] for e in events] == ["phase", *(["token"] * len(tokens)), "done"]
    assert [e["text"] for e in events[1:-1]] == tokens
    assert events[-1]["text"] == run["output"] == text
    assert events[-1]["run_id"] == run["id"] and run["status"] == "done"
    assert events[-1]["provider"] == run["provider"] == "ivyea-agent"


@pytest.mark.parametrize("end", [
    [],
    [("error", {"detail": "失败"}), ("final", {"text": "迟到的结果"})],
    [("cancelled", {"ok": True, "text": "草稿"})],
    [("final", {"ok": True, "cancelled": True, "text": "草稿"})],
    [("final", {"ok": False, "text": "草稿"})],
    [("final", {"text": "  "})],
    [("final", {"text": ["异常"]})],
])
def test_incomplete_agent_run_never_publishes_preview(execute, end):
    events, run = execute([("token", {"text": "草稿"}), *end])
    assert [e["type"] for e in events] == ["phase", "token", "error"]
    assert run["error"] == events[-1]["detail"] and run["error"]
    assert run["status"] == "error" and not run["output"]


def test_final_still_delivered_when_history_unavailable(execute, monkeypatch):
    def fail(**kwargs):
        raise OSError("history unavailable")

    monkeypatch.setattr(skill_runs, "record_run", fail)
    events, run = execute([("final", {"text": "正文"})])
    assert events[-1]["type"] == "done" and events[-1]["text"] == "正文"
    assert events[-1]["run_id"] is None and run is None


def test_llm_only_keeps_incremental_output(execute, monkeypatch):
    from app.services import ai_synthesis_service

    async def stream(prompt):
        yield "brain", "甲"
        yield "brain", "乙"

    monkeypatch.setattr(ai_synthesis_service, "stream_text", stream)
    events, run = execute([], "llm-only")
    assert [e["text"] for e in events if e["type"] == "token"] == ["甲", "乙"]
    assert events[-1]["type"] == "done" and "text" not in events[-1]
    assert run["status"] == "done" and run["output"] == "甲乙"


def _rec(name="amazon/keyword-report", output="hello world", status="done"):
    return skill_runs.record_run(
        skill_name=name, user="tester", params={"keyword": "yoga mat"},
        output=output, provider="deepseek", runtime="llm-only",
        status=status, started_at=time.time(), elapsed_s=1.2, error=None,
    )


def test_record_list_get_delete():
    rec = _rec()
    assert rec["id"]
    assert rec["skill_name"] == "amazon/keyword-report"

    runs = skill_runs.list_runs("amazon/keyword-report")
    assert len(runs) == 1
    # list view is a summary: preview, no full output key
    assert "output" not in runs[0]
    assert runs[0]["preview"].startswith("hello")

    full = skill_runs.get_run("amazon/keyword-report", rec["id"])
    assert full["output"] == "hello world"

    assert skill_runs.delete_run("amazon/keyword-report", rec["id"]) is True
    assert skill_runs.get_run("amazon/keyword-report", rec["id"]) is None


def test_retention_prune(monkeypatch):
    monkeypatch.setattr(skill_runs, "_MAX_PER_SKILL", 2)
    for i in range(4):
        skill_runs.record_run(
            skill_name="cat/prune-me", user="t", params={}, output=f"run{i}",
            provider="deepseek", runtime="llm-only", status="done",
            started_at=time.time() + i, elapsed_s=0.1,
        )
    runs = skill_runs.list_runs("cat/prune-me")
    assert len(runs) == 2  # capped


def test_get_run_rejects_path_escape():
    assert skill_runs.get_run("x", "../../etc/passwd") is None
    assert skill_runs.delete_run("x", "..") is False


def test_fill_params():
    body = "针对 {{keyword}} 在 {{site}} 生成报告"
    out = st._fill_params(body, {"keyword": "mat", "site": "US"})
    assert out == "针对 mat 在 US 生成报告"
