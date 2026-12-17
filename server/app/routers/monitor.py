"""AI 用量、订阅额度与账号管理。沿用 /api/monitor 和 servmon 权限。"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.core import audit
from app.core.security import require_admin, require_user, require_user_info
from app.services import token_report
from app.services.cli_accounts import service as accounts
from app.services.quota import orca, service as quota

router = APIRouter()


@router.get("/token-usage")
def token_usage(_user: str = Depends(require_user)) -> dict:
    """Token usage stats from ALL sources on this server."""
    return token_report.summary()


class QuotaSettings(BaseModel):
    auto: Optional[bool] = None
    alert_pct: Optional[List[int]] = None


@router.get("/quota")
def quota_view(user: dict = Depends(require_user_info)) -> dict:
    """各家 AI 命令行的订阅额度（读缓存，不起进程）。"""
    view = quota.view()
    return orca.with_orca(view) if user["role"] == "admin" else view


@router.post("/quota/refresh")
async def quota_refresh(user: dict = Depends(require_user_info)) -> dict:
    """马上读一遍（10 秒冷却）。"""
    view = await quota.refresh(manual=True)
    return orca.with_orca(view) if user["role"] == "admin" else view


@router.post("/quota/settings")
def quota_settings(body: QuotaSettings, _admin: str = Depends(require_admin)) -> dict:
    return orca.with_orca(quota.save_settings(auto=body.auto, alert_pct=body.alert_pct))


class HostSelection(BaseModel):
    target: str


@router.post("/quota/host-switch")
def switch_host(body: HostSelection, _admin: str = Depends(require_admin)) -> dict:
    """只允许管理员手动选择本机后续启动的 Codex，不改服务端账号。"""
    target = ""
    try:
        target = orca.switch_host(body.target)
        from app.services.agent_backends import host_link
        host_link.refresh()
        return orca.with_orca(quota.view())
    finally:
        audit.record("servmon", "host_codex_switch", target=target, outcome="ok" if target else "unconfirmed")



# ── AI 命令行多账号（ADR-0073 / 撞上限接着做 ADR-0074）。登录文件在这台服务器上，所以全部只给管理员。──────────

class AccountSettings(BaseModel):
    auto: Optional[bool] = None
    at_left: Optional[int] = None
    #: 撞上限后自动接着做（ADR-0074）
    resume: Optional[bool] = None


class HookToggle(BaseModel):
    on: bool


class LoginStep(BaseModel):
    """不带 login_id = 开始登录（回授权链接和 login_id）；带上 login_id + code = 贴验证码完成登录；
    设备码式（Codex）只带 login_id = 问一下登录完成没（没完成回 pending）。"""
    login_id: str = ""
    code: str = ""
    name: str = ""


class AccountName(BaseModel):
    name: str = ""


@router.get("/accounts")
def accounts_view(_admin: str = Depends(require_admin)) -> dict:
    """各家命令行存了哪些账号、当前用的是哪个、各自的额度（读缓存，不起进程）。"""
    return accounts.view()


@router.post("/accounts/refresh")
async def accounts_refresh(_admin: str = Depends(require_admin)) -> dict:
    return await accounts.refresh()


@router.post("/accounts/settings")
def accounts_settings(body: AccountSettings, _admin: str = Depends(require_admin)) -> dict:
    return accounts.save_settings(auto=body.auto, at_left=body.at_left, resume=body.resume)


@router.delete("/accounts/login/{login_id}")
async def accounts_login_cancel(login_id: str, _admin: str = Depends(require_admin)) -> dict:
    return await accounts.login_cancel(login_id)


@router.post("/accounts/{provider}/login")
async def accounts_login(provider: str, body: Optional[LoginStep] = None, _admin: str = Depends(require_admin)) -> dict:
    step = body or LoginStep()
    if step.login_id.strip():
        return await accounts.login_finish(step.login_id, step.code, step.name, provider=provider)
    return await accounts.login_start(provider)


@router.post("/accounts/{provider}/terminal-hook")
def accounts_terminal_hook(provider: str, body: HookToggle, _admin: str = Depends(require_admin)) -> dict:
    """终端里开的会话撞上限也自动接着做：在那一家的用户设置里装 / 卸 ops 的钩子。"""
    return accounts.set_terminal_hook(provider, body.on)


@router.post("/accounts/{provider}/{account_id}/switch")
async def accounts_switch(provider: str, account_id: str, _admin: str = Depends(require_admin)) -> dict:
    return await accounts.switch(provider, account_id)


@router.post("/accounts/{provider}/{account_id}/name")
def accounts_rename(provider: str, account_id: str, body: AccountName, _admin: str = Depends(require_admin)) -> dict:
    return accounts.rename(provider, account_id, body.name)


@router.delete("/accounts/{provider}/{account_id}")
def accounts_remove(provider: str, account_id: str, _admin: str = Depends(require_admin)) -> dict:
    return accounts.remove(provider, account_id)
