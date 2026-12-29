"""个人检索、记忆、只读报表。所有数据源及模型均为隔离的假数据。"""
from app.core import security
from app.services import ai_synthesis_service as ai, brain_files, personal_knowledge as pk
import test_account_reports
from test_account_reports import API, BODY

accounts = test_account_reports.accounts
stores = test_account_reports.stores
business = test_account_reports.business

MEMORY = "/api/brain/memory"
SEARCH = "/api/brain/search"
FILE = "/api/brain/file"
THREADS = "/api/brain/chat/sessions"


def thread(client, mode="general"):
    sid = client.post(THREADS, json={"mode": mode}).json()["session"]["id"]
    return THREADS + "/" + sid


def test_memory_is_explicit_private_and_versioned(accounts, tmp_path, monkeypatch):
    login, _ = accounts
    a, b = login(1), login(2)
    assert login(None).get(MEMORY).status_code == 401
    assert login("admin").get(MEMORY).status_code == 403
    empty = a.get(MEMORY)
    assert "no-store" in empty.headers["cache-control"]
    before = empty.json()
    assert before["text"] == ""
    update = {**before, "text": "始终先列本币"}
    assert a.put(MEMORY, json={**update, "uid": 2}).status_code == 422
    saved = a.put(MEMORY, json=update).json()
    assert saved["text"] == update["text"] and saved["revision"] != before["revision"]
    assert a.put(MEMORY, json=before).status_code == 409
    assert a.put(MEMORY, json={**saved, "text": "x" * 2001}).status_code == 422
    assert b.get(MEMORY).json() == before
    assert a.post(SEARCH, json={"query": update["text"]}).json()["items"] == []
    prompts = []

    def llm(prompt, *, inject_retrieval):
        assert inject_retrieval is False
        prompts.append((security.workspace_id(), prompt))
        return "好的"

    monkeypatch.setattr(ai, "generate_text_sync", llm)
    for client in (a, b, a):
        assert client.post(thread(client) + "/messages", json={"content": "分析销售额"}).status_code == 200
    assert [i for i, text in prompts if update["text"] in text] == [1, 1]
    assert a.put(MEMORY, json={**saved, "text": ""}).json() == before
    assert a.post(thread(a) + "/messages", json={"content": "分析销售额"}).status_code == 200
    assert update["text"] not in prompts[-1][1]
    path = tmp_path / "users/1/chat-memory.txt"
    assert not path.exists()
    path.symlink_to(tmp_path / "users/2/chat-memory.txt")
    assert a.get(MEMORY).status_code == 403 and a.put(MEMORY, json=update).status_code == 403
    assert not path.resolve().exists()


def test_semantic_evidence_is_verbatim_scoped_and_opt_in(accounts, monkeypatch):
    login, _ = accounts
    a, b = login(1), login(2)
    query = {"mode": "semantic", "query": "顾客不满意如何处理"}
    assert login("admin").post(SEARCH, json=query).status_code == 400
    assert b.post(SEARCH, json=query).json()["sampled"] == 0
    prompts = []
    path = "notes/faq.md"

    def rank(prompt, *, inject_retrieval):
        assert inject_retrieval is False
        uid = security.workspace_id()
        prompts.append((uid, prompt))
        if prompt.startswith("语义检索"):
            return "[0,0]"
        return "请核对退货流程"

    monkeypatch.setattr(ai, "generate_text_sync", rank)
    for uid, client in [(1, a), (2, b)]:
        content = f"第{uid}家店退换货细则"
        assert client.put(FILE, json={"path": path, "content": content}).status_code == 200
        assert client.post(SEARCH, json={"query": query["query"]}).json()["items"] == []
        assert len(prompts) == (uid - 1) * 3
        res = client.post(SEARCH, json=query).json()
        assert len(res["items"]) == res["total"] == res["sampled"] == 1
        hit = res["items"][0]
        assert hit["path"] == path and hit["snippet"] == content
        url = thread(client, "knowledge")
        out = client.post(url + "/messages", json={"content": query["query"], "semantic": True}).json()
        assert out["citations"] == [hit]
        assert client.get(url).json()["messages"][-1]["citations"] == [hit]
    assert len(prompts) == 6
    for uid, prompt in prompts:
        assert f"第{uid}家店退换货细则" in prompt and f"第{3-uid}家" not in prompt

    def changed(*a, **kw):
        brain_files.write_file(path, "替换后的原文")
        return "[0]"

    monkeypatch.setattr(ai, "generate_text_sync", changed)
    assert a.post(SEARCH, json=query).json()["items"] == []
    for bad in ["[true]", "[1]", "[-1]", '{"path":"private"}', "no"]:
        monkeypatch.setattr(ai, "generate_text_sync", lambda *a, **kw: bad)
        assert a.post(SEARCH, json=query).status_code == 400


def test_semantic_limit(accounts, monkeypatch):
    a = accounts[0](1)
    for i in range(pk.MAX_CANDIDATES + 1):
        assert a.put(FILE, json={"path": f"doc{i}.md", "content": "x" * 601}).status_code == 200

    def rank(prompt, *, inject_retrieval):
        assert prompt.count('"id":') == pk.MAX_CANDIDATES
        assert "x" * (pk.EXCERPT + 1) not in prompt
        return "[]"

    monkeypatch.setattr(ai, "generate_text_sync", rank)
    result = a.post(SEARCH, json={"mode": "semantic", "query": "退款"}).json()
    assert result["sampled"] == pk.MAX_CANDIDATES and result["total"] == pk.MAX_CANDIDATES + 1


def test_console_checks_session_before_report_never_runs_actions(business, accounts, monkeypatch):
    a, b, _, calls = business
    url = thread(a)
    body = {"content": "显示销售额", "report": {"kind": "overview", "sid": 11, "days": 3}}
    messages = url + "/messages"
    prompts = []

    def answer(prompt, *, inject_retrieval):
        assert not inject_retrieval and security.workspace_id() == 1
        prompts.append(prompt)
        return "已核对"

    monkeypatch.setattr(ai, "generate_text_sync", answer)
    for extra in [{"kind": "sync"}, {"kind": "adjust"}, {"owner": 2}, {"sid": True}]:
        assert a.post(messages, json={**body, "report": {**body["report"], **extra}}).status_code == 422
    assert a.post(messages, json={**body, "semantic": True}).status_code == 400
    assert a.post(messages, json={**body, "report": {"kind": "profit", "sid": 99}}).status_code == 400
    assert a.post(messages, json=body).status_code == 400
    assert not prompts and not calls and a.get(url).json()["messages"] == []
    task = a.post(API, json=BODY).json()["task"]
    assert a.post(API + "/" + task["id"] + "/run").json()["run"]["status"] == "done"
    assert b.post(messages, json=body).status_code == 400
    assert accounts[0]("admin").post(messages, json=body).status_code == 403
    assert len(calls) == 3 and not prompts
    result = a.post(messages, json=body)
    assert result.status_code == 200, result.text
    citation = result.json()["assistant_message"]["citations"][0]
    assert citation["snippet"] in prompts[0] and "销售额 300" in citation["snippet"]
    assert "店铺1" in citation["path"] and "店铺2" not in prompts[0]
    assert a.get(url).json()["messages"][-1]["citations"] == [citation]
    assert a.post(messages, json={"content": "帮我修改预算"}).json()["citations"] == []
    assert len(calls) == 3 and "销售额 300" not in prompts[-1]
    assert a.patch(url, json={"archived": True}).status_code == 200
    assert a.post(messages, json=body).status_code == 400
