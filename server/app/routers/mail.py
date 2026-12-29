"""买家来信：/api/mail/*（整组要「买家来信」板块权限，管理员默认有）。

发信只有一个出口：POST /messages/{id}/send，由人在界面上点「发送」触发。
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core import security
from app.core.security import require_admin, require_user, require_user_info
from app.services import mail_providers
from app.services import mail_service as mail

router = APIRouter()


class PersonalConnection(BaseModel):
    model_config = {"extra": "forbid"}
    address: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=512, repr=False)


async def _mail_owner(user: dict = Depends(require_user_info)) -> dict:
    if security.current_user.get() == user and (
        user["role"] == "admin" or (security.workspace_id() is not None and user.get("personal_workspace"))
    ):
        return user
    raise HTTPException(403, "仅邮箱所有者可以操作")


def _personal(user: dict = Depends(_mail_owner)) -> None:
    if user["role"] == "admin":
        raise HTTPException(403, "请使用系统配置中的邮箱设置")


@router.get("/connection", dependencies=[Depends(_personal)])
def connection() -> dict:
    return mail.personal_connection()


@router.put("/connection", dependencies=[Depends(_personal)])
def save_connection(body: PersonalConnection) -> dict:
    try:
        return mail.save_personal_connection(body.address, body.password)
    except mail.MailError as exc:
        raise HTTPException(400, str(exc)) from exc


class DetectBody(BaseModel):
    address: str = Field("", max_length=320)


class PatchBody(BaseModel):
    draft: Optional[str] = Field(None, max_length=20000)
    status: Optional[str] = None


class SendBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=20000)


@router.post("/detect")
async def detect(body: DetectBody, _u: str = Depends(require_admin)) -> Dict[str, Any]:
    """按地址推收发服务器（查 MX 可能要几秒，放线程里）。"""
    return await asyncio.to_thread(mail_providers.detect, body.address)


@router.post("/sync")
async def sync_now(_u: dict = Depends(_mail_owner)) -> Dict[str, Any]:
    if not mail.is_configured():
        raise HTTPException(status_code=400, detail="还没配邮箱")
    try:
        res = await asyncio.to_thread(mail.manual_sync)
    except mail.MailError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    await mail.classify_pending()
    return res


@router.get("/stats")
def stats(days: int = 7, _u: str = Depends(require_user)) -> Dict[str, Any]:
    return {**mail.stats(days=max(1, min(days, 90))), "configured": mail.is_configured(),
            "last_error": mail.last_error()}


@router.get("/messages")
def list_messages(status: str = "", kind: str = "", limit: int = 100,
                  _u: str = Depends(require_user)) -> Dict[str, Any]:
    return {"items": mail.list_messages(status=status, kind=kind, limit=limit)}


@router.get("/messages/{mid}")
def get_message(mid: str, _u: str = Depends(require_user)) -> Dict[str, Any]:
    m = mail.get_message(mid)
    if not m:
        raise HTTPException(status_code=404, detail="没有这封邮件")
    return m


@router.patch("/messages/{mid}")
def patch_message(mid: str, body: PatchBody, _u: str = Depends(require_user)) -> Dict[str, Any]:
    if not mail.get_message(mid):
        raise HTTPException(status_code=404, detail="没有这封邮件")
    try:
        return mail.update_message(mid, **body.model_dump(exclude_none=True)) or {}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/messages/{mid}/draft")
async def draft(mid: str, _u: str = Depends(require_user)) -> Dict[str, Any]:
    try:
        return await mail.draft_reply(mid)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="没有这封邮件") from exc
    except mail.MailError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 —— 模型全挂了也要给人话
        raise HTTPException(status_code=502, detail=f"起草失败：{exc}") from exc


@router.post("/messages/{mid}/send")
async def send(mid: str, body: SendBody, user: str = Depends(require_user)) -> Dict[str, Any]:
    try:
        return await asyncio.to_thread(mail.send_reply, mid, body.text, user)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="没有这封邮件") from exc
    except mail.MailError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"发送失败：{type(exc).__name__}: {exc}") from exc
