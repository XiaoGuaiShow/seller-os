"""运营情报专用模板。全程使用本地样本，不访问外网或真实账户。"""
import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app.services import automation, ivyea_agent_service, schedules
from app.services.auto_reports import Ctx, briefing as b, model


def test_only_original_news_and_same_origin():
    sample = """
    <div><span>News_Amazon ∙ <time datetime="2026-12-15T12:00:00Z"></time></span>
    <button><a href="/discussions/t/first?ref=test">FBA new fee changes</a></button>
    <time datetime="2026-12-17T01:00:00Z"></time></div>
    <div><span>Other ∙ <time datetime="2026-12-16T12:00:00Z"></time></span>
    <button><a href="/discussions/t/bad">Updated fee changes</a></button></div>"""
    story, = b._index(b.FORUM, sample)
    assert story.date == datetime(2026, 12, 15, 20, tzinfo=b.CN)
    assert story.url == "https://sellercentral.amazon.com/discussions/t/first"
    assert not b._url(b.FORUM, "//example.org/redirect")
    page = '<main>News_Amazon <time datetime="2026-12-15T12:00:00Z"></time><h1>FBA new fee changes</h1>'
    assert "Terms" in b._article(story, page + "Terms " * 40 + "</main>")
    with pytest.raises(ValueError):
        b._article(story, page.replace("News_Amazon", "Other") + "Terms " * 40 + "</main>")


def test_history_time_budget_and_technical_noise():
    now = datetime(2026, 12, 17, 12, tzinfo=b.CN)
    old = b.Story("Seller Labs", "https://example.org/old", "FBA", now)
    rows = [old, b.Story("AWS ML", "/ml", "Amazon Bedrock AI", now),
            b.Story(b.FORUM, "/expired", "FBA", now - timedelta(hours=73)),
            b.Story(b.FORUM, "/future", "FBA", now + timedelta(hours=1))]
    rows.extend(b.Story(b.FORUM, f"/post/{n}", "FBA", now, "x" * 9000) for n in range(10))
    chosen, skipped, dropped = b._select(rows + rows, [{"body": f"[原文]({old.url})"}], now)
    assert skipped == [old.url] and dropped == 2 and len(chosen) == b.MAX_PAGES
    assert sum(len(x["节选"]) for x in b._excerpts(chosen)) <= b.TEXT_BUDGET
    sp = b._index(b.SP, "## 2026-12-16\nFirst\n## 2026-12-17\nNext")
    selected, skipped, _ = b._select(sp, [{"published_ids": [b._key(sp[0])]}], now)
    assert selected == [sp[1]] and skipped == [sp[0].url]
    old_sp = {"body": f"[更新]({sp[0].url})", "at": sp[0].date.timestamp()}
    selected, _, _ = b._select(sp, [old_sp, model.report("ok", "其他")], now)
    assert selected == [sp[1]]


def test_scheduled_news_no_actions_and_no_repeat(tmp_path, monkeypatch):
    monkeypatch.setattr(schedules, "_db_path", lambda: tmp_path / "schedules.sqlite3")
    schedules.init_db()
    task = schedules.create_task(name=b.NAME, cron="0 8 * * *", enabled=False, prompt=b.PROMPT,
                                 principal=schedules.settings.admin_user, role="admin")
    story = b.Story(b.FORUM, "https://sellercentral.amazon.com/news", "Test", datetime.now(b.CN), "Fact " * 80)
    old = model.report("act", "1 项待复核 · 上期", items=[model.item("old", "上期")],
                       body="### 上期\n\n原始内容\n\n建议核查：旧建议\n\n[原文](https://sellercentral.amazon.com/old)")
    old["published_ids"] = ["old"]
    rid = schedules._start_run(task["id"], "manual")
    schedules._finish_run(rid, task["id"], status="done", report=old)

    async def read(client, url):
        return ""

    calls = []

    def edit(payload):
        calls.append(payload)
        assert payload["plan_mode"] and payload["approval"] == "none" and payload["max_steps"] == 1
        assert not any(payload[k] for k in ("use_tools", "auto_skill", "inject_retrieval"))
        assert story.url not in payload["message"]
        assert "只写资讯" in payload["message"] and '"review"' not in payload["message"]
        entry = {"ids": [0], "title": "变更", "why": "费用变化", "check": "人工核对", "review": True}
        yield "final", {"session_id": "one", "ok": True, "text": json.dumps([entry])}

    monkeypatch.setattr(b, "SOURCES", {b.FORUM: "https://sellercentral.amazon.com/index"})
    monkeypatch.setattr(b, "_get", read)
    monkeypatch.setattr(b, "_index", lambda *args: [story])
    monkeypatch.setattr(ivyea_agent_service, "chat_stream_events", edit)
    from app.services import notify
    monkeypatch.setattr(notify, "send_sync", lambda *a, **kw: pytest.fail("unexpected push"))
    overview, = automation._custom_views({"tasks": [task]}, task["id"])
    assert overview["desc"] == b.DESCRIPTION
    assert overview["last"]["verdict"] == overview["runs"][0]["verdict"] == "ok"
    prev = automation.run_detail(rid)["report"]
    assert "原始内容" in prev["body"] and "旧建议" not in prev["body"]
    assert prev["items"] == [] and prev["verdict"] == "ok"
    assert schedules.get_run(rid)["report"] == old
    run = schedules.run_task_now(task, trigger="scheduled")
    assert run["status"] == "done" and len(calls) == 1 and run["session_id"] == "one"
    rep = run["report"]
    assert rep["verdict"] == "ok" and not (rep["items"] or rep["gone"] or rep["new_count"])
    assert "1 条资讯" in rep["headline"] and "人工核对" not in rep["body"]
    assert story.url in rep["body"] and "费用变化" in rep["body"] and str(story.date.date()) in rep["body"]
    assert len(rep["tables"][0]["rows"]) == 1
    assert not automation.run_detail(run["id"])["report"]["tables"]
    assert not schedules.get_task(task["id"])["enabled"]
    again = schedules.run_task_now(task, trigger="scheduled")["report"]
    assert len(calls) == 1 and again["verdict"] == "ok" and "暂无新增资讯" in again["headline"]
    assert again["evidence"]["skipped"] == [story.url]
    assert schedules.get_run(rid)["report"] == old


