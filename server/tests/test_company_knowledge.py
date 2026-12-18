"""Use synthetic private-repo responses and an isolated native knowledge directory."""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager

import httpx
import pytest

from app.core.errors import ServiceError
from app.services import brain_front as brain
from app.services import company_knowledge as kb
from app.services import company_knowledge_source as source

REPO = "example/knowledge-base"


def row(number="N01", **changes):
    return {"id": number, "title": number + " 测试规则", "revision": 1, "section": "rules",
            "topic": "operations", "scope": "测试", "path": f"rules/operations/{number}.md", **changes}


class Repo:
    """The Git blobs and recursive tree must agree with the pinned commit."""
    def __init__(self):
        self.rows = [row(), row("N02", scope=""), row("C01", section="cases", path="cases/operations/C01.md")]
        self.files = {self.rows[0]["path"]: "alpha", self.rows[1]["path"]: "## 适用条件\n测试条件\n## 方法\nzeta"}
        self.sha = "a" * 40
        self.truncated = False
        self.fail = ""
        self.fetches = []

    def request(self, request):
        assert request.method == "GET"
        path = request.url.path
        if path.endswith("branches/main"):
            return httpx.Response(200, json={"commit": {"sha": self.sha}})
        index = "\n".join(map(json.dumps, self.rows))
        tree = []
        for name, text in {"index.jsonl": index, **self.files}.items():
            data = text.encode()
            sha = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
            tree.append({"type": "blob", "path": name, "size": len(data), "sha": sha, "mode": "100644"})
            if path.endswith("blobs/" + sha):
                self.fetches.append(name)
                return httpx.Response(200, content=b"bad" if name == self.fail else data)
        assert path.endswith("trees/" + self.sha)
        return httpx.Response(200, json={"tree": tree, "truncated": self.truncated})

    @contextmanager
    def connect(self):
        with httpx.Client(base_url="https://api.github.com/", transport=httpx.MockTransport(self.request)) as client:
            yield source.GitHub(REPO, client)


@pytest.fixture
def repo(monkeypatch):
    repo = Repo()
    monkeypatch.setattr(source, "connect", repo.connect)
    monkeypatch.setattr(source, "configuration", lambda: (REPO, "fixture"))
    return repo


@pytest.fixture
def agent(tmp_path, monkeypatch):
    agent = pytest.importorskip("ivyea_agent")
    from ivyea_agent import knowledge as k

    monkeypatch.setattr(k.config, "IVYEA_DIR", tmp_path)
    monkeypatch.setattr(k, "_USER_CACHE", {"sig": None, "cards": []})
    monkeypatch.setattr(kb.ia, "is_loopback", lambda: True)
    monkeypatch.setattr(kb.ia, "availability", lambda: {
        "health": {"ok": True, "data_dir": str(tmp_path), "version": agent.__version__}})
    return k


def apply(plan=None, confirm=True):
    plan = plan or kb.preview()
    return kb.apply(kb.Confirmation(preview_id=plan["preview_id"], confirm=confirm), "tester")


def test_scope_source_validation(repo):
    with repo.connect() as gh:
        rows = gh.catalog(gh.head())
        assert set(rows) == {"N01", "N02"}
        assert gh.bodies(list(rows.values()))["N02"][1] == "测试条件"
        assert not any(x.startswith("cases/") for x in repo.fetches)
        repo.rows.append(row("N03", section="rules", topic="other", replaces=["N01"], affects=["N01"]))
        assert set(gh.catalog(gh.head())) == {"N02"}


@pytest.mark.parametrize("problem", ["truncated", "missing", "duplicate", "correction", "unindexed", "hash"])
def test_invalid_sources_are_rejected(repo, problem):
    if problem == "truncated":
        repo.truncated = True
    elif problem == "missing":
        repo.rows[0]["path"] = "rules/operations/../N01.md"
    elif problem == "duplicate":
        repo.rows.append(repo.rows[0])
    elif problem == "correction":
        repo.rows[2]["affects"] = ["N02"]
    elif problem == "unindexed":
        repo.rows.pop(0)
    else:
        repo.fail = "index.jsonl"
    with repo.connect() as gh, pytest.raises(ServiceError):
        gh.catalog(gh.head())


@pytest.mark.parametrize("section,topic,skill,category", [
    ("rules", "product-images", "a-plus-content", "商品图片规则"),
    ("sop", "product-images", "listing-audit", "商品图片SOP"),
    ("rules", "systems", "product-onboarding", "产品版本规则"),
])
def test_only_approved_linked_paths_enter_a_new_preview(repo, agent, monkeypatch, section, topic, skill, category):
    path = f"{section}/{topic}/EX1.md"
    other = f"{section}/{topic}/EX2.md"
    for number, name in (("EX1", path), ("EX2", other)):
        repo.rows.append(row(number, section=section, topic=topic, skills=[skill], path=name))
        repo.files[name] = "linked only"
    apply()
    old = kb.preview()
    monkeypatch.setattr(source, "LINKED_PATHS", {hashlib.sha256(path.encode()).hexdigest()})
    with pytest.raises(ServiceError, match="预览"):
        apply(old)
    plan = kb.preview()
    assert plan["counts"] == {"add": 1, "same": 2, "retire": 0, "update": 0}
    assert plan["changes"][0]["category"] == category
    assert path not in repo.fetches
    apply(plan)
    assert path in repo.fetches and other not in repo.fetches
    assert kb.preview()["counts"]["same"] == 3
    repo.rows[-2]["skills"] = [skill + "-different"]
    with pytest.raises(ServiceError, match="技能"):
        kb.preview()
    assert len(kb.status()["items"]) == 3
    repo.rows[-2]["skills"] = [skill]
    repo.rows.append(row("REPLACEMENT", topic="other", replaces=["EX1"]))
    assert kb.preview()["changes"][0]["action"] == "retire"


