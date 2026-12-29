"""TradeOS is the only browser login. Grant business access independently of host access."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.core import account_access, audit, host_access, users
from app.core.brand import LEGACY_COOKIE
from app.core.config import settings
from app.core.security import require_user, require_user_info
from app.routers import tradeos

router = APIRouter()
router.include_router(tradeos.router)


@router.post("/logout")
def logout(response: Response) -> dict:
    tradeos.clear_flow(response)
    for name in (LEGACY_COOKIE, settings.session_cookie_name):
        response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")
    return {"ok": True}


@router.get("/me")
def me(cu: dict = Depends(require_user_info)) -> dict:
    return {
        "account_id": str(cu["id"]), "username": cu.get("display_email", cu["email"]),
        "personal_workspace": True, "host_admin": cu.get("host_admin") is True,
        "role": "user", "permissions": cu["permissions"], "position": cu.get("position", ""),
    }


@router.get("/verify", status_code=204)
def verify(_user: str = Depends(require_user)) -> None:
    return None


def _manager(cu: dict = Depends(require_user_info)) -> dict:
    if cu.get("host_admin") is not True:
        raise HTTPException(403, "只有已绑定的主机管理员可以分配业务权限")
    return cu


@router.get("/permissions")
def permissions(_actor: dict = Depends(_manager)) -> dict:
    accounts = []
    for row in users.linked_users():
        host = host_access.authorized(row["id"], settings.tradeos_issuer, row["subject"])
        accounts.append({
            "id": row["id"], "username": row["email"], "status": row["status"],
            "host_admin": host, "permissions": account_access.effective(row),
        })
    return {"modules": account_access.MODULES, "accounts": accounts}


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    previous: list[str] = Field(max_length=len(account_access.MODULES))
    permissions: list[str] = Field(max_length=len(account_access.MODULES))


@router.put("/permissions/{uid}")
def update(uid: int, body: Change, actor: dict = Depends(_manager)) -> dict:
    try:
        users.update_grants(uid, body.previous, body.permissions)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    audit.record("accounts", "permissions.update", actor_id=actor["email"], actor_name=actor["email"],
                 target=f"tradeos:{uid}",
                 detail={"before": body.previous, "after": body.permissions})
    return {"ok": True}
