"""Session token and authentication dependencies.

Multi-user scheme:
- Admin: a single special account (env / hub_settings password). role='admin'.
- Registered users: rows in core.users, role='user', must be status='active'.
- On login we issue a signed cookie carrying {id, role}. ``require_user``
  decodes it, re-validates registered users against the DB (so suspend takes
  effect immediately), stashes the resolved user in a contextvar, and returns
  the identity string (email) for backward compatibility with existing routers.
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, Optional, Union

import bcrypt
from fastapi import Cookie, Depends, HTTPException, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.core.config import settings
from app.core.brand import LEGACY_COOKIE
from app.core.errors import ServiceError

_serializer = URLSafeTimedSerializer(settings.secret_key, salt="seller-os.session")

ADMIN_ID = "admin"

# Request-scoped current user: {"id", "role", "email"}. Unset (None) outside a
# request (e.g. background tasks) — callers treat that as admin context.
current_user: ContextVar[Optional[Dict[str, Any]]] = ContextVar("current_user", default=None)


_request_check: ContextVar[Optional[tuple]] = ContextVar("request_session_check", default=None)


@asynccontextmanager
async def request_identity(token: Optional[str]):
    """Bind one outcome to this request, including failed checks. Never retry
    inside a sync dependency with a different async current_user context."""
    from starlette.concurrency import run_in_threadpool

    user_reset = current_user.set(None)
    check_reset = _request_check.set(None)
    try:
        if token:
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
    """Decode one session cookie into a normalized principal dict.

    Returns ``{"id", "role", "email"}`` or raises the same HTTP errors used by
    the public auth dependencies. This avoids relying on ContextVar propagation
    across FastAPI's sync dependency / endpoint thread hops.
    """
    if not session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="not authenticated")

    data = _decode(session)
    if not data or "id" not in data:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid session")

    uid = data["id"]
    token_role = str(data.get("r") or "").strip().lower()
    if uid == ADMIN_ID:
        return {"id": ADMIN_ID, "role": token_role or "admin", "email": settings.admin_user}

    from app.core import users as users_service

    u = users_service.get_by_id(int(uid)) if isinstance(uid, int) or str(uid).isdigit() else None
    if not u:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid session")
    identity = users_service.identity_key(u)
    if u.get("auth_source") == "tradeos" and identity.casefold() == settings.admin_user.strip().casefold():
        raise HTTPException(403, "账号关联异常，请联系管理员。")
    if "tradeos" in data:
        from app.core.tradeos import check_session

        if (u.get("auth_source") != "tradeos" or u["role"] != "user"
                or u["email"].casefold() == settings.admin_user.strip().casefold()):
            raise HTTPException(403, "账号关联异常，请联系管理员。")
        try:
            check_session(data["tradeos"])
        except ServiceError as exc:
            raise HTTPException(exc.status_code, exc.detail) from None
    if u.get("status") != "active":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="账号未激活或已停用")
    permissions = list(u.get("permissions") or [])
    if "tradeos" in data:
        # 仅授予已经按账号隔离的业务模块。主机、共享智能体和系统配置不随业务授权。
        permissions = ["bi", "listing", "image-translate", "brain", "mail"]
    return {
        "id": u["id"],
        "role": u.get("role", "user"),
        # Keep the legacy business owner key separate from the display address.
        "email": identity,
        "display_email": u["email"],
        "personal_workspace": "tradeos" in data,
        "permissions": permissions,
        "position": u.get("position", ""),
    }


def verify_password(plain: str, hashed: str) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        return False


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def issue_session(user_id: Any, role: str, *, tradeos: Optional[dict] = None) -> str:
    data = {"id": user_id, "r": role, "t": int(time.time())}
    if tradeos is not None:
        data["tradeos"] = {k: tradeos[k] for k in ("iss", "sub", "sid")}
    return _serializer.dumps(data)


def _decode(token: str) -> Optional[Dict[str, Any]]:
    try:
        try:
            data = _serializer.loads(token, max_age=settings.session_max_age_seconds)
        except SignatureExpired:
            return None
        except BadSignature:
            data = _serializer.loads(token, salt="ivyea-ops.session", max_age=settings.session_max_age_seconds)
    except (SignatureExpired, BadSignature):
        return None
    return data if isinstance(data, dict) else None


def verify_session(token: str, *, module: Optional[str] = None) -> Optional[str]:
    """WebSockets use the same active-user and module checks as HTTP."""
    try:
        user = _resolve_session_principal(token)
    except (HTTPException, ValueError, TypeError):
        return None
    if module and user["role"] != "admin" and module not in user.get("permissions", []):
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
    legacy: Optional[str] = Cookie(default=None, alias=LEGACY_COOKIE),
) -> Optional[str]:
    return current if current is not None else legacy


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


def require_admin(
    _user: str = Depends(require_user),
    session: Optional[str] = Depends(_session_cookie),
) -> str:
    """Dependency for admin-only routes/routers.

    In production we resolve the principal from the session directly so sync
    dependency/thread hops cannot drop the admin role. In tests, many fixtures
    override ``require_user`` without issuing a cookie; when no session cookie is
    present we trust that upstream override and keep the legacy behavior.
    """
    if not session:
        return _user

    cu = _resolve_session_principal(session)
    current_user.set(cu)
    if cu.get("role") != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="需要管理员权限")
    return cu["email"]


def require_module(module_key: str, *, personal_analysis: bool = False):
    """Dependency factory gating a router/route behind a grantable module.

    Admin passes unconditionally; a registered user passes only if the module
    key is in their granted permissions. Used at the router level in main.py so
    granted users reach the module's API while others get 403."""

    def _dep(
        _user: str = Depends(require_user),
        session: Optional[str] = Depends(_session_cookie),
    ) -> str:
        # No cookie → trust an upstream require_user override (test fixtures),
        # matching require_admin's behavior.
        #
        # 这里必须走 Depends(require_user) 而不是直接 `return require_user(session)`：
        # 直接调用是普通的 Python 函数调用，**绕过 FastAPI 的 dependency_overrides**，
        # 于是上面这句注释描述的行为从来没有真的发生过 —— 测试里 override 了
        # require_user 也没用，请求照样 401。app/tests 里 61 项常年红着就是这个原因
        # （而它们不在 CI 里，所以没人知道）。
        # 生产行为不变：没有 cookie 时 require_user 自己就会抛 401。
        if not session:
            return _user
        cu = _resolve_session_principal(session)
        if personal_analysis and module_key == "tools" and cu.get("personal_workspace"):
            if current_user.get() != cu or workspace_id() is None:
                raise HTTPException(403, "分析任务归属异常")
            return cu["email"]
        current_user.set(cu)
        if cu.get("role") == "admin":
            return cu["email"]
        if module_key in (cu.get("permissions") or []):
            return cu["email"]
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无该板块访问权限")

    return _dep
