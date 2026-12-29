"""连接中心：GET /api/connections · POST /api/connections/{id}/check

普通账号仅查看连接状态。探测、上游响应、店铺数量和诊断记录由管理员查看。
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from app.core.security import require_admin, require_user_info
from app.services import connections as conn

router = APIRouter()


@router.get("/connections")
async def list_connections(info: Dict[str, Any] = Depends(require_user_info)) -> Dict[str, Any]:
    snap = conn.snapshot()
    if info.get("role") != "admin":
        items = [
            {"id": row["id"], "name": row["name"], "state": row["state"], "pitch": row["pitch"],
             "summary": "", "detail": "", "kind": "", "kind_label": "", "next": "", "checked_at": 0}
            for row in snap["items"]
        ]
        return {"items": items, "checking": []}
    # 不挡这次请求：过期的在后台浅查，前端看到 checking 里有谁就过几秒再拉一次。
    conn.start_background_refresh(snap["stale"])
    return {"items": snap["items"], "checking": conn.checking()}


# ── 数据源健康（接口契约 / 金丝雀 / 运行时漂移，见 services/source_health.py、source_canary.py）──

@router.get("/connections/source-health")
async def source_health_status(_u: str = Depends(require_admin)) -> Dict[str, Any]:
    from app.services import source_health
    return source_health.status("sorftime")


@router.post("/connections/source-health/check")
async def source_health_check(canary: bool = False, _u: str = Depends(require_admin)) -> Dict[str, Any]:
    """立刻比一次接口清单（不花点）；canary=true 时再跑一次金丝雀（约 30 点）。"""
    from app.services import source_canary, source_health
    if not source_health.configured("sorftime"):
        raise HTTPException(status_code=400, detail="还没配 Sorftime Key")
    await source_canary.check_contract("sorftime")
    if canary:
        await source_canary.run_canary("sorftime")
    return source_health.status("sorftime")


@router.post("/connections/{cid}/check")
async def check_connection(cid: str, deep: bool = True, _u: str = Depends(require_admin)) -> Dict[str, Any]:
    if cid not in conn.IDS:
        raise HTTPException(status_code=404, detail=f"没有这个连接：{cid}")
    return await conn.check(cid, deep=deep)

