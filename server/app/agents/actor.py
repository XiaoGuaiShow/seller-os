"""主机智能体的二次授权。

整个 HTTP 路由组先校验唯一主机绑定。异步依赖再把本次请求的主机身份传给
文件和项目等敏感操作，默认拒绝没有绑定身份的调用。
"""
from __future__ import annotations

from contextvars import ContextVar

from app.core.errors import ServiceError

_actor_is_admin: ContextVar[bool] = ContextVar("agents_actor_is_admin", default=False)


def set_actor(is_admin: bool) -> None:
    """把调用者是否管理员绑进当前上下文（路由层的 bind_actor 依赖调用）。"""
    _actor_is_admin.set(bool(is_admin))


def actor_is_admin() -> bool:
    return _actor_is_admin.get()


def require_admin_actor(action: str) -> None:
    """整机范围的动作只留给管理员。"""
    if not _actor_is_admin.get():
        raise ServiceError(403, f"只有管理员可以{action}")
