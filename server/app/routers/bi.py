"""经营分析。原管理员沿用历史仓，统一登录账号管理自己的领星只读连接与数据仓。"""
from __future__ import annotations

from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from app.core import security
from app.core.security import require_user_info, workspace_id
from app.routers import personal_store
from app.services.bi import connection
from app.services.bi import query as _q
from app.services.bi import scope
from app.services.bi import sync as _sync


async def require_bi(user: dict = Depends(require_user_info)) -> None:
    # require_user_info 在工作线程中执行。必须确认请求中间件绑定的身份与之一致。
    personal = workspace_id() is not None and "bi" in user.get("permissions", [])
    if security.current_user.get() != user or (user["role"] != "admin" and not personal):
        raise HTTPException(403, "仅限工作区所有者")


router = APIRouter(dependencies=[Depends(require_bi)])
router.include_router(personal_store.router)


def require_personal() -> None:
    if workspace_id() is None:
        raise HTTPException(403, "本地管理员请使用原领星配置入口")


class Currency(BaseModel):
    model_config = ConfigDict(extra="forbid")
    currency: Literal["USD", "CNY"]


@router.patch("/currency", dependencies=[Depends(require_personal)])
async def set_currency(body: Currency) -> dict:
    if _sync.running():
        raise HTTPException(409, "同步或核验进行中，请稍后切换币种")
    return connection.set_currency(body.currency)


@router.put("/connection", dependencies=[Depends(require_personal)])
async def save_connection(body: dict) -> dict:
    if _sync.running():
        raise HTTPException(409, "同步或核验进行中，请稍后修改连接")
    try:
        return connection.save(body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@router.post("/catalog", dependencies=[Depends(require_personal)])
async def verify_catalog() -> dict:
    if _sync.running():
        raise HTTPException(409, "同步或核验进行中，请稍后再试")
    try:
        async with _sync.current_state().lock:
            return await connection.verify_catalog()
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None



def _filters(start: str, end: str, sids: str):
    try:
        return _q.filters(start, end, sids)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/status")
async def status() -> Dict[str, Any]:
    result = _sync.status()
    if workspace_id() is not None:
        result["personal"] = connection.summary()
        # 上游错误可能含有凭据或请求地址，不回传原始错误。
        result["connection"] = {"ok": result["connection"]["ok"], "error": "", "hint": "",
                                "checked_at": result["connection"]["checked_at"]}
    return result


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