def test_template_scope_and_unrelated_task(monkeypatch):
    task = dict(id="custom", name=b.NAME, prompt=b.PROMPT, principal=schedules.settings.admin_user, role="admin")
    for change in ({"name": "另一个任务"}, {"prompt": "自定义"}, {"role": "member"}, {"principal": "other"},
                   {"workspace": "work"}, {"skill": "test"}):
        assert not b.matches({**task, **change})
    old = model.report("act", "待处理", items=[model.item("other", "其他")])
    monkeypatch.setattr(automation, "_runs", lambda *args: [dict(status="done", report=old)])
    view, = automation._custom_views({"tasks": [dict(task, prompt="自定义")]})
    assert view["last"]["verdict"] == "act" and view["desc"] == "自定义"


def test_bad_citations_and_non_official_advice():
    story = b.Story("Seller Labs", "https://www.sellerlabs.com/story", "Example", datetime.now(b.CN))
    entry = {"ids": [0], "title": "变更", "why": "示例", "check": "核对", "review": True}
    rep = b._render([entry], [story], [])
    assert rep["verdict"] == "ok" and rep["tables"] and not rep["items"]
    for invalid in (dict(entry, ids=[-1]), dict(entry, ids=[True]), dict(entry, why="https://fake.example")):
        with pytest.raises(model.EngineError):
            b._render([invalid], [story], [])


def test_missing_index_never_means_ok(monkeypatch):
    async def missing(*args):
        raise ValueError("no content")

    monkeypatch.setattr(b, "_get", missing)
    rep = asyncio.run(b.generate(Ctx(), {}, []))
    assert rep["verdict"] == "error" and any(b.FORUM in n for n in rep["notes"])


@pytest.mark.parametrize("length", [150, 450])
def test_do_not_cut_fee_conditions(length):
    story = b.Story(b.FORUM, "https://sellercentral.amazon.com/news", "Example", datetime.now(b.CN))
    why = "费用有变化。" + "甲" * length + "。符合条件才减免，门槛为5%。"
    entry = {"ids": [0], "title": "费用", "why": why}
    rep = b._render([entry], [story], [])
    assert why in rep["body"] and "建议核查" not in rep["body"] and not rep["items"]
    with pytest.raises(model.EngineError):
        b._render([entry, entry], [story], [])


def test_partial_sources_are_disclosed_without_review(monkeypatch):
    story = b.Story(b.FORUM, "https://sellercentral.amazon.com/news", "Example", datetime.now(b.CN), "text")

    async def read(client, url):
        if url == "missing":
            raise ValueError("missing")
        return "sample"

    monkeypatch.setattr(b, "SOURCES", {b.FORUM: "available", "Other": "missing"})
    monkeypatch.setattr(b, "_get", read)
    monkeypatch.setattr(b, "_index", lambda *args: [story])
    monkeypatch.setattr(b, "_edit", lambda data: ([dict(ids=[0], title="变化", why="公开资料")], "one"))
    rep = asyncio.run(b.generate(Ctx(), {}, []))
    assert rep["verdict"] == "ok" and "部分覆盖" in rep["headline"]
    assert "公开资料" in rep["body"] and not rep["items"]
    assert any("未读到" in n and "Other" in n for n in rep["notes"])