@pytest.mark.parametrize("section,topic,category", [
    ("rules", "systems", "系统规则"), ("sop", "product-images", "商品图片SOP"),
    ("sop", "product-video", "产品视频SOP"), ("rules", "customs", "报关规则"),
])
def test_individually_approved_documents(repo, agent, monkeypatch, section, topic, category):
    path = f"{section}/{topic}/DOC.md"
    extra = row("DOC", path=path, section=section, topic=topic, skills=[])
    for item in [extra, row("NEAR", section=section, topic=topic, path=f"{section}/{topic}/NEAR.md")]:
        repo.rows.append(item)
        repo.files[item["path"]] = item["id"] * 3100
    apply()
    preview = kb.preview()
    monkeypatch.setattr(source, "BUSINESS_PATHS", {hashlib.sha256(path.encode()).hexdigest()})
    with pytest.raises(ServiceError, match="预览"):
        apply(preview)
    plan = kb.preview()
    assert plan["counts"] == {"add": 1, "same": 2, "update": 0, "retire": 0}
    assert plan["changes"][0]["category"] == category
    apply(plan)
    assert not kb.preview()["changes"]
    assert path in repo.fetches and repo.rows[-1]["path"] not in repo.fetches
    assert (repo.files[path] in _ask("DOC")) == (section == "sop")
    extra["id"] = "OTHER"
    with pytest.raises(ServiceError, match="编号"):
        kb.preview()


def test_confirm_and_stale_preview(repo, agent):
    plan = kb.preview()
    assert not agent._sources_file().exists()
    with pytest.raises(ServiceError, match="确认"):
        apply(plan, False)
    repo.sha = "b" * 40
    with pytest.raises(ServiceError, match="预览"):
        apply(plan)
    assert not agent._sources_file().exists()
    plan = kb.preview()
    apply(plan)
    with pytest.raises(ServiceError, match="预览"):
        apply(plan)


def test_lifecycle_and_preserve_manual_cards(repo, agent):
    from ivyea_agent import retrieval_index
    agent.import_text("manual", "keep me")
    before = len(agent.list_cards())
    first = apply()
    assert len(agent.list_cards()) == before + 2
    assert first["counts"]["add"] == 2
    original = agent._sources_file().read_bytes()
    repo.sha = "b" * 40
    repo.fetches.clear()
    assert not kb.preview()["changes"]
    apply()
    assert set(repo.fetches) == {"index.jsonl"}
    assert agent._sources_file().read_bytes() == original

    # Link-only move, even the revision stays the same.
    repo.sha = "c" * 40
    moved = "rules/operations/renamed.md"
    repo.files[moved] = repo.files.pop(repo.rows[0]["path"])
    repo.rows[0]["path"] = moved
    plan = kb.preview()
    assert plan["counts"]["update"] == 1
    second = apply(plan)
    url = second["items"][0]["url"]
    assert url.endswith(moved) and second["history"][0]["url"] == first["items"][0]["url"]
    assert agent.get_card("company.N01")["source_url"] == url
    hits = retrieval_index.search("alpha", 100, sources=("knowledge",))
    assert any(h["source_id"] == "company.N01" and h["source_url"] == url for h in hits)

    repo.sha = "d" * 40
    repo.files[moved] = "bravo"
    repo.rows[0].update(revision=2, replaces=["N02"])
    third = apply()
    assert third["counts"] == {"add": 0, "update": 1, "retire": 1, "same": 0}
    assert len(third["history"]) == 3
    assert agent.get_card("company.N01")["body"].strip() == "bravo"
    assert agent.get_card("company.N02") is None
    assert not any(r["id"] == "company.N02" for r in agent.search("zeta"))
    assert not any(r["source_id"] == "company.N02" for r in retrieval_index.search("zeta", 100))
    assert agent.get_card("user.manual")["body"].strip() == "keep me"


@pytest.mark.parametrize("failure", ["blob", "ledger", "index", "vectors"])
def test_failure_keeps_previous_batch(repo, agent, monkeypatch, failure):
    apply()
    orig = agent._sources_file().read_bytes(), agent._versions_file().read_bytes()
    repo.sha = "e" * 40
    repo.files = dict.fromkeys(repo.files, "changed")
    if failure == "blob":
        repo.fail = repo.rows[1]["path"]
    else:
        name = "_record_version_unlocked" if failure == "ledger" else "rebuild_index"
        if failure == "vectors":
            from ivyea_agent import retrieval_index as target
            name = "sync_incremental"
        else:
            target = agent
        old = getattr(target, name)

        def fail_once(*args, **kwargs):
            monkeypatch.setattr(target, name, old)
            raise OSError("disk error")

        monkeypatch.setattr(target, name, fail_once)
    with pytest.raises(ServiceError):
        apply()
    assert orig == (agent._sources_file().read_bytes(), agent._versions_file().read_bytes())
    assert agent.get_card("company.N01")["body"].strip() == "alpha"
    assert len(list((agent._user_base() / "company").glob("*.md"))) == 2


