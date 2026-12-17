"""经营分析（BI）。挂 require_admin：和 /api/cockpit、/api/store 一样是自家店铺经营数据。

页面只读本地数据仓，不现查领星；数据怎么来的见 services/bi/sync.py。
"""
from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from app.core.security import require_admin
from app.services.bi import query as _q
from app.services.bi import scope
from app.services.bi import sync as _sync

router = APIRouter(dependencies=[Depends(require_admin)])

def _filters(start: str, end: str, sids: str):
    try:
        return _q.filters(start, end, sids)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/status")
async def status() -> Dict[str, Any]:
    return _sync.status()


class SyncBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sids: list[StrictInt] = Field(min_length=1, max_length=scope.MAX_DAYS)
    start: str
    end: str
    mode: Literal["missing", "refresh", "retry"] = "missing"
    preview_id: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def require_selection(cls, body):
        if isinstance(body, dict) and not all(body.get(k) for k in ("sids", "start", "end")):
            raise ValueError("请到经营分析选择店铺和日期，预览后同步")
        return body


@router.post("/sync")
async def sync_now(body: SyncBody) -> Dict[str, Any]:
    """不带预览凭据只返回计划，带凭据重新校验通过后才启动。"""
    try:
        return _sync.manual(**body.model_dump())
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/overview")
def overview(start: str = "", end: str = "", sids: str = "", compare: bool = True) -> Dict[str, Any]:
    s, e, ids = _filters(start, end, sids)
    return _q.overview(s, e, ids, compare=compare)


@router.get("/table")
def table(dim: str = "asin", start: str = "", end: str = "", sids: str = "",
          sort: str = "amount", desc: bool = True, limit: int = 200, offset: int = 0,
          q: str = "", compare: bool = True) -> Dict[str, Any]:
    if dim not in _q.DIMS:
        raise HTTPException(400, f"dim 只能是 {', '.join(sorted(_q.DIMS))}")
    s, e, ids = _filters(start, end, sids)
    return _q.table(dim, s, e, ids, sort=sort, desc=desc, limit=limit, offset=offset, q=q, compare=compare)


@router.get("/export")
def export(dim: str = "asin", start: str = "", end: str = "", sids: str = "",
           sort: str = "amount", q: str = "", compare: bool = True, desc: bool = True) -> Response:
    if dim not in _q.DIMS:
        raise HTTPException(400, f"dim 只能是 {', '.join(sorted(_q.DIMS))}")
    s, e, ids = _filters(start, end, sids)
    body = _q.export_csv(dim, s, e, ids, sort=sort, q=q, compare=compare, desc=desc)
    name = f"bi-{dim}-{s}_{e}.csv"
    return Response(content=body.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
