"""IvyeaAgent bridge routes inside SellerOS."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from app.core.errors import ServiceError


_ORIGIN = "https://test.example.com"


ADMIN = {"id": "admin", "role": "admin", "email": "admin@example.test"}


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SELLER_OS_SECRET", "test-secret")
    monkeypatch.setenv("SELLER_OS_ALLOWED_ORIGINS", _ORIGIN)
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setenv("IVYEA_AGENT_URL", "127.0.0.1:9876")
    monkeypatch.setenv("IVYEA_AGENT_TOKEN", "secret-token")

    from app.core.security import current_user
    from app.routers import ivyea_agent as router_mod
    from app.services import ivyea_agent_service as svc_mod

    # 重载模块会替换登录上下文、路由依赖及异常类。仅隔离本组会改动的进程状态。
    monkeypatch.setattr(svc_mod, "_LAST_START_ATTEMPT", 0.0)
    monkeypatch.setattr(svc_mod, "_LAST_MODEL_SYNC_SIGNATURE", "")
    monkeypatch.setattr(svc_mod, "_VISION_SLOT_PUSHED", False)
    # 登录测试重载 security 后，已导入的路由仍可能引用旧的 ContextVar。
    # 只在本例内让路由读取测试设置的身份，退出后恢复原引用和身份。
    monkeypatch.setattr(router_mod, "current_user", current_user)
    actor = current_user.set(None)
    try:
        yield svc_mod, router_mod
    finally:
        current_user.reset(actor)


def test_bridge_fixture_preserves_login_context(request):
    from app.core import security

    original = security.current_user
    _, router = request.getfixturevalue("ctx")
    assert router.current_user is security.current_user is original
    assert original.get() is None


class FakeRequest:
    base_url = "http://ops.test/"


def test_status_reports_local_agent_without_leaking_token(ctx, monkeypatch):
    svc, router = ctx
    monkeypatch.setattr(svc, "request_json", lambda *a, **k: {"ok": True, "name": "ivyea-agent"})

    body = router.status()
    assert body["available"] is True
    assert body["base_url"] == "http://127.0.0.1:9876"
    assert body["token_configured"] is True
    assert "secret-token" not in str(body)


def test_bootstrap_manifest_and_provider_routes_proxy(ctx, monkeypatch):
    svc, router = ctx
    monkeypatch.setattr(svc, "bootstrap", lambda: {"ok": True, "urls": {"manifest": "http://x/v1/manifest"}})
    monkeypatch.setattr(svc, "manifest", lambda: {"ok": True, "name": "ivyea-agent"})
    monkeypatch.setattr(svc, "model_providers", lambda: {"ok": True, "providers": [{"id": "openai"}]})
    seen = {}
    monkeypatch.setattr(svc, "provider_models", lambda provider_id, refresh=False: {
        "ok": True,
        "catalog": {"provider_id": provider_id, "refresh": refresh, "models": ["m"]},
    })
    def fake_probe(provider_id, payload):
        seen["probe"] = (provider_id, payload)
        return {"ok": True}

    monkeypatch.setattr(svc, "provider_probe", fake_probe)

    assert router.bootstrap()["urls"]["manifest"].endswith("/v1/manifest")
    assert router.manifest()["name"] == "ivyea-agent"
    assert router.model_providers()["providers"][0]["id"] == "openai"
    assert router.provider_models("openai", refresh=True)["catalog"]["refresh"] is True
    assert router.provider_probe("openai", router.ProviderProbeBody(model="m", timeout=3))["ok"] is True
    assert seen["probe"] == ("openai", {"model": "m", "timeout": 3.0})


@pytest.fixture
def codex_catalog(ctx, monkeypatch, tmp_path):
    """不依赖已安装的 SDK，绝不使用开发机的登录或网络。"""
    svc, _ = ctx
    sdk = SimpleNamespace(config=SimpleNamespace(IVYEA_DIR=tmp_path),
                          oauth_auth=SimpleNamespace(get_token=Mock(return_value="test-only")))
    provider = Mock()
    provider.return_value._headers.return_value = {"X-Test": "test-only"}
    monkeypatch.setitem(sys.modules, "ivyea_agent", sdk)
    monkeypatch.setitem(sys.modules, "ivyea_agent.providers.codex_provider",
                        SimpleNamespace(CodexProvider=provider))
    def agent(method, path, **kwargs):
        if path == "/health":
            return {"data_dir": str(tmp_path)}
        return {"ok": True, "catalog": {
            "ok": True, "models": ["old"], "source": "builtin", "default_model": "old",
            "error": "provider has no supported live model catalog endpoint",
        }}
    monkeypatch.setattr(svc, "request_json", agent)
    get = Mock()
    monkeypatch.setattr(svc.httpx, "get", get)
    return sdk, get


def test_explicit_codex_refresh_filters_visible_models(ctx, codex_catalog):
    svc, router = ctx
    sdk, get = codex_catalog
    assert router.provider_models("openai-codex")["catalog"]["models"] == ["old"]
    assert router.provider_models("openai", True)["catalog"]["models"] == ["old"]
    sdk.oauth_auth.get_token.assert_not_called()
    get.return_value = svc.httpx.Response(200, json={"models": [
        {"slug": "second", "visibility": "list", "priority": 5},
        {"slug": "internal", "visibility": "hide"},
        {"slug": "unknown"}, None, {"slug": "bad:name", "visibility": "list"},
        {"slug": "first", "visibility": "list", "priority": 1},
        {"slug": "first", "visibility": "list"},
    ]})
    catalog = router.provider_models("openai-codex", True)["catalog"]
    assert catalog["models"] == ["first", "second"]
    assert catalog["source"] == "live" and catalog["default_model"] == "old"
    assert not catalog["error"] and "test-only" not in str(catalog)
    sdk.oauth_auth.get_token.assert_called_once_with("openai-codex")
    get.assert_called_once()
    assert get.call_args.args == ("https://chatgpt.com/backend-api/codex/models",)
    assert get.call_args.kwargs["headers"] == {"X-Test": "test-only"}
    assert get.call_args.kwargs["follow_redirects"] is False


def test_codex_refresh_requires_same_agent_and_login(ctx, codex_catalog, monkeypatch, tmp_path):
    svc, router = ctx
    sdk, get = codex_catalog
    monkeypatch.setenv("IVYEA_AGENT_URL", "https://remote.example.com")
    with pytest.raises(ServiceError):
        router.provider_models("openai-codex", True)
    monkeypatch.setenv("IVYEA_AGENT_URL", "http://127.0.0.1:9876")
    sdk.config.IVYEA_DIR = tmp_path / "other"
    with pytest.raises(ServiceError):
        router.provider_models("openai-codex", True)
    sdk.oauth_auth.get_token.assert_not_called()
    sdk.config.IVYEA_DIR = tmp_path
    sdk.oauth_auth.get_token.return_value = ""
    with pytest.raises(ServiceError):
        router.provider_models("openai-codex", True)
    get.assert_not_called()


@pytest.mark.parametrize("status", [200, 302, 401, 403, 429, 500])
def test_codex_refresh_does_not_pass_through_failure_or_empty_list(ctx, codex_catalog, status):
    svc, router = ctx
    _, get = codex_catalog
    get.return_value = svc.httpx.Response(status, json={"models": [], "error": "test-only"})
    with pytest.raises(ServiceError) as caught:
        router.provider_models("openai-codex", True)
    assert "test-only" not in str(caught.value.detail)
    get.assert_called_once()


def test_codex_native_live_catalog_wins(ctx, codex_catalog, monkeypatch):
    svc, router = ctx
    sdk, get = codex_catalog
    native = {"ok": True, "catalog": {"source": "live", "models": ["native"]}}
    monkeypatch.setattr(svc, "request_json", lambda *a, **kw: native)
    assert router.provider_models("openai-codex", True) == native
    sdk.oauth_auth.get_token.assert_not_called()
    get.assert_not_called()


def test_chat_routes_forward_payload(ctx, monkeypatch):
    svc, router = ctx
    seen = {}
    def fake_chat(payload):
        seen["chat"] = payload
        return {"ok": True, "text": "hi"}

    from app.services import console_sessions
    monkeypatch.setattr(console_sessions, "register_session", lambda sid, owner, *_: seen.update(owner=owner))
    def fake_create(payload):
        seen["create"] = payload
        return {"ok": True, "session": {"id": "new"}}

    monkeypatch.setattr(svc, "chat", fake_chat)
    monkeypatch.setattr(svc, "chat_sessions", lambda limit=20: {"ok": True, "sessions": [{"id": "s1"}], "limit": limit})
    # 详情按轮分页（agent ≥ v1.10.3）：桩要跟着接住 turns / before，
    # 顺手把它们记下来，下面断言路由确实把分页参数传下去了。
    monkeypatch.setattr(svc, "chat_session", lambda session_id, turns=8, before=None: {
        "ok": True, "session": {"id": session_id}, "turns": turns, "before": before})
    monkeypatch.setattr(svc, "chat_create", fake_create)
    monkeypatch.setattr(svc, "ensure_available", lambda: {"available": True})
    monkeypatch.setattr(svc, "chat_stream", lambda payload: iter([b"event: final\ndata: {\"ok\": true, \"text\": \"hi\"}\n\n"]))

    assert router.chat(router.ChatBody(message="你好", session_id="s1", max_steps=6), FakeRequest(), info=ADMIN)["ok"] is True
    assert seen["chat"]["message"] == "你好"
    assert seen["chat"]["session_id"] == "s1"
    assert seen["chat"]["max_steps"] == 6
    assert seen["chat"]["inject_retrieval"] is True
    assert seen["chat"]["ops_bridge"]["base_url"] == "http://ops.test/api/ivyea-agent-bridge"
    assert seen["chat"]["ops_bridge"]["token"]
    assert router.chat_sessions(limit=3, info=ADMIN)["sessions"][0]["id"] == "s1"
    assert router.chat_session("s1", info=ADMIN)["session"]["id"] == "s1"
    paged = router.chat_session("s1", turns=5, before=7, info=ADMIN)
    assert (paged["turns"], paged["before"]) == (5, 7)
    assert router.chat_create(router.ChatSessionCreateBody(title="新会话"), info=ADMIN)["session"]["id"] == "new"
    assert seen["create"]["title"] == "新会话" and seen["owner"] == ADMIN["email"]
    streamed = router.chat_stream(router.ChatBody(message="stream"), FakeRequest(), info=ADMIN)
    assert streamed.media_type == "text/event-stream"


def test_retrieval_sync_and_embeddings_proxy(ctx, monkeypatch):
    svc, router = ctx
    monkeypatch.setattr(svc, "retrieval_status", lambda: {"ok": True, "index": {"needs_rebuild": False}})
    monkeypatch.setattr(svc, "retrieval_embeddings", lambda: {"ok": True, "embeddings": {"active_backend": "hash"}})
    monkeypatch.setattr(svc, "retrieval_sync", lambda: {"ok": True, "changed": False})

    assert router.retrieval_status()["index"]["needs_rebuild"] is False
    assert router.retrieval_embeddings()["embeddings"]["active_backend"] == "hash"
    assert router.retrieval_sync()["changed"] is False


def test_knowledge_update_bridge_paths(ctx, monkeypatch):
    svc, _router = ctx
    calls = []

    def fake_request(method, path, payload=None, **_kwargs):
        calls.append((method, path, payload))
        return {"ok": True, "path": path}

    monkeypatch.setattr(svc, "request_json", fake_request)
    monkeypatch.setattr(svc, "_token", lambda: "shared-test-token")

    assert svc.knowledge_watchlist()["path"] == "/v1/knowledge/watchlist"
    assert svc.knowledge_governance()["path"] == "/v1/knowledge/governance"
    assert svc.knowledge_coverage()["path"] == "/v1/knowledge/coverage"
    assert svc.knowledge_freshness()["path"] == "/v1/knowledge/freshness"
    assert svc.knowledge_quality()["path"] == "/v1/knowledge/quality"
    assert svc.knowledge_changes(limit=5, status="pending")["path"] == "/v1/knowledge/changes?limit=5&status=pending"
    assert svc.knowledge_reviews(limit=6, event_id="chg-1")["path"] == "/v1/knowledge/reviews?limit=6&event_id=chg-1"
    assert svc.knowledge_publications(limit=7)["path"] == "/v1/knowledge/publications?limit=7"
    assert svc.knowledge_versions("user.card", limit=8)["path"] == "/v1/knowledge/versions?limit=8&card_id=user.card"
    assert svc.knowledge_version_rollback({"card_id": "user.card", "version_id": "kv-1"})["path"] == "/v1/knowledge/versions/rollback"
    assert svc.knowledge_evidence(limit=9)["path"] == "/v1/knowledge/evidence?limit=9"
    assert svc.knowledge_evidence_schema()["path"] == "/v1/knowledge/evidence/schema"
    assert svc.knowledge_evidence_draft({"kind": "tax_report"})["path"] == "/v1/knowledge/evidence/draft"
    assert svc.knowledge_evidence_apply({"kind": "tax_report", "confirm": True})["path"] == "/v1/knowledge/evidence/apply"
    assert svc.knowledge_review_change({"event_id": "chg-1", "decision": "approved"})["path"] == "/v1/knowledge/changes/review"
    review_payload = next(payload for method, path, payload in calls if path == "/v1/knowledge/changes/review")
    assert "identity_assertion" not in review_payload  # reviewer source is required before signing
    assert svc.knowledge_review_change({
        "event_id": "chg-1", "decision": "approved", "reviewer": "admin",
        "reviewer_source": "ops_authenticated_admin", "identity_verified": True,
    })["path"] == "/v1/knowledge/changes/review"
    signed_review = [payload for method, path, payload in calls if path == "/v1/knowledge/changes/review"][-1]
    assert len(signed_review["identity_assertion"]["signature"]) == 64
    assert "identity_verified" not in signed_review
    assert svc.knowledge_change_packet("chg-1", "card.1")["path"] == "/v1/knowledge/changes/chg-1/packet?card_id=card.1"
    assert svc.knowledge_change_draft({"event_id": "chg-1", "body": "draft"})["path"] == "/v1/knowledge/changes/draft"
    assert svc.knowledge_change_apply({"event_id": "chg-1", "body": "draft", "confirm": True})["path"] == "/v1/knowledge/changes/apply"
    assert svc.knowledge_sync({"source_ids": ["direct"], "force": True})["path"] == "/v1/knowledge/sync"
    assert svc.knowledge_cards(limit=5)["path"] == "/v1/knowledge/cards?limit=5"
    assert svc.knowledge_search("否词", limit=4)["path"].startswith("/v1/knowledge/search?")
    assert svc.knowledge_files(limit=9)["path"] == "/v1/knowledge/files?limit=9"
    assert svc.knowledge_uploads(limit=7)["path"] == "/v1/knowledge/uploads?limit=7"
    assert svc.knowledge_file("uploads/a.md")["path"].startswith("/v1/knowledge/file?")
    assert svc.knowledge_delete_file("uploads/a.md")["path"].startswith("/v1/knowledge/file?")
    assert svc.knowledge_update_draft({"body": "draft"})["path"] == "/v1/knowledge/update/draft"
    assert svc.knowledge_update_apply({"body": "apply", "confirm": True})["path"] == "/v1/knowledge/update/apply"
    assert svc.knowledge_upload({"filename": "a.md", "content_base64": "YQ=="})["path"] == "/v1/knowledge/upload"
    assert svc.knowledge_upload_apply({"upload_id": "up1", "confirm": True})["path"] == "/v1/knowledge/uploads/apply"
    assert svc.knowledge_import_directory({"root": "/tmp/brain", "confirm": False, "max_files": 3})["path"] == "/v1/knowledge/import-directory"
    assert calls[0] == ("GET", "/v1/knowledge/watchlist", None)
    assert calls[-3] == ("POST", "/v1/knowledge/upload", {"filename": "a.md", "content_base64": "YQ=="})
    assert calls[-2] == ("POST", "/v1/knowledge/uploads/apply", {"upload_id": "up1", "confirm": True})
    assert calls[-1][0] == "POST"
    assert calls[-1][1] == "/v1/knowledge/import-directory"
    assert calls[-1][2]["root"] == "/tmp/brain"
    assert calls[-1][2]["namespace"] == "gbrain"


def test_knowledge_update_routes_forward_payload(ctx, monkeypatch):
    svc, router = ctx
    seen = {}
    monkeypatch.setattr(svc, "knowledge_watchlist", lambda: {"ok": True, "sources": [{"id": "amazon_ads.sponsored_products"}]})
    monkeypatch.setattr(svc, "knowledge_cards", lambda limit=200: {"ok": True, "cards": [{"id": "c"}], "limit": limit})
    monkeypatch.setattr(svc, "knowledge_search", lambda q, limit=8: {"ok": True, "results": [{"id": q}], "limit": limit})
    monkeypatch.setattr(svc, "knowledge_files", lambda limit=500: {"ok": True, "uploads": [], "cards": [], "limit": limit})
    monkeypatch.setattr(svc, "knowledge_uploads", lambda limit=50: {"ok": True, "uploads": [{"id": "up"}], "limit": limit})
    monkeypatch.setattr(svc, "knowledge_file", lambda path: {"ok": True, "file": {"path": path}})
    monkeypatch.setattr(svc, "knowledge_delete_file", lambda path: {"ok": True, "path": path})

    def fake_draft(payload):
        seen["draft"] = payload
        return {"ok": True, "draft": {"action": "create", "card_id": payload["id"]}}

    def fake_apply(payload):
        seen["apply"] = payload
        return {"ok": True, "result": {"applied": payload["confirm"]}}

    monkeypatch.setattr(svc, "knowledge_update_draft", fake_draft)
    monkeypatch.setattr(svc, "knowledge_update_apply", fake_apply)
    monkeypatch.setattr(svc, "knowledge_import_directory", lambda payload: {
        "ok": True,
        "import": {"summary": {"candidate_files": payload["max_files"], "imported": 0}, "confirm": payload["confirm"]},
    })

    assert router.knowledge_watchlist()["sources"][0]["id"] == "amazon_ads.sponsored_products"
    assert router.knowledge_cards(limit=2)["limit"] == 2
    assert router.knowledge_search(q="否词", limit=3)["results"][0]["id"] == "否词"
    assert router.knowledge_files(limit=4)["limit"] == 4
    assert router.knowledge_uploads(limit=5)["uploads"][0]["id"] == "up"
    assert router.knowledge_file(path="uploads/a.md")["file"]["path"] == "uploads/a.md"
    assert router.knowledge_delete_file(path="uploads/a.md")["path"] == "uploads/a.md"
    body = router.KnowledgeUpdateBody(
        id="user.ops-note",
        title="Ops note",
        body="知识更新内容",
        source_url="https://advertising.amazon.com/solutions/products/sponsored-products",
        source_type="official",
        tags=["budget"],
        confirm=True,
        rebuild=False,
    )
    assert router.knowledge_update_draft(body)["draft"]["card_id"] == "user.ops-note"
    assert router.knowledge_update_apply(body)["result"]["applied"] is True
    migrated = router.knowledge_import_directory(router.KnowledgeImportDirectoryBody(max_files=6, confirm=False))
    assert migrated["import"]["summary"]["candidate_files"] == 6
    assert migrated["import"]["confirm"] is False
    assert seen["draft"]["tags"] == ["budget"]
    assert seen["apply"]["confirm"] is True
    assert seen["apply"]["rebuild"] is False


def test_knowledge_governance_routes_forward_payload(ctx, monkeypatch):
    svc, router = ctx
    seen = {}
    monkeypatch.setattr(svc, "knowledge_governance", lambda: {"ok": True, "summary": {"pending_reviews": 2}})
    monkeypatch.setattr(svc, "knowledge_coverage", lambda: {"ok": True, "coverage": {"requirements": []}})
    monkeypatch.setattr(svc, "knowledge_freshness", lambda: {"ok": True, "freshness": {"sources": []}})
    monkeypatch.setattr(svc, "knowledge_quality", lambda: {"ok": True, "quality": {"summary": {"cases": 15}}})
    monkeypatch.setattr(svc, "knowledge_changes", lambda limit=50, status="": {
        "ok": True, "summary": {"changes": limit}, "status": status, "changes": [],
    })
    monkeypatch.setattr(svc, "knowledge_reviews", lambda limit=100, event_id="": {
        "ok": True, "summary": {"reviews": limit}, "event_id": event_id, "reviews": [],
    })
    monkeypatch.setattr(svc, "knowledge_publications", lambda limit=100, event_id="": {
        "ok": True, "summary": {"publications": limit}, "event_id": event_id, "publications": [],
    })
    monkeypatch.setattr(svc, "knowledge_versions", lambda card_id="", limit=100: {
        "ok": True, "summary": {"versions": limit}, "card_id": card_id, "versions": [],
    })
    monkeypatch.setattr(svc, "knowledge_evidence", lambda limit=100: {
        "ok": True, "summary": {"evidence": limit}, "evidence": [],
    })
    monkeypatch.setattr(svc, "knowledge_evidence_schema", lambda: {"ok": True, "schema": {"type": "object"}})
    monkeypatch.setattr(svc, "knowledge_change_packet", lambda event_id, card_id="": {
        "ok": True, "packet": {"event": {"event_id": event_id}, "target": {"id": card_id}},
    })

    def review(payload):
        seen["review"] = payload
        return {"ok": True, "reviewed": payload["confirm"]}

    def draft(payload):
        seen["draft"] = payload
        return {"ok": True, "draft_ready": bool(payload["body"])}

    def apply(payload):
        seen["apply"] = payload
        return {"ok": True, "applied": payload["confirm"]}

    def sync(payload):
        seen["sync"] = payload
        return {"ok": True, "summary": {"selected": len(payload["source_ids"])}}

    def rollback(payload):
        seen["rollback"] = payload
        return {"ok": True, "rolled_back": payload["confirm"]}

    def evidence_draft(payload):
        seen["evidence_draft"] = payload
        return {"ok": True, "draft_ready": True}

    def evidence_apply(payload):
        seen["evidence_apply"] = payload
        return {"ok": True, "applied": payload.get("confirm") is True}

    monkeypatch.setattr(svc, "knowledge_review_change", review)
    monkeypatch.setattr(svc, "knowledge_change_draft", draft)
    monkeypatch.setattr(svc, "knowledge_change_apply", apply)
    monkeypatch.setattr(svc, "knowledge_sync", sync)
    monkeypatch.setattr(svc, "knowledge_version_rollback", rollback)
    monkeypatch.setattr(svc, "knowledge_evidence_draft", evidence_draft)
    monkeypatch.setattr(svc, "knowledge_evidence_apply", evidence_apply)

    assert router.knowledge_governance()["summary"]["pending_reviews"] == 2
    assert router.knowledge_coverage()["coverage"]["requirements"] == []
    assert router.knowledge_freshness()["freshness"]["sources"] == []
    assert router.knowledge_quality()["quality"]["summary"]["cases"] == 15
    assert router.knowledge_changes(limit=8, status="pending")["status"] == "pending"
    assert router.knowledge_reviews(limit=9, event_id="chg-1")["event_id"] == "chg-1"
    assert router.knowledge_publications(limit=10, event_id="")["summary"]["publications"] == 10
    assert router.knowledge_versions(card_id="user.card", limit=11)["summary"]["versions"] == 11
    assert router.knowledge_evidence(limit=12)["summary"]["evidence"] == 12
    assert router.knowledge_evidence_schema()["schema"]["type"] == "object"
    assert router.knowledge_change_packet("chg-1", "card-1")["packet"]["target"]["id"] == "card-1"
    review_body = router.KnowledgeReviewBody(
        event_id="chg-1", decision="approved", reviewer="qa", note="verified", confirm=True,
    )
    assert router.knowledge_review_change(review_body, _admin="admin")["reviewed"] is True
    rollback_body = router.KnowledgeVersionRollbackBody(
        card_id="user.card", version_id="kv-1", confirm=True, rebuild=False,
    )
    assert router.knowledge_version_rollback(rollback_body, _admin="admin")["rolled_back"] is True
    assert router.knowledge_evidence_draft({"kind": "tax_report"}, _admin="admin")["draft_ready"] is True
    assert router.knowledge_evidence_apply(
        {"kind": "tax_report", "confirm": True}, _admin="admin",
    )["applied"] is True
    draft_body = router.KnowledgeChangeDraftBody(event_id="chg-1", card_id="card-1", body="draft")
    assert router.knowledge_change_draft(draft_body, _admin="admin")["draft_ready"] is True
    apply_body = router.KnowledgeChangeApplyBody(
        event_id="chg-1", card_id="card-1", body="draft", confirm=True, rebuild=False,
    )
    assert router.knowledge_change_apply(apply_body, _admin="admin")["applied"] is True
    assert router.knowledge_sync(router.KnowledgeSyncBody(source_ids=["source-1"], force=True), _admin="admin")["ok"] is True
    assert seen["review"]["decision"] == "approved"
    assert seen["review"]["reviewer"] == "admin"
    assert seen["review"]["reviewer_source"] == "ops_authenticated_admin"
    assert "identity_verified" not in seen["review"]
    assert seen["rollback"]["actor"] == "admin"
    assert seen["rollback"]["actor_source"] == "ops_authenticated_admin"
    assert seen["evidence_draft"]["actor"] == "admin"
    assert seen["evidence_apply"]["actor_source"] == "ops_authenticated_admin"
    assert seen["apply"]["rebuild"] is False
    assert seen["sync"]["source_ids"] == ["source-1"]


def test_knowledge_upload_route_encodes_file(ctx, monkeypatch):
    svc, router = ctx
    seen = {}

    class FakeUpload:
        filename = "note.md"

        async def read(self, _limit):
            return b"# Note\n\nupload body"

    def fake_upload(payload):
        seen.update(payload)
        return {"ok": True, "upload": {"id": "up1"}}

    monkeypatch.setattr(svc, "knowledge_upload", fake_upload)
    monkeypatch.setattr(svc, "knowledge_upload_apply", lambda payload: {"ok": True, "result": {"applied": payload["confirm"]}})

    try:
        result = asyncio.run(router.knowledge_upload(
            file=FakeUpload(),
            title="Note",
            id="user.note",
            source_url="https://example.com",
            source_type="official",
            confidence="high",
            license="public_summary",
            tags="a,b",
            confirm=False,
            rebuild=False,
        ))
    finally:
        asyncio.set_event_loop(asyncio.new_event_loop())
    assert result["upload"]["id"] == "up1"
    assert seen["filename"] == "note.md"
    assert seen["content_base64"]
    assert seen["tags"] == ["a", "b"]
    assert seen["rebuild"] is False
    assert router.knowledge_upload_apply(router.KnowledgeUploadApplyBody(upload_id="up1", confirm=True))["result"]["applied"] is True


def test_code_bundle_validates_and_forwards_payload(ctx, monkeypatch, tmp_path):
    svc, router = ctx
    seen = {}

    def fake_bundle(payload):
        seen.update(payload)
        return {"ok": True, "bundle": {"mode": "read-only-task-bundle"}}

    monkeypatch.setattr(svc, "code_bundle", fake_bundle)
    monkeypatch.setattr(svc, "code_apply_loop", lambda payload: {
        "ok": True,
        "run": {"mode": "execute" if payload["execute"] else "dry-run"},
    })
    body = router.CodeBundleBody(
        root=str(tmp_path),
        goal="fix tests",
        test_output="failed",
        limit=4,
    )
    result = router.code_bundle(body)
    assert result["bundle"]["mode"] == "read-only-task-bundle"
    assert seen == {"root": str(tmp_path), "goal": "fix tests", "test_output": "failed", "limit": 4}

    loop = router.code_apply_loop(router.CodeApplyLoopBody(
        root=str(tmp_path),
        spec={"ops": []},
        execute=False,
        persist=False,
    ))
    assert loop["run"]["mode"] == "dry-run"


def test_service_management_routes_forward_payload(ctx, monkeypatch):
    svc, router = ctx
    seen = {}
    monkeypatch.setattr(svc, "service_status", lambda host="", port=None: {"ok": True, "service": {"host": host, "port": port}})
    monkeypatch.setattr(svc, "service_logs", lambda lines=80: {"ok": True, "logs": {"lines": ["x"], "limit": lines}})
    def fake_start(payload):
        seen["start"] = payload
        return {"ok": True}

    def fake_stop(payload):
        seen["stop"] = payload
        return {"ok": True}

    def fake_autostart(payload):
        seen["autostart"] = payload
        return {"ok": True}

    monkeypatch.setattr(svc, "service_start", fake_start)
    monkeypatch.setattr(svc, "service_stop", fake_stop)
    monkeypatch.setattr(svc, "service_autostart", fake_autostart)

    assert router.service_status(host="127.0.0.1", port=8765)["service"]["port"] == 8765
    assert router.service_logs(lines=3)["logs"]["limit"] == 3
    assert router.service_start(router.ServiceStartBody(host="127.0.0.1", port=9876, api_token="secret"))["ok"] is True
    assert router.service_stop(router.ServiceStopBody(force=True))["ok"] is True
    assert router.service_autostart(router.ServiceAutostartBody(port=9876))["ok"] is True
    assert seen["start"]["port"] == 9876
    assert seen["start"]["api_token"] == "secret"
    assert seen["stop"]["force"] is True
    assert seen["autostart"]["port"] == 9876


def test_model_config_sync_forwards_settings(ctx, monkeypatch):
    svc, _router = ctx
    calls = []

    def fake_request(method, path, payload=None, **_kwargs):
        calls.append((method, path, payload))
        return {"ok": True, "model": {"model": payload["model"]}}

    monkeypatch.setattr(svc, "request_json", fake_request)
    result = svc.sync_model_settings({
        "ivyea_agent_provider": "openrouter",
        "ivyea_agent_model": "anthropic/claude-sonnet-4.6",
        "ivyea_agent_api_key": "sk-secret",
        "ivyea_agent_base_url": "",
    }, force=True)

    assert result["ok"] is True
    assert calls == [("POST", "/v1/model/configure", {
        "provider": "openrouter",
        "model": "anthropic/claude-sonnet-4.6",
        "api_key": "sk-secret",
    })]


def test_ops_tools_permission_filter_and_bridge_token(ctx):
    _svc, router = ctx
    from app.core.security import current_user
    from app.services import seller_os_tools

    current_user.set({"id": 7, "role": "user", "email": "u@example.com", "permissions": ["listing"]})
    tools = seller_os_tools.list_tools()
    mods = set(tools["modules"])
    names = {row["name"] for row in tools["tools"]}
    # 能力注册表就绪时目录列接口名，没就绪时列老工具名 —— 认板块，不认名字
    assert {"listing", "market"} <= mods  # market 是 base module
    assert "servmon" not in mods and "monitor" not in mods and "monitor_token_usage" not in names

    token = seller_os_tools.issue_bridge_token()
    current_user.set(None)
    listed = router.bridge_tools(router.OpsToolsListBody(module="listing"), authorization=f"Bearer {token}")
    assert listed["principal"]["email"] == "u@example.com"
    assert {row["name"] for row in listed["tools"]} & {"listing_projects", "listing.projects"}


def test_unavailable_agent_maps_to_503(ctx, monkeypatch):
    svc, router = ctx
    monkeypatch.setattr(svc, "bootstrap", lambda: (_ for _ in ()).throw(svc.IvyeaAgentUnavailable("down")))

    with pytest.raises((HTTPException, ServiceError)) as exc:
        router.bootstrap()
    assert exc.value.status_code == 503
    assert "SellerAgent 不可用" in exc.value.detail


def test_service_availability_handles_unreachable(ctx, monkeypatch):
    svc, _router = ctx
    monkeypatch.setattr(svc, "request_json", lambda *a, **k: (_ for _ in ()).throw(svc.IvyeaAgentUnavailable("offline")))

    body = svc.availability()
    assert body["ok"] is False
    assert body["available"] is False
    assert "offline" in body["error"]


# ── 轮次跑着的时候还能说话：追加指令 / 选项卡 / 活轮清单 ──────────────────────

def _own_session(router, monkeypatch, allowed: set[str]):
    """把归属校验按 allowed 名单短路 —— 这几条路由的第一道闸就是它。"""
    monkeypatch.setattr(router.console_sessions, "can_access",
                        lambda sid, principal, is_admin: sid in allowed)


def test_inject_forwards_to_the_running_turn(ctx, monkeypatch):
    svc, router = ctx
    seen = {}
    def fake_inject(payload):
        seen["p"] = payload
        return {"ok": True, "accepted": True}

    monkeypatch.setattr(svc, "chat_inject", fake_inject)
    _own_session(router, monkeypatch, {"s1"})

    out = router.chat_inject(router.ChatInjectBody(session_id="s1", text="顺便把标题也改了"),
                             info={"user": "u1", "is_admin": False})
    assert out["accepted"] is True
    assert seen["p"] == {"session_id": "s1", "text": "顺便把标题也改了"}


def test_inject_refuses_someone_elses_session(ctx, monkeypatch):
    svc, router = ctx
    monkeypatch.setattr(svc, "chat_inject", lambda payload: {"ok": True, "accepted": True})
    _own_session(router, monkeypatch, set())
    with pytest.raises((HTTPException, ServiceError)) as exc:
        router.chat_inject(router.ChatInjectBody(session_id="s1", text="x"),
                           info={"user": "u1", "is_admin": False})
    assert exc.value.status_code == 403


def test_question_ownership_is_judged_by_the_session_not_by_memory(ctx, monkeypatch):
    """选项卡的归属看会话（落在库里，ops 重启还在），不看内存里的 request_id 登记表。

    用那张表的代价是：ops 一重启，用户面前那张卡就点不动了，而 agent 那边还老实
    等着人选 —— 只能干等五分钟超时。会话归属没有这个问题。
    """
    svc, router = ctx
    seen = {}

    def fake_question(payload):
        seen["p"] = payload
        return {"ok": True}

    monkeypatch.setattr(svc, "chat_question", fake_question)
    _own_session(router, monkeypatch, {"s1"})
    # 注意：没有任何 _remember_approval_owner —— 这正是"ops 刚重启"的状态
    assert router.chat_question(
        router.ChatQuestionBody(request_id="r1", session_id="s1", answers={"投递语义": "真注入"}),
        info={"user": "u1", "is_admin": False})["ok"]
    assert seen["p"] == {"request_id": "r1", "answers": {"投递语义": "真注入"}}

    _own_session(router, monkeypatch, set())
    with pytest.raises((HTTPException, ServiceError)) as exc:
        router.chat_question(router.ChatQuestionBody(request_id="r1", session_id="s1",
                                                     answers={"q": "a"}),
                             info={"user": "u2", "is_admin": False})
    assert exc.value.status_code == 403


def test_question_double_answer_reads_as_conflict_not_server_error(ctx, monkeypatch):
    """另一个页签先选了 —— 那是 409，不是"服务器坏了"。"""
    svc, router = ctx

    def boom(_payload):
        raise ServiceError(status_code=502, detail="IvyeaAgent HTTP 404")

    monkeypatch.setattr(svc, "chat_question", boom)
    _own_session(router, monkeypatch, {"s1"})
    with pytest.raises((HTTPException, ServiceError)) as exc:
        router.chat_question(router.ChatQuestionBody(request_id="r2", session_id="s1",
                                                     answers={"q": "a"}),
                             info={"user": "u1", "is_admin": False})
    assert exc.value.status_code == 409


def test_live_sessions_filters_by_ownership(ctx, monkeypatch):
    svc, router = ctx
    monkeypatch.setattr(svc, "chat_live_sessions",
                        lambda: {"ok": True, "sessions": [{"id": "mine"}, {"id": "theirs"}]})
    _own_session(router, monkeypatch, {"mine"})
    out = router.chat_live_sessions(info={"user": "u1", "is_admin": False})
    assert out["available"] is True
    assert [r["id"] for r in out["sessions"]] == ["mine"]


def test_live_sessions_says_unavailable_instead_of_empty(ctx, monkeypatch):
    """agent 没起时必须说"问不到"——回空列表会让正在跑的会话看着像已经停了。"""
    svc, router = ctx

    def down():
        raise ServiceError(status_code=503, detail="down")

    monkeypatch.setattr(svc, "chat_live_sessions", down)
    out = router.chat_live_sessions(info={"user": "u1", "is_admin": False})
    assert out == {"ok": True, "available": False, "sessions": []}


def test_interactive_flag_only_travels_when_the_caller_asks_for_it(ctx, monkeypatch):
    """选项卡是 opt-in：不带 interactive 的调用方（服务端自己读流的那几处）
    收到的 payload 与改动前逐字一致，agent 那边也就不会弹出没人能点的卡片。"""
    svc, router = ctx
    seen = {}

    def fake_chat(payload):
        seen.setdefault("payloads", []).append(payload)
        return {"ok": True, "text": "hi"}

    monkeypatch.setattr(svc, "chat", fake_chat)
    router.chat(router.ChatBody(message="你好"), FakeRequest(), info=ADMIN)
    router.chat(router.ChatBody(message="你好", interactive=True), FakeRequest(), info=ADMIN)

    plain, interactive = seen["payloads"]
    assert "interactive" not in plain
    assert interactive["interactive"] is True


def test_cancel_forwards_and_checks_ownership(ctx, monkeypatch):
    """「停止」现在是真停止：把中止请求转给 agent，且只能停自己的会话。"""
    svc, router = ctx
    seen = {}

    def fake_cancel(payload):
        seen["p"] = payload
        return {"ok": True, "cancelled": True}

    monkeypatch.setattr(svc, "chat_cancel", fake_cancel)
    _own_session(router, monkeypatch, {"s1"})
    out = router.chat_cancel(router.ChatCancelBody(session_id="s1"),
                             info={"user": "u1", "is_admin": False})
    assert out["cancelled"] is True
    assert seen["p"] == {"session_id": "s1"}

    _own_session(router, monkeypatch, set())
    with pytest.raises((HTTPException, ServiceError)) as exc:
        router.chat_cancel(router.ChatCancelBody(session_id="s1"),
                           info={"user": "u1", "is_admin": False})
    assert exc.value.status_code == 403


@pytest.fixture
def catalog_login(ctx, monkeypatch, tmp_path):
    svc, router = ctx
    state = {"login": "one", "key": "authenticated+refresh", "calls": 0, "source": "live"}
    cache = tmp_path / "private" / "models.json"

    def remote(method, path, **kwargs):
        assert method == "GET"
        if path == "/health":
            return {"model": {"provider": "openai-codex", "model": "running"}}
        if path == "/v1/model/providers":
            return {"ok": True, "providers": [
                {"id": "openai-codex", "key_status": state["key"], "models": ["old"], "default_model": "old"},
                {"id": "other", "key_status": "configured", "models": ["original"]},
            ]}
        assert path == "/v1/model/providers/openai-codex/models?refresh=1"
        state["calls"] += 1
        if state.get("error"):
            raise state["error"]("private diagnostic")
        name = state["login"]
        if state.get("switch"):
            state["login"] = "different"
        return {"ok": True, "catalog": {"ok": True, "source": state["source"], "models": [name, name, "next"]}}

    monkeypatch.setattr(svc, "_catalog_path", lambda: cache)
    monkeypatch.setattr(svc, "_catalog_scope", lambda: state["login"])
    monkeypatch.setattr(svc, "request_json", remote)

    def read(force=False):
        result = router.model_providers("openai-codex" if force else "")
        row, = result["providers"]  # 未启用的服务商只能在管理员清单中看到
        assert row["current_model"] == result["active"]["model"] == "running"
        assert not row["default_model"] and "old" not in row["models"] and "running" not in row["models"]
        assert row["model_count"] == len(row["models"])
        assert "private diagnostic" not in str(result)
        return row

    return state, read, cache, svc


def test_subscription_directory_lifetime_and_refresh(catalog_login):
    import json
    state, read, cache, svc = catalog_login
    assert read()["catalog_source"] == "live"
    assert cache.stat().st_mode & 0o777 == 0o600
    assert read()["models"] == ["one", "next"] and read()["catalog_source"] == "cache"
    assert state["calls"] == 1
    assert read(True)["catalog_source"] == "live"
    data = json.loads(cache.read_bytes())
    data["at"] -= svc._CATALOG_TTL + 1
    cache.write_text(json.dumps(data))
    assert read()["catalog_source"] == "live" and state["calls"] == 3
    cache.write_text("broken")
    assert read()["catalog_source"] == "live" and state["calls"] == 4


def test_subscription_failure_never_falls_back_to_builtins_or_other_login(catalog_login):
    state, read, cache, svc = catalog_login
    state["source"] = "builtin"
    assert read()["models"] == [] and not cache.exists()
    state["source"] = "live"
    assert read()["models"] == ["one", "next"]
    state["error"] = svc.IvyeaAgentError
    stale = read(True)
    assert stale["catalog_source"] == "stale" and stale["catalog_warning"] and stale["models"] == ["one", "next"]
    state["login"] = "two"
    assert read()["models"] == []
    state["error"] = None
    assert read()["models"] == ["two", "next"]
    state["key"] = "missing:oauth"
    assert read()["models"] == []
    state["key"] = "authenticated"
    state["error"] = svc._CatalogLoginError
    assert read(True)["models"] == [] and not cache.exists()
    assert read()["catalog_source"] == "unavailable"


def test_subscription_discards_inflight_login_change_and_uncertain_cache(catalog_login):
    state, read, cache, _ = catalog_login
    state["switch"] = True
    row = read()
    assert not row["models"] and row["catalog_warning"] and not cache.exists()
    state.update(switch=False, login="", source="builtin")
    assert not read()["models"] and not cache.exists()


def test_model_switches_enforced_before_calls_and_save(catalog_login, monkeypatch):
    from app.core import hub_settings as hs
    from app.services import settings_center as center
    state, _, _, svc = catalog_login
    cfg = {"ivyea_agent_provider": "openai-codex", "ivyea_agent_model": "one"}
    monkeypatch.setattr(hs, "load", lambda: dict(cfg))
    monkeypatch.setattr(hs, "save", lambda changes: cfg.update(changes) or dict(cfg))

    def patch(**changes):
        return asyncio.run(center.patch_settings(center.SettingsPatch(settings=changes)))

    def toggle(provider, enabled, hidden):
        patch(model_access={provider: {"enabled": enabled, "disabled_models": hidden}})

    admin = svc.model_providers(manage=True)
    assert [r["id"] for r in admin["providers"]] == ["openai-codex"]
    assert not next(r for r in admin["management"] if r["id"] == "other")["enabled"]
    with pytest.raises(ServiceError, match="当前主脑"):
        toggle("openai-codex", False, [])
    for protected in ["running", "one"]:
        with pytest.raises(ServiceError, match="当前主脑"):
            toggle("openai-codex", True, [protected])
    with pytest.raises(ServiceError):
        toggle("other", "false", [])
    with pytest.raises(ServiceError):
        toggle("nonexistent", True, [])
    with pytest.raises(ServiceError):
        patch(model_access={}, ivyea_agent_model="next")
    with pytest.raises(ServiceError):
        patch(ivyea_agent_provider="other", ivyea_agent_model="original")
    assert "model_access" not in cfg
    toggle("openai-codex", True, ["next"])
    assert svc.model_providers(refresh="openai-codex")["providers"][0]["models"] == ["one"]
    for callback in (svc.chat, svc.chat_stream):
        for mid in ("openai-codex:next", "other:original", "bedrock:x:0", "unknown"):
            with pytest.raises(ServiceError):
                callback({"model": mid})
    with pytest.raises(ServiceError):
        svc.provider_probe("openai-codex", {"model": "next"})
    with pytest.raises(ServiceError):
        patch(ivyea_agent_model="next")
    toggle("other", True, [])
    assert svc.model_providers()["providers"][1]["models"] == ["original"]
    svc._check_turn({"model": "other:original"})
    toggle("other", False, [])
    with pytest.raises(ServiceError):
        svc._check_turn({"model": "other:original"})
    toggle("openai-codex", True, [])
    svc._check_turn({"model": "openai-codex:next"})
    assert cfg["ivyea_agent_model"] == "one"
    assert state["calls"] == 2


def test_model_switch_admin_list_and_defaults(ctx, monkeypatch):
    from app.core import security, hub_settings
    svc, router = ctx
    monkeypatch.setattr(hub_settings, "load", lambda: {"ivyea_agent_provider": "openai-codex"})
    monkeypatch.setattr(svc, "request_json", lambda *a, **k: {"ok": True, "providers": [
        {"id": "ollama", "key_status": "none", "models": ["example"]},
        {"id": "bedrock", "key_status": "aws_sdk", "models": ["test:v1:0"]}]})
    assert router.model_providers()["providers"] == []
    token = security.current_user.set({"role": "employee"})
    try:
        with pytest.raises(HTTPException) as err:
            router.model_providers(manage=True)
        assert err.value.status_code == 403
        security.current_user.set({"role": "admin"})
        rows = router.model_providers(manage=True)["management"]
        assert [p["id"] for p in rows[:2]] == ["ollama", "bedrock"]
        assert not any(p["enabled"] for p in rows[:2])
    finally:
        security.current_user.reset(token)


def test_browser_only_sources_never_overwrite_verified_snapshots(ctx, monkeypatch):
    svc, _ = ctx
    dynamic = "amazon_ads.reports_help"
    freshness = {"sources": [{"id": dynamic}, {"id": "direct"}], "summary": {"monitor_sources": 2}}
    posts = []

    def request(method, path, payload=None, **kw):
        if method == "GET":
            return {"freshness": freshness}
        posts.append(payload)
        return {"ok": True}

    monkeypatch.setattr(svc, "request_json", request)
    assert svc.knowledge_governance()["freshness"]["sources"][0]["browser_required"]
    for selected in ([], ["direct", dynamic]):
        assert svc.knowledge_sync({"source_ids": selected, "force": True})["browser_required"] == [dynamic]
    with pytest.raises(ServiceError, match="浏览器"):
        svc.knowledge_sync({"source_ids": [dynamic], "force": True})
    freshness["sources"].pop()
    with pytest.raises(ServiceError, match="清单"):
        svc.knowledge_sync({})
    assert posts == [{"source_ids": ["direct"], "force": True}] * 2
