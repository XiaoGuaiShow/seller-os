"""TradeOS session validation and separate host and personal request scopes."""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, Optional, Union

from fastapi import Cookie, Depends, HTTPException
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.core.config import settings
from app.core import account_access, host_access
from app.core.errors import ServiceError

_serializer = URLSafeTimedSerializer(settings.secret_key, salt="seller-os.session")

ADMIN_ID = "admin"

# Request-scoped current user: {"id", "role", "email"}. Unset (None) outside a
# request (e.g. background tasks) — callers treat that as admin context.
current_user: ContextVar[Optional[Dict[str, Any]]] = ContextVar("current_user", default=None)


_request_check: ContextVar[Optional[tuple]] = ContextVar("request_session_check", default=None)


@asynccontextmanager
async def request_identity(token: Optional[str], *, internal: dict | None = None):
    """Bind one outcome to this request, including failed checks. Never retry
    inside a sync dependency with a different async current_user context."""
    from starlette.concurrency import run_in_threadpool

    user_reset = current_user.set(None)
    check_reset = _request_check.set(None)
    try:
        if internal is not None:
            # Only supplied by our in-process ASGI transport, never an HTTP header.
            current_user.set(internal)
            _request_check.set((token or "", internal, None, None))
        elif token:
            try:
                principal = await run_in_threadpool(_read_principal, token)
            except HTTPException as exc:
                _request_check.set((token, None, exc.status_code, exc.detail))
            else:
                _request_check.set((token, principal, None, None))
                current_user.set(principal)
        yield
    finally:
        _request_check.reset(check_reset)
        current_user.reset(user_reset)


def _resolve_session_principal(session: str) -> Dict[str, Any]:
    cached = _request_check.get()
    if cached and session == cached[0]:
        if cached[2] is not None:
            raise HTTPException(cached[2], cached[3])
        return cached[1]
    return _read_principal(session)


def _read_principal(session: str) -> Dict[str, Any]:
    from app.core import tradeos, users

    data = _decode(session) if session else None
    if not data or type(data.get("id")) is not int or data["id"] <= 0 or data.get("r") != "user":
        raise HTTPException(401, "请使用 TradeOS 登录")
    identity = data.get("tradeos")
    if (not isinstance(identity, dict) or not settings.tradeos_enabled or not settings.tradeos_issuer
            or identity.get("iss") != settings.tradeos_issuer
            or not all(isinstance(identity.get(k), str) and tradeos.TOKEN.fullmatch(identity[k])
                       for k in ("sub", "sid"))):
        raise HTTPException(401, "统一登录凭据无效")
    uid = data["id"]
    try:
        tradeos.check_session(identity)
    except ServiceError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    user = users.session_user(uid, identity["iss"], identity["sub"])
    if not user:
        raise HTTPException(403, "账号已停用或关联不匹配")
    owner = users.identity_key(user)
    if settings.admin_user.strip().casefold() in (owner.casefold(), user["email"].casefold()):
        raise HTTPException(403, "账号关联异常")
    host = host_access.authorized(uid, identity["iss"], identity["sub"])
    return {
        "id": uid, "role": "user", "email": owner, "display_email": user["email"],
        "personal_workspace": True, "host_admin": host,
        "permissions": account_access.effective(user),
        "position": user.get("position", ""),
    }


def issue_session(user_id: int, role: str, *, tradeos: dict) -> str:
    if type(user_id) is not int or user_id <= 0 or role != "user":
        raise ValueError("仅能签发 TradeOS 工作区会话")
    return _serializer.dumps({
        "id": user_id, "r": role, "t": int(time.time()),
        "tradeos": {k: tradeos[k] for k in ("iss", "sub", "sid")},
    })


def _decode(token: str) -> Optional[Dict[str, Any]]:
    try:
        data = _serializer.loads(token, max_age=settings.session_max_age_seconds)
    except (SignatureExpired, BadSignature):
        return None
    return data if isinstance(data, dict) else None


def verify_session(token: str, *, module: Optional[str] = None) -> Optional[str]:
    """WebSockets use the same active-user and module checks as HTTP."""
    try:
        user = _resolve_session_principal(token)
    except (HTTPException, ValueError, TypeError):
        return None
    if module == "agents":
        return settings.admin_user if user.get("host_admin") else None
    if module and module not in user.get("permissions", []):
        return None
    return user["email"]


def is_admin() -> bool:
    cu = current_user.get()
    return bool(cu and cu.get("role") == "admin")


