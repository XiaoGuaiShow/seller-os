"""Manage only the authenticated user's text provider."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Response

from app.core.security import require_personal_workspace, require_user_info
from app.services import personal_text

_TEXT_GRANTS = {"chat", "brain", "schedules", "analysis", "listing", "mail"}


def _permission(response: Response, user: dict = Depends(require_user_info)) -> None:
    if not _TEXT_GRANTS.intersection(user["permissions"]):
        raise HTTPException(403, "当前账号没有使用文本模型的功能权限")
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(dependencies=[Depends(require_personal_workspace), Depends(_permission)])


@router.get("")
def get_connection() -> dict:
    return personal_text.status()


@router.put("")
def set_connection(body: Any = Body(...)) -> dict:
    # Do not echo a submitted key in FastAPI validation errors, even for invalid inputs.
    if (not isinstance(body, dict) or set(body) != {"provider", "model", "api_key"}
            or not all(isinstance(v, str) for v in body.values())):
        raise HTTPException(400, "请填写服务商、模型名称和 API 密钥")
    target = personal_text.Connection(body["provider"], body["model"].strip(), body["api_key"].strip())
    return personal_text.save(target)


@router.delete("")
def clear_connection() -> dict:
    return personal_text.save(None)
