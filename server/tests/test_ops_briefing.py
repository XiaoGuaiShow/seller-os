"""运营情报专用模板。全程使用本地样本，不访问外网或真实账户。"""
import asyncio
import json
from datetime import datetime, timedelta

import pytest

from app.services import ivyea_agent_service, schedules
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
    selected, _, _ = b._select(sp, [{"published_ids": [b._key(sp[0])]}], now)
    assert [s.known for s in selected] == [False, True]


def test_manual_report_no_tools_and_legacy_followup(tmp_path, monkeypatch):
    monkeypatch.setattr(schedules, "_db_path", lambda: tmp_path / "schedules.sqlite3")
    schedules.init_db()
    task = schedules.create_task(name=b.NAME, cron="0 8 * * *", enabled=False, prompt=b.PROMPT,
                                 principal=schedules.settings.admin_user, role="admin")
    story = b.Story(b.FORUM, "https://sellercentral.amazon.com/news", "Test", datetime.now(b.CN), "Fact " * 80)
    old = model.report("ok", "上期", body=f"[原文]({story.url})")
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
        entry = {"ids": [0], "title": "变更", "why": "费用变化", "check": "人工核对", "review": True}
        yield "final", {"session_id": "one", "ok": True, "text": json.dumps([entry])}

    monkeypatch.setattr(b, "SOURCES", {b.FORUM: "https://sellercentral.amazon.com/index"})
    monkeypatch.setattr(b, "_get", read)
    monkeypatch.setattr(b, "_index", lambda *args: [story])
    monkeypatch.setattr(ivyea_agent_service, "chat_stream_events", edit)
    run = schedules.run_task_now(task)
    assert run["status"] == "done" and len(calls) == 1 and run["session_id"] == "one"
    rep = run["report"]
    assert rep["verdict"] == "act" and rep["new_count"] == 0
    item, = rep["items"]
    assert item["streak"] == 2 and not item["is_new"]
    assert item["actions"] == [model.link(b.FORUM + "原文", story.url)]
    assert not schedules.get_task(task["id"])["enabled"]
    assert schedules.get_run(rid)["report"] == old


def test_bad_citations_and_non_official_advice():
    story = b.Story("Seller Labs", "https://www.sellerlabs.com/story", "Example", datetime.now(b.CN))
    entry = {"ids": [0], "title": "变更", "why": "示例", "check": "核对", "review": True}
    rep = b._render([entry], [story], None, {}, [])
    assert rep["verdict"] == "ok" and rep["tables"] and not rep["items"]
    for invalid in (dict(entry, ids=[-1]), dict(entry, ids=[True]), dict(entry, why="https://fake.example")):
        with pytest.raises(model.EngineError):
            b._render([invalid], [story], None, {}, [])


def test_missing_index_never_means_ok(monkeypatch):
    async def missing(*args):
        raise ValueError("no content")

    monkeypatch.setattr(b, "_get", missing)
    rep = asyncio.run(b.generate(Ctx(), {}, []))
    assert rep["verdict"] == "error" and any(b.FORUM in n for n in rep["notes"])


@pytest.mark.parametrize("length", [150, 450])
def test_do_not_cut_fee_conditions(length):
    story = b.Story(b.FORUM, "https://sellercentral.amazon.com/news", "Example", datetime.now(b.CN))
    check = "运营核对适用条件。" + "甲" * length + "。符合条件才减免，门槛为5%。"
    entry = {"ids": [0], "title": "费用", "why": "费用有变化。", "check": check, "review": True}
    rep = b._render([entry], [story], None, {}, [])
    assert check in rep["body"]
    card = rep["items"][0]["why"]
    assert len(card) <= 400 and card.endswith("。")
    assert ("展开全文" if length > 400 else "门槛为5%") in card