def user_data_dir():
    """Per-user data directory for isolating user-facing storage.

    - admin / no request context (background tasks) → the shared data_dir
      (admin keeps the existing global DBs unchanged).
    - registered user → data_dir/users/{id}/ (created on demand).
    """
    cu = current_user.get()
    if cu and cu.get("role") != "admin" and cu.get("id") not in (None, ADMIN_ID):
        d = settings.data_dir / "users" / str(cu["id"])
        if d.is_symlink() or d.parent.is_symlink():
            raise HTTPException(403, "账号目录无效")
        d.mkdir(parents=True, exist_ok=True)
        return d
    return settings.data_dir


def workspace_id() -> Optional[int]:
    """稳定业务身份由登录校验或任务所有者解析生成，不能取自请求参数。"""
    cu = current_user.get()
    if not cu or not str(cu.get("email", "")).startswith("tradeos:"):
        return None
    uid = cu.get("id")
    if (cu.get("role") != "user" or type(uid) is not int or uid <= 0
            or cu["email"] != f"tradeos:{uid}"):
        raise HTTPException(403, "账号归属异常")
    return uid


def business_data_dir():
    """保留本地部署原目录，统一账号只在已有的数字账号目录中存放业务资料。"""
    from app.core.config import settings as config

    if workspace_id() is None:
        return config.data_dir
    return user_data_dir()


def business_path(original: Path, *, directory: bool = False) -> Path:
    """只接受代码定义的一级文件名。旧安装保留原路径，统一账号使用自己的同名存储。"""
    path = original
    if workspace_id() is not None:
        path = business_data_dir() / original.name
        if not original.name or path.is_symlink():
            raise HTTPException(403, "业务文件路径无效")
    if directory:
        path.mkdir(parents=True, exist_ok=True)
    return path


BusinessJobKey = Union[str, tuple[int, str]]


def business_job_key(job_id: str) -> BusinessJobKey:
    """同一任务号在两个账号下可以同时出现。"""
    uid = workspace_id()
    return job_id if uid is None else (uid, job_id)


def _session_cookie(
    current: Optional[str] = Cookie(default=None, alias=settings.session_cookie_name),
) -> Optional[str]:
    return current


def require_user(
    session: Optional[str] = Depends(_session_cookie),
) -> str:
    """FastAPI dependency: validate session, set current_user contextvar, return
    the identity string (email/admin user). 401 if unauthenticated/invalid,
    403 if the registered user is no longer active."""
    cu = _resolve_session_principal(session or "")
    current_user.set(cu)
    return cu["email"]


def require_user_info(
    session: Optional[str] = Depends(_session_cookie),
) -> Dict[str, Any]:
    """Like require_user, but returns the normalized principal dict directly."""
    cu = _resolve_session_principal(session or "")
    current_user.set(cu)
    return cu


async def require_personal_workspace(user: dict = Depends(require_user_info)) -> None:
    """个人设置和资料入口须同时通过登录、目录所有者校验。"""
    if current_user.get() != user or not user.get("personal_workspace") or workspace_id() is None:
        raise HTTPException(403, "仅统一登录的个人工作区可用")


async def host_scope(session: Optional[str] = Depends(_session_cookie)):
    """Resolve host identity only for routers explicitly mounted as host operations."""
    cached = _request_check.get()
    if not session and not cached:
        # The following require_user dependency is still mandatory.
        yield
        return
    user = _resolve_session_principal(session or "")
    if user.get("role") == "admin":
        yield
        return
    if user.get("host_admin") is not True:
        raise HTTPException(403, "需要主机管理员权限")
    principal = {"role": "admin", "id": ADMIN_ID, "email": settings.admin_user,
                 "permissions": [], "host_actor": user["email"]}
    ctx = current_user.set(principal)
    check = _request_check.set((session or "", principal, None, None))
    try:
        yield
    finally:
        _request_check.reset(check)
        current_user.reset(ctx)


def require_admin(
    _scope: None = Depends(host_scope),
    _user: str = Depends(require_user),
    session: Optional[str] = Depends(_session_cookie),
) -> str:
    if not session and not _request_check.get():
        return _user
    cu = _resolve_session_principal(session or "")
    if cu.get("role") != "admin":
        raise HTTPException(403, "需要主机管理员权限")
    return cu["email"]


def require_module(module_key: str):
    """Only scoped host operations have the internal admin principal."""
    def _dep(
        _user: str = Depends(require_user),
        session: Optional[str] = Depends(_session_cookie),
    ) -> str:
        if not session and not _request_check.get():
            return _user
        cu = _resolve_session_principal(session or "")
        if cu.get("role") == "admin":
            return cu["email"]
        if module_key in cu.get("permissions", []) and current_user.get() == cu and workspace_id() is not None:
            return cu["email"]
        raise HTTPException(403, "无该板块访问权限")

    return _dep
