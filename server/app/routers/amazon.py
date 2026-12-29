"""Amazon operations endpoints.

Two groups:
1. Stub endpoints kept for the existing frontend (asin/inspect, listing/demo).
2. Real ASIN audit job API backed by claude CLI + sorftime/sif MCP.
"""
from __future__ import annotations

import asyncio
import re
from threading import Lock
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.core import hub_settings
from app.core.security import require_personal_workspace, require_user
from app.services import asin_audit
from app.services.asin_audit import ASIN_RE, AuditStartResult, AuditStatusResult

router = APIRouter()


_SOURCE_KEYS = {"sorftime": "sorftime_key", "sellersprite": "sellersprite_key", "sif": "sif_key"}
_sif_lock = Lock()
_connecting: set[int] = set()


def _source_key(provider: str) -> str:
    if provider not in _SOURCE_KEYS:
        raise HTTPException(400, "请选择个人市场数据源")
    return _SOURCE_KEYS[provider]


@router.get("/source", dependencies=[Depends(require_personal_workspace)])
def personal_source(provider: str = "sorftime") -> dict:
    from app.services import custom_source_registry as registry
    stored = hub_settings.load(strict=True)
    if provider != "all":
        return {"configured": bool(stored[_source_key(provider)])}
    sif = registry.get("custom:sif-mcp") or {}
    return {"configured": {name: bool(stored[k]) for name, k in _SOURCE_KEYS.items()},
            "sif_surfaces": registry.derive_surfaces(sif.get("capabilities") or {}) if stored["sif_key"] else []}


def _store_source(provider: str, key: str) -> dict:
    from app.services import custom_source_registry as registry
    if provider == "sif":
        with _sif_lock:
            registry.replace_personal_sif(key)
    else:
        hub_settings.save({_source_key(provider): key})
    return personal_source(provider)


@router.put("/source", dependencies=[Depends(require_personal_workspace)])
def save_personal_source(body: dict, provider: str = "sorftime") -> dict:
    key = body.get("key")
    if not (set(body) == {"key"} and isinstance(key, str)
            and re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,512}", key.strip())):
        raise HTTPException(400, "请检查个人数据源密钥")
    return _store_source(provider, key.strip())


@router.delete("/source", dependencies=[Depends(require_personal_workspace)])
def clear_personal_source(provider: str = "sorftime") -> dict:
    return _store_source(provider, "")


@router.post("/source/sif/connect", dependencies=[Depends(require_personal_workspace)])
async def connect_sif() -> dict:
    """Explicit opt-in only. Discover capabilities on SIF without modifying host integrations."""
    from app.core.security import workspace_id
    from app.services import auto_wire_sources, custom_source_autoconfig, custom_source_registry

    uid = workspace_id()
    if uid is None:
        raise HTTPException(403, "需要个人工作区")
    with _sif_lock:
        key = hub_settings.get("sif_key")
        if not key:
            raise HTTPException(400, "请先保存个人 SIF 密钥")
        if uid in _connecting:
            raise HTTPException(409, "正在接入 SIF，请稍后查看")
        _connecting.add(uid)
    try:
        cfg = custom_source_registry.validate({
            **auto_wire_sources.SIF, "enabled": True,
            "auth": {"mode": "header", "name": "secret-key", "value": key},
        })
        try:
            result = await asyncio.wait_for(custom_source_autoconfig.autoconfigure(
                cfg, **auto_wire_sources.SIF_SAMPLE), timeout=85)
        except Exception:
            raise HTTPException(502, "接入 SIF 失败，请核对密钥和额度。已发出的采样可能消耗额度。") from None
        caps = result["source"]["capabilities"]
        if not custom_source_registry.derive_surfaces(caps):
            raise HTTPException(422, "未找到可用于看板或调研的能力，已保留原设置")
        with _sif_lock:
            if key != hub_settings.get("sif_key"):
                raise HTTPException(409, "密钥已更改，请刷新后重新接入")
            custom_source_registry.replace_personal_sif(key, caps)
        return personal_source("all")
    finally:
        with _sif_lock:
            _connecting.discard(uid)


# ---------- legacy stub endpoints (do not break existing UI) ----------

class AsinInspectBody(BaseModel):
    asin: str = Field(..., description="10-char Amazon ASIN, e.g. B08N5WRWNW")


class AsinInspectResult(BaseModel):
    asin: str
    valid: bool
    marketplace_hint: str
    note: str