def test_company_writes_blocked():
    cid = "company.N01"
    for fn, args in [
        (brain.write_file, (brain.FileWriteBody(path=cid, content="changed"), "test")),
        (brain.delete_file, (cid, "test")),
        (kb.ia.knowledge_version_rollback, ({"card_id": cid},)),
        (kb.ia.knowledge_update_apply, ({"id": cid},)),
        (kb.ia.knowledge_upload, ({"id": cid},)),
        (kb.ia.knowledge_change_apply, ({"new_card_id": cid},)),
    ]:
        with pytest.raises(ServiceError, match="只读"):
            fn(*args)


def test_unconfigured_and_secret_safe(monkeypatch):
    monkeypatch.setattr(source, "configuration", lambda: ("", ""))
    with pytest.raises(ServiceError, match="只读凭据"):
        with source.connect():
            pytest.fail("must not connect")
    monkeypatch.setattr(source, "configuration", lambda: (REPO, "dummy-token"))

    def denied(self, request, **kwargs):
        return httpx.Response(403, text="dummy-token", request=request)

    monkeypatch.setattr(httpx.Client, "send", denied)
    with pytest.raises(ServiceError, match="403") as exc, source.connect() as gh:
        gh.head()
    assert "dummy-token" not in str(exc.value)


@pytest.mark.parametrize("prefix", ["IVYEA_OPS_", "SELLER_OS_"])
def test_secret_config_is_server_only(monkeypatch, prefix):
    import os
    from app.core import secret_env
    monkeypatch.setattr(secret_env, "_STORE", {})
    for name in ("IVYEA_OPS_", "SELLER_OS_"):
        for suffix in ("TOKEN", "REPO"):
            monkeypatch.delenv(name + "COMPANY_KB_" + suffix, raising=False)
    token = prefix + "COMPANY_KB_TOKEN"
    monkeypatch.setenv(prefix + "COMPANY_KB_REPO", REPO)
    monkeypatch.setenv(token, "fixture-token")
    secret_env.harvest()
    assert source.configuration() == (REPO, "fixture-token")
    assert token not in os.environ
    assert "fixture-token" not in json.dumps(kb.status())


def test_removal_and_partial_ledger(repo, agent):
    apply()
    repo.sha = "e" * 40
    del repo.files[repo.rows.pop(0)["path"]]
    assert kb.preview()["counts"]["retire"] == 1
    result = apply()
    assert len(result["items"]) == 1 and result["history"][0]["number"] == "N01"
    assert agent.get_card("company.N01") is None
    next(agent._versions_dir().rglob("company.n01/*.json")).unlink()
    state = kb.status(history=True)
    assert state["history_warning"] and len(state["items"]) == 1


