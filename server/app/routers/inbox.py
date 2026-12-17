"""收件箱：GET 聚合，POST 标记已读。见 services/inbox_service。"""
from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.security import require_user_info
from app.services import inbox_service as _inbox

router = APIRouter()


def _who(info: Dict[str, Any]) -> tuple[str, bool]:
    return str(info.get("email") or info.get("id") or ""), (info.get("role") == "admin")


class ReadBody(BaseModel):
    ids: List[str] = Field(default_factory=list, max_length=500)


@router.get("")
def inbox(info: Dict[str, Any] = Depends(require_user_info)) -> Dict[str, Any]:
    principal, is_admin = _who(info)
    return _inbox.collect(principal, is_admin)


def _readable_ids(info: Dict[str, Any], *, require_complete: bool = False) -> List[str]:
    principal, is_admin = _who(info)
    result = _inbox.collect(principal, is_admin, include_history=True)
    # 页面打开后到点击前，来源有可能刚刚不可用。不能把部分成功报成全部已读。
    if require_complete and result["errors"]:
        raise HTTPException(503, "收件箱读取不完整，未标记全部已读。请重新读取。")
    return [it["id"] for it in result["items"] if not it.get("sticky")]


@router.post("/read")
def mark_read(body: ReadBody, info: Dict[str, Any] = Depends(require_user_info)) -> Dict[str, Any]:
    return {"ok": True, "added": _inbox.mark_read(body.ids, active_ids=lambda: set(_readable_ids(info)))}


@router.post("/read-all")
def mark_all_read(info: Dict[str, Any] = Depends(require_user_info)) -> Dict[str, Any]:
    ids = _readable_ids(info, require_complete=True)
    return {"ok": True, "added": _inbox.mark_read(ids, active_ids=lambda: set(ids))}