@router.post("/asin/inspect", response_model=AsinInspectResult)
def asin_inspect(
    body: AsinInspectBody,
    _user: str = Depends(require_user),
) -> AsinInspectResult:
    asin = body.asin.strip().upper()
    if not ASIN_RE.match(asin):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ASIN must be exactly 10 alphanumeric characters",
        )
    hint = "US" if asin.startswith("B0") else "unknown"
    return AsinInspectResult(
        asin=asin,
        valid=True,
        marketplace_hint=hint,
        note="格式有效。使用下方「深度审计」启动完整分析。",
    )


class ListingDemoResult(BaseModel):
    title_score: int
    bullet_count: int
    suggestions: List[str]


@router.get("/listing/demo", response_model=ListingDemoResult)
def listing_demo(_user: str = Depends(require_user)) -> ListingDemoResult:
    return ListingDemoResult(
        title_score=72,
        bullet_count=5,
        suggestions=[
            "title too long, trim to 75 chars or fewer",
            "bullet 3 lacks a benefit keyword",
            "missing material keyword in title",
        ],
    )


# ---------- ASIN deep audit job API ----------


class AuditStartBody(BaseModel):
    asin: str = Field(..., min_length=10, max_length=10)
    marketplace: str = Field(default="US", min_length=2, max_length=3)
    mode: str = Field(default="full", description="full | rewrite_only")
    runner: str = Field(
        default="auto",
        description="auto | ivyea-agent | hermes | codex | claude",
    )
    source: str = Field(default="", max_length=40,
                        description="取证优先用哪家数据源；空 = 全部已接的（见 GET /audit/sources）")


@router.get("/audit/runners")
def audit_runners(_user: str = Depends(require_user)) -> Dict[str, Any]:
    """Return availability of each agent CLI for the UI selector."""
    return {"runners": asin_audit.runner_status()}


@router.get("/audit/sources")
def audit_sources_list(_user: str = Depends(require_user)) -> Dict[str, Any]:
    """「数据源」选择器：全部已接的 + 每家（没配好的也列出来、灰掉、写明缺什么）。"""
    from app.services import audit_sources
    return {"sources": audit_sources.options()}


@router.post("/audit/start", response_model=AuditStartResult)
async def audit_start(
    body: AuditStartBody,
    _user: str = Depends(require_user),
) -> AuditStartResult:
    return await asin_audit.start(body.asin, body.marketplace, body.mode, body.runner, body.source)


@router.get("/audit/list")
def audit_list(
    limit: int = 20,
    _user: str = Depends(require_user),
) -> Dict[str, Any]:
    return asin_audit.overview(limit)


@router.post("/audit/clear-failed")
def audit_clear_failed(
    _user: str = Depends(require_user),
) -> Dict[str, Any]:
    removed = asin_audit.clear_failed()
    return {"removed": removed}


@router.post("/audit/{job_id}/cancel")
def audit_cancel(
    job_id: str,
    _user: str = Depends(require_user),
) -> Dict[str, Any]:
    """停止还在跑的审计（agent 一直在调付费数据源，要能停）。"""
    if not asin_audit.cancel_job(job_id):
        raise HTTPException(status_code=409, detail="这个任务没有在跑（已经结束，或服务重启前留下的）")
    return {"cancelling": True}


@router.delete("/audit/{job_id}")
def audit_delete(
    job_id: str,
    _user: str = Depends(require_user),
) -> Dict[str, Any]:
    ok = asin_audit.delete_job(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="job not found or still running")
    return {"deleted": True}


@router.get("/audit/{job_id}", response_model=AuditStatusResult)
def audit_get(
    job_id: str,
    _user: str = Depends(require_user),
) -> AuditStatusResult:
    return asin_audit.status_of(job_id)


@router.get("/audit/{job_id}/download")
def audit_download(
    job_id: str,
    fmt: str = "md",
    _user: str = Depends(require_user),
) -> FileResponse:
    if fmt not in ("md", "json", "xlsx", "html"):
        raise HTTPException(status_code=400, detail="fmt must be md, json, xlsx or html")
    path = asin_audit.download_path(job_id, fmt)
    if path is None:
        if fmt == "xlsx":
            detail = "artifact not available (xlsx 需要 report.json；请先等任务跑完再下载)"
        elif fmt == "html":
            detail = "artifact not available (html 需要 report.md 或 report.json；请先等任务跑完再下载)"
        else:
            detail = "artifact not available"
        raise HTTPException(status_code=404, detail=detail)
    media_map = {
        "md": "text/markdown",
        "json": "application/json",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "html": "text/html; charset=utf-8",
    }
    filename = f"asin-audit-{job_id}.{fmt}"
    return FileResponse(
        path,
        media_type=media_map[fmt],
        filename=filename,
    )
