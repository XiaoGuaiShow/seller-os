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
    paths = {"index.jsonl": json.dumps(row()), row()["path"]: "sample"}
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
                "index.jsonl", "sop/inventory/", "rules/inventory/", "sop/operations/", "rules/operations/"}
            return SimpleNamespace(stdout="".join(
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
        assert gh.bodies(list(rows.values())) == {"N01": ("sample\n", "测试")}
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