def test_reject_unverified_agent_and_branch_move(agent, repo, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(kb.ia, "availability", lambda: {"health": {"ok": True, "data_dir": "/elsewhere"}})
        with pytest.raises(ServiceError, match="目录"):
            kb.preview()
    plan = kb.preview()
    heads = iter([repo.sha, "b" * 40])
    monkeypatch.setattr(source.GitHub, "head", lambda _: next(heads))
    with pytest.raises(ServiceError, match="重新预览"):
        apply(plan)
    assert not agent._sources_file().exists()


def test_deploy_key_selects_only_formal_sources(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from pathlib import Path

    monkeypatch.setenv("SELLER_OS_COMPANY_KB_SSH_DIR", str(tmp_path))
    monkeypatch.setenv("SSH_AUTH_SOCK", "unrelated")
    monkeypatch.setenv("GH_TOKEN", "unrelated")
    monkeypatch.setattr(source, "configuration", lambda: (REPO, ""))
    for name in ["id_ed25519", "known_hosts"]:
        (tmp_path / name).touch()
    extra = row("X", topic="systems", path="rules/systems/X.md", skills=["product-onboarding"])
    monkeypatch.setattr(source, "LINKED_PATHS", {hashlib.sha256(extra["path"].encode()).hexdigest()})
    doc = row("D", section="sop", topic="customs", path="sop/customs/D.md")
    monkeypatch.setattr(source, "BUSINESS_PATHS", {hashlib.sha256(doc["path"].encode()).hexdigest()})
    paths = {"index.jsonl": "\n".join(map(json.dumps, (row(), extra, doc))),
             row()["path"]: "sample", extra["path"]: "extra", doc["path"]: "document"}
    files = {}
    for path, text in paths.items():
        data = text.encode()
        sha = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        files[sha] = (path, data)

    def run(args, *, env, cwd, input, **kwargs):
        assert "SSH_AUTH_SOCK" not in env and "GH_TOKEN" not in env
        assert "StrictHostKeyChecking=yes" in env["GIT_SSH_COMMAND"]
        assert env["GIT_ALLOW_PROTOCOL"] == "ssh"
        if "clone" in args:
            assert "--filter=blob:none" in args and f"git@github.com:{REPO}.git" in args
            (Path(cwd) / "repo").mkdir()
            return SimpleNamespace(stdout=b"")
        if "rev-parse" in args:
            return SimpleNamespace(stdout=b"a" * 40)
        if "ls-remote" in args:
            return SimpleNamespace(stdout=b"b" * 40 + b"\trefs/heads/main\n")
        if "ls-tree" in args:
            assert set(args[args.index("--") + 1:]) == {
                "index.jsonl", "sop/inventory/", "rules/inventory/", "sop/operations/", "rules/operations/",
                "rules/product-images/", "sop/product-images/", "rules/systems/", "sop/systems/",
                "rules/customs/", "sop/customs/", "rules/product-video/", "sop/product-video/"}
            unrelated = f"100644 blob {'f' * 40}\trules/systems/OTHER.md\0".encode()
            return SimpleNamespace(stdout=unrelated + "".join(
                f"100644 blob {sha}\t{path}\0" for sha, (path, _) in files.items()).encode())
        if "fetch" in args:
            assert set(input.decode().splitlines()) == set(files)
            return SimpleNamespace(stdout=b"")
        if "--batch-check" in args:
            return SimpleNamespace(stdout="".join(
                f"{sha} blob {len(data)}\n" for sha, (_, data) in files.items()).encode())
        assert args[1:3] == ["cat-file", "blob"]
        return SimpleNamespace(stdout=files[args[-1]][1])

    monkeypatch.setattr(source.proc, "run", run)
    with source.connect() as gh:
        rows = gh.catalog(gh.head())
        assert gh.bodies(list(rows.values())) == {
            "N01": ("sample\n", "测试"), "X": ("extra\n", "测试"), "D": ("document\n", "测试")}
        assert gh.head() == "b" * 40
        directory = Path(gh.cwd)
    assert not directory.exists()


def test_no_credential_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("SELLER_OS_COMPANY_KB_SSH_DIR", str(tmp_path))
    monkeypatch.setattr(source, "configuration", lambda: (REPO, "fixture"))
    with pytest.raises(ServiceError, match="一种"), source.connect():
        pytest.fail()
    monkeypatch.setattr(source, "configuration", lambda: (REPO, ""))
    with pytest.raises(ServiceError, match="指纹"), source.connect():
        pytest.fail()


@pytest.fixture
def evidence_library(repo, agent):
    # Deliberately use other IDs and a source revision different from the local version.
    repo.rows = [
        row("K071", title="补货需求窗口与交期", scope="按库存池", revision=7),
        row("K093", title="搜索词报表怎样按广告组核对", scope="仅商品推广", revision=5),
        row("K094", title="费用怎么分摊", scope="财务"),
        row("REF-OPS-02", title="样例流程"),
    ]
    repo.files = {r["path"]: r["title"] + "\n\n" + ("正文。" * 130) + "适用条件见末尾。" for r in repo.rows}
    apply()
    return agent


def _ask(q, **kw):
    from app.services import agent_console as console
    body = console.ChatBody(message=q, system="保留原有设定", ops_context={"board": "console"}, **kw)
    data, _ = console._resolve_workspace(body, "tester")
    assert data["message"] == q and data["system"].startswith(body.system)
    return data["system"]


def _numbers(prompt):
    return [d["出处"].split()[0][1:] for d in json.loads(prompt.splitlines()[-1])]


def test_title_precedes_topics_and_ignores_embedded_reference(repo, agent, monkeypatch):
    from app.services import product_evidence

    repo.rows = [
        row("R01", title="R01　库存很多为什么仍要补货？"),
        row("R02", title="补货需求窗口与交期"),
        row("R03", title="S05（B06）　规格换版说明"),
        row("R04", title="批量换图与断点续办"),
    ]
    repo.files = {r["path"]: r["title"] for r in repo.rows}
    apply()
    monkeypatch.setattr(agent, "search", lambda *a, **kw: pytest.fail("unexpected fuzzy search"))
    assert _numbers(_ask("库存很多为什么仍要补货?")) == ["R01"]
    assert _numbers(_ask("请查《批量换图与断点续办》")) == ["R04"]
    seen = []
    monkeypatch.setattr(product_evidence, "attach", lambda _, text: seen.append(text) or "")
    assert _numbers(_ask("S05（B06）　规格换版说明")) == ["R03"]
    assert not any(t.strip() for t in seen)
    assert "未取得" in _ask("规则编号 B06")


def test_same_title_requires_user_to_resolve_scope(repo, agent):
    for r in repo.rows[:2]:
        r.update(title=r["id"] + " 公司费用报销流程", scope=r["id"] + "专用")
    apply()
    prompt = _ask("公司费用报销流程")
    assert "编号" in prompt and "github.com/" not in prompt
    assert _numbers(_ask("查 N02 公司费用报销流程")) == ["N02"]


def test_more_than_two_documents_and_missing_numbers(evidence_library):
    prompt = _ask("对照 K094、K093、K071 和 K093，另外查 K999")
    assert _numbers(prompt) == ["K094", "K093", "K071"]
    assert "K999" in prompt and "未取得" in prompt


def test_local_retrieval_check_separates_unavailable_and_wrong_answers(evidence_library, tmp_path, monkeypatch):
    from tools.check_company_retrieval import check
    from app.services import product_evidence

    monkeypatch.setattr(product_evidence, "attach", lambda *_: pytest.fail("不得查询产品库"))
    table = tmp_path / "test.md"
    table.write_text(
        "| 业务问法 | 知识 | SOP |\n| --- | --- | --- |\n"
        "| 备货多少天？ | K071 | |\n"
        "| 同一个词两个广告组怎么核对？ | K071 | |\n"
        "| 只在其他库提供 | K999 | |\n", encoding="utf-8")
    result = check(table)
    assert result["cards"] == 4 and result["scored_questions"] == 2
    assert result["failed"] == {"number": [], "title": [], "questions": [4]}
    assert result["unavailable_lines"] == [5]
    assert result["additional_matches"] == [4]


def test_document_budget_keeps_complete_bodies(repo, agent):
    repo.rows = [row(n) for n in ("K101", "K102", "K103", "K104")]
    repo.files = {r["path"]: "甲" * 6000 + r["id"] + "完" for r in repo.rows}
    repo.files[repo.rows[-1]["path"]] = "短正文"
    apply()
    prompt = _ask("请查 K101 K102 K103 K104")
    assert _numbers(prompt) == ["K101", "K102", "K104"]
    assert "K101完" in prompt and "K102完" in prompt and "K103完" not in prompt
    assert "K103" in prompt and "篇幅" in prompt


def test_purchase_trace_uses_read_only_guidance_and_keeps_creation_separate(repo, agent):
    titles = ["采购单、合同与分批出货资料 SOP", "货件编号，一个采购单拆成多票怎样对应",
              "运营查询规则，发货与物流异常只读", "在途可靠性与预计可售日", "从采购单创建或续办 FBA 货件"]
    repo.rows = [row(f"R{i}", title=t) for i, t in enumerate(titles)]
    repo.files = {r["path"]: r["title"] for r in repo.rows}
    apply()
    assert _numbers(_ask("查店铺 SID 101 的采购单 PO-DEMO，列出每票货件和最近轨迹")) == ["R0", "R1", "R2"]
    assert _numbers(_ask("PO-100 的 FBA 发了几票，哪票还在途？")) == ["R0", "R1", "R2", "R3"]
    assert _numbers(_ask("给采购单创建 FBA 货件，分几票")) == ["R4"]
    assert "github.com/" not in _ask("POST 物流接口开发")
    assert _ask("采购单发货追踪", inject_retrieval=False) == "保留原有设定"


def test_mixed_business_questions_use_distinct_sources(repo, agent):
    titles = ["销量下降看流量还是转化", "多模块换图与批量上传", "库存周转与库龄风险",
              "补货需求窗口与交期", "站点费用与费率版本"]
    repo.rows = [row(f"R{i}", title=t) for i, t in enumerate(titles)]
    repo.files = {r["path"]: r["title"] for r in repo.rows}
    apply()
    assert _numbers(_ask("销量掉了，怎么看是访客变少还是转化问题？")) == ["R0"]
    assert _numbers(_ask("A+ 页面怎么批量换图？")) == ["R1"]
    assert set(_numbers(_ask("库存明明很多为什么还要补货？另外 A+ 怎么批量换图？"))) == {"R1", "R2", "R3"}
    for q in ("下雨了要换图片吗？", "帮我查今天的访客", "写一段流量控制代码", "A+B 怎么算？", "生成日报的接口开发方案"):
        assert _ask(q) == "保留原有设定"


@pytest.mark.parametrize(("q", "num", "revision"), [
    ("公司统一按 60 天备货吗", "K071", 7),
    ("所有产品都得备两个月的货吗", "K071", 7),
    ("同词跨广告组能直接否词吗", "K093", 5),
    ("同一个词两个组都出了单，要一起否吗", "K093", 5),
])
def test_business_questions_use_full_current_body(repo, evidence_library, q, num, revision):
    prompt = _ask(q)
    path = f"rules/operations/{num}.md"
    doc, = json.loads(prompt.splitlines()[-1])
    assert doc["正文"] == repo.files[path] + "\n"
    assert doc["出处"].startswith(f"[{num} ")
    assert doc["出处"].endswith(f" · 修订 {revision}](https://github.com/{REPO}/blob/{repo.sha}/{path})")
    assert doc["适用范围"] == ("按库存池" if num == "K071" else "仅商品推广")


def test_only_fill_missing_topic_once(evidence_library, monkeypatch):
    k = evidence_library
    calls = []

    def search(q, limit):
        calls.append(q)
        if q == "搜索词 广告组":
            return [{"id": "company.K093"}]
        return [{"id": "playbook.example"}, {"id": "company.K071"}]

    monkeypatch.setattr(k, "search", search)
    q = "备货多少天？同词跨广告组怎么算？"
    docs = json.loads(_ask(q).splitlines()[-1])
    assert calls == [q, "搜索词 广告组"]
    assert [d["适用范围"] for d in docs] == ["按库存池", "仅商品推广"]


def test_company_evidence_respects_scope(evidence_library, monkeypatch):
    k = evidence_library
    for q, options in [("你好", {}), ("K071", {"inject_retrieval": False}), ("K071", {"persist": False})]:
        assert _ask(q, **options) == "保留原有设定"
    for q in ("查 K71", "请查 K0710", "公司怎样请年假", "库存池怎么分"):
        prompt = _ask(q)
        assert "未取得" in prompt and "github.com/" not in prompt
    monkeypatch.setattr(kb.ia, "is_loopback", lambda: False)
    assert _ask("K071") == "保留原有设定"


def test_synced_ids_use_catalog_and_keep_order(repo, agent, monkeypatch):
    auto = "AUTO_K_" + "a1" * 20
    sop = "COPY-BATCH-01"
    repo.rows += [row(auto), row(sop, section="sop", path=f"sop/operations/{sop}.md")]
    repo.files.update({r["path"]: r["title"] for r in repo.rows[-2:]})
    apply()
    monkeypatch.setattr(agent, "search", lambda *a, **kw: pytest.fail("unexpected fuzzy search"))
    paths = {r["id"]: r["path"] for r in repo.rows}
    for number in (auto, sop, "N01"):
        doc, = json.loads(_ask(f"请查【{number}】。").splitlines()[-1])
        assert doc["出处"].startswith(f"[{number} ")
        assert doc["正文"] == repo.files[paths[number]] + "\n"
    docs = json.loads(_ask(f"对照{sop}、{sop}和{auto}，还有 N01").splitlines()[-1])
    assert [d["出处"].split()[0] for d in docs] == [f"[{sop}", f"[{auto}", "[N01"]
    for other in ("copy-batch-01", "COPY-BATCH-1", "COPY-BATCH-010", "X" + sop, sop + "-X",
                  sop + ".pdf", sop + "+V", "v." + sop, "C01"):
        assert "github.com/" not in _ask(other)
    assert _ask(sop, inject_retrieval=False) == "保留原有设定"


def test_explicit_knowledge_id_does_not_trigger_product_lookup(repo, agent, monkeypatch, tmp_path):
    from app.services import product_evidence as pe

    apply()
    monkeypatch.setenv("SELLER_OS_PRODUCT_DOCS_REPO", "example/products")
    monkeypatch.setenv("SELLER_OS_PRODUCT_DOCS_SSH_DIR", str(tmp_path))
    queries = []
    monkeypatch.setattr(pe, "_Products", lambda *args: None)

    def lookup(_, text):
        queries.append(text)
        return {"型号": "N01" if "n01" in text else "EX-123", "资料卡正文": "产品证据"}

    monkeypatch.setattr(pe, "_lookup", lookup)
    prompt = _ask("查 N01")
    assert queries == [] and "[N01 " in prompt and "本轮产品资料" not in prompt
    prompt = _ask("按 N01 核对 EX-123 的规格")
    assert len(queries) == 1 and "ex-123" in queries[0] and "n01" not in queries[0]
    assert "[N01 " in prompt and "产品证据" in prompt
    prompt = _ask("查产品型号：N01 的规格")
    assert "n01" in queries[1] and "产品证据" in prompt and "[N01 " not in prompt
    agent._sources_file().write_text("invalid")
    prompt = _ask("查 EX-123 的规格")
    assert "产品证据" in prompt and "未取得" in prompt


def test_missing_explicit_id_never_falls_back_to_related_rule(evidence_library):
    for reference in ("AUTO_K_" + "a1" * 20, "规则编号 COPY-BATCH-01", "SOP COPY-BATCH-01"):
        prompt = _ask(f"请查{reference}，公司统一按 60 天备货吗")
        assert "未取得" in prompt and "github.com/" not in prompt


@pytest.mark.parametrize("problem", ["missing", "tampered", "url", "version", "changed", "offline", "oversize"])
def test_company_evidence_fails_closed(evidence_library, monkeypatch, problem):
    k = evidence_library
    card = k.get_card("company.K071")
    if problem == "missing":
        (k._user_base() / card["path"]).unlink()
    elif problem == "offline":
        monkeypatch.setattr(kb.ia, "availability", lambda: {})
    else:
        if problem == "tampered":
            card["body"] += "假资料"
        elif problem == "url":
            card["source_url"] = "https://example.org/"
        elif problem == "version":
            card["current_version_id"] = "other"
        elif problem == "oversize":
            card["body"] = "长" * 9000
            card["body_hash"] = k._hash(card["body"])
            rows = [json.loads(line) for line in k._sources_file().read_text().splitlines()]
            rows[0]["body_hash"] = card["body_hash"]
            k._sources_file().write_text("\n".join(map(json.dumps, rows)))

        def read(cid):
            if problem == "changed":
                with k._sources_file().open("a") as f:
                    f.write("\n")
            return card

        monkeypatch.setattr(k, "get_card", read)
    prompt = _ask("查 K071")
    assert "未取得" in prompt and "github.com/" not in prompt and "假资料" not in prompt


def test_retired_and_personal_cards_never_become_company_evidence(repo, evidence_library):
    k = evidence_library
    assert "修订 7" in _ask("K071")
    repo.sha = "b" * 40
    repo.rows[0]["revision"] = 8
    repo.files[repo.rows[0]["path"]] = "新的一版正文"
    apply()
    current = _ask("K071")
    assert "修订 8" in current and "新的一版正文" in current and "修订 7" not in current
    repo.sha = "c" * 40
    del repo.files[repo.rows.pop(0)["path"]]
    apply()
    k.import_text("补货需求窗口与交期", "历史案例 K071，统一备货 60 天。")
    for q in ["请查 K071", "公司统一按 60 天备货吗"]:
        prompt = _ask(q)
        assert "未取得" in prompt and "github.com/" not in prompt and "60 天" not in prompt


@pytest.mark.parametrize("trigger", ["manual", "scheduled"])
@pytest.mark.parametrize(("q", "number"), [
    ("同一个词两个组都出了单，要一起否吗", "K093"),
    ("按 REF-OPS-02 说明补货流程", "REF-OPS-02"),
])
def test_background_reads_question_without_task_template(evidence_library, tmp_path, monkeypatch, q, number, trigger):
    from app.services import automation_steps, product_evidence, schedules
    if trigger == "scheduled":
        monkeypatch.setattr(product_evidence, "attach", lambda *_: pytest.fail("unexpected product lookup"))
    monkeypatch.setattr(schedules, "_db_path", lambda: tmp_path / "schedules.db")
    schedules.init_db()
    task = schedules.create_task(name="test", cron="0 0 1 1 *", prompt=q, principal="tester", role="user", enabled=False)
    seen = []
    monkeypatch.setattr(kb.ia, "ensure_available", lambda: {"available": True})

    def stream(payload):
        seen.append(payload)
        return iter([b'event: final\ndata: {"text":"ok"}\n\n'])

    monkeypatch.setattr(kb.ia, "chat_stream", stream)
    assert schedules.run_task_now(task, trigger)["status"] == "done"
    payload, = seen
    assert payload["approval"] == "none" and payload["plan_mode"] is True
    assert payload["message"] == q + automation_steps.TASK_FORMAT
    assert number in payload["system"] and "K071" not in payload["system"]
    assert not schedules.get_task(task["id"])["enabled"]


@pytest.mark.parametrize("step,titles", [
    ("ad_patrol", ["广告指标和归因窗口", "搜索词和广告组"]),
    ("stock_alert", ["跨仓去重与可售量", "库龄与周转"]),
    ("restock", ["需求窗口和交期", "补货测算与采购交接"]),
])
def test_report_only_appends_verified_references(repo, agent, monkeypatch, step, titles):
    import asyncio
    from app.services import auto_reports as ar
    from app.services.auto_reports import model

    repo.rows = [row(f"R{i}", title=title, revision=7) for i, title in enumerate(titles)]
    repo.files = {r["path"]: "测试私有原文" for r in repo.rows}
    apply()

    async def engine(ctx):
        return {**model.report("ok", "原结论", notes=["原说明"], stats=[("数量", 15)]), "at": 12345}

    monkeypatch.setitem(ar.ENGINES, step, engine)
    result = asyncio.run(ar.run(step, ar.Ctx()))
    note = result["notes"].pop()
    assert "R0（修订 7）" in note and "R1（修订 7）" in note
    assert "github.com" not in note and "私有原文" not in note
    def unavailable(_):
        raise ServiceError(409, "unavailable")

    monkeypatch.setattr(kb, "_check_agent", unavailable)
    assert result == asyncio.run(ar.run(step, ar.Ctx()))
    assert result["notes"] == ["原说明"]


def test_report_drops_unverified_and_mixed_versions(evidence_library, monkeypatch):
    from app.services import company_evidence as ce
    topics = (("需求窗口", "交期"), ("搜索词", "广告组"))
    k = evidence_library
    original = k.get_card
    monkeypatch.setattr(k, "get_card", lambda cid: {**original(cid), "body": "被修改"})
    assert ce.report_references(topics) == []

    def changed(cid):
        with k._sources_file().open("a") as f:
            f.write("\n")
        return original(cid)
    monkeypatch.setattr(k, "get_card", changed)
    assert ce.report_references(topics) == []


@pytest.mark.parametrize(("skill", "task", "titles"), [
    ("keyword-research", "按产品分词位", ["搜索词与内容相关性"]),
    ("keyword-research", "按 REF-OPS-02 核对", ["样例流程"]),
    ("listing-audit", "帮我审核标题", ["型号与规格证据"]),
    ("listing-audit", "帮我审核标题中的 UL Listed", ["型号与规格证据", "认证范围与市场准入"]),
    ("listing-audit", "核对单一型号缺少的证明", ["型号与规格证据"]),
    ("listing-audit", "审核副图和件数冲突", ["型号与规格证据", "图文事实审核流程"]),
])
def test_marketing_skill_delivers_current_sources(repo, agent, tmp_path, monkeypatch, skill, task, titles):
    import asyncio
    from app.services import skill_repo, skill_tools as st

    repo.rows = [row(f"K08{i}", title=t) for i, t in enumerate(
        ["搜索词与内容相关性", "型号与规格证据", "认证范围与市场准入", "图文事实审核流程"])]
    repo.rows.append(row("REF-OPS-02", title="样例流程"))
    repo.files = {r["path"]: r["title"] + "\n\n" + "已校验的正文。" * 12 for r in repo.rows}
    apply()
    monkeypatch.setattr(skill_repo, "SKILLS_ROOT", tmp_path)
    root = tmp_path / "company/amazon-marketing"
    for rel in ("references/product-evidence.md", "templates/keyword-map.md"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("原文 " + rel, encoding="utf-8")
    received = []
    monkeypatch.setattr(kb.ia, "ensure_available", lambda: {"available": True})

    def stream(payload):
        received.append(payload)
        yield "final", {"text": "已核对"}

    monkeypatch.setattr(kb.ia, "chat_stream_events", stream)

    async def run(name):
        return [part async for part in st._run_skill_agent(name, {"task": task}, "技能正文")]

    assert asyncio.run(run("company/amazon-marketing/skills/" + skill))[-1][1] == "已核对"
    request = received.pop()
    assert request["plan_mode"] and not request["persist"] and request["approval"] == "none"
    assert request["use_tools"] is False and task in request["message"]
    prompt = request["system"]
    assert "技能正文" in prompt and "原文 references/product-evidence.md" in prompt
    assert ("原文 templates/keyword-map.md" in prompt) == (skill == "keyword-research")
    docs = json.loads(prompt.splitlines()[-1])
    assert [doc["正文"].splitlines()[0] for doc in docs] == titles
    assert all(repo.sha in doc["出处"] and "已校验的正文" in doc["正文"] for doc in docs)

    # 同名的自建技能不借用本公司的资料或执行设置。
    asyncio.run(run("custom/" + skill))
    other = received.pop()
    assert "use_tools" not in other and "已校验的正文" not in other["system"]
    assert "原文 references" not in other["system"]


@pytest.mark.parametrize(("skill", "task", "files", "expected"), [
    ("a-plus-content", "换图断点续办，核对模块尺寸", ["skills/a-plus-content/references/module-catalog.md"], ["R1", "R7"]),
    ("a-plus-content", "A+ 模块如何批量换图", ["skills/a-plus-content/references/module-catalog.md"], ["R1"]),
    ("a-plus-content", "premium full image 多大", ["skills/a-plus-content/references/module-catalog.md"], ["R9"]),
    ("listing-optimizer", "优化变体标题并核对认证", [
        "skills/listing-optimizer/references/title.md",
        "skills/listing-optimizer/references/variation-children.md",
    ], ["R2", "R3", "R4"]),
    ("competitor-analysis", "看竞品 EX-123 的差评和规格", [], ["R5", "R6"]),
    ("product-onboarding", "给本商品准备建档草稿", ["templates/product-context.template.md"], ["R2", "R8"]),
])
def test_read_only_marketing_skills_keep_permissions_and_select_material(
        repo, agent, tmp_path, monkeypatch, skill, task, files, expected):
    import asyncio
    from app.services import skill_tools as st, skill_repo, product_evidence

    titles = ["多模块换图与批量上传", "型号与规格证据", "父子变体与父体", "认证范围与市场准入", "竞品可比性", "客诉与质量问题"]
    titles += ["主图版位与展示要求", "产品版本与资料分工", "Premium Full Image 电脑图和手机图"]
    repo.rows = [row(f"R{i}", title=t) for i, t in enumerate(titles, 1)]
    repo.files = {r["path"]: r["title"] for r in repo.rows}
    apply()
    monkeypatch.setattr(skill_repo, "SKILLS_ROOT", tmp_path)
    for rel in ["references/product-evidence.md", *files]:
        path = tmp_path / st._MARKETING / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("原始材料 " + rel, encoding="utf-8")

    received = []
    if skill == "competitor-analysis":
        monkeypatch.setattr(product_evidence, "attach", lambda *_: pytest.fail("竞品标识不能触发自有资料查询"))

    def stream(payload):
        received.append(payload)
        yield "final", {"text": "分析草稿"}

    monkeypatch.setattr(kb.ia, "ensure_available", lambda: {"available": True})
    monkeypatch.setattr(kb.ia, "chat_stream_events", stream)

    async def run(name):
        return [part async for part in st._run_skill_agent(name, {"task": task}, "技能正文", "/read-only/skill")]

    assert asyncio.run(run(st._MARKETING + "/skills/" + skill))[-1][1] == "分析草稿"
    request = received.pop()
    assert task in request["message"] and request["plan_mode"] and not request["persist"]
    assert request["approval"] == "none" and "use_tools" not in request
    prompt = request["system"]
    assert "技能正文" in prompt and "/read-only/skill" in prompt and "本轮只读" in prompt
    assert all("原始材料 " + rel in prompt for rel in ["references/product-evidence.md", *files])
    assert _numbers(prompt) == expected
    asyncio.run(run("custom/" + skill))
    other = received.pop()
    assert "原始材料" not in other["system"] and "github.com/" not in other["system"]


@pytest.mark.parametrize("problem", ["missing", "empty", "oversize", "escaped"])
def test_missing_marketing_template_stops_before_model(tmp_path, monkeypatch, problem):
    from app.services import skill_repo, skill_tools as st

    monkeypatch.setattr(skill_repo, "SKILLS_ROOT", tmp_path)
    root = tmp_path / "company/amazon-marketing"
    (root / "references").mkdir(parents=True)
    (root / "references/product-evidence.md").write_text("evidence")
    template = root / "templates/keyword-map.md"
    template.parent.mkdir()
    if problem == "empty":
        template.write_text("  ")
    elif problem == "oversize":
        template.write_text("x" * 65537)
    elif problem == "escaped":
        outside = tmp_path / "outside.md"
        outside.write_text("wrong package")
        template.symlink_to(outside)
    with pytest.raises(ServiceError, match="keyword-map.md"):
        st._prepare_marketing_task({}, st._KEYWORDS, "说明", "分析词位")


@pytest.mark.parametrize("question,expected", [
    ("报关草单和附加页的型号冲突怎么更正", {"报关草单", "附加页", "更正"}),
    ("少收能否关票", {"少收提示", "整票状态"}),
    ("企微机器人没有消息", {"企业微信", "消息排查"}),
    ("外箱上的标签送印要看哪些材料", {"印刷交接", "包装标识"}),
    ("配乐用于广告投放需要授权吗", {"视频投放", "素材授权"}),
    ("货件短少如何索赔", {"短少申诉"}),
])
def test_business_topics_require_context(question, expected):
    from app.services import company_evidence as evidence

    terms = {word for group in evidence._topics(question) for word in group}
    assert expected <= terms
    if "索赔" in question:
        assert "整票状态" not in terms
    assert not evidence._topics("这个任务失败要不要再点")
    assert not evidence._topics("帮我改一下封面")
