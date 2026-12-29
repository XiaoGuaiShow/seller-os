"""Personal module grants. None of these grants can authorize a host operation."""
from __future__ import annotations

MODULES = {
    "chat": "任务台对话",
    "schedules": "个人自动化",
    "bi": "经营分析",
    "store": "店铺看板",
    "analysis": "分析工具",
    "listing": "Listing",
    "image-translate": "图片翻译",
    "brain": "知识库",
    "mail": "来信",
}

# Pre-existing SSO links used [] for the standard personal workspace. Keep it
# distinct from an explicit decision to grant no modules, without a migration.
NONE = "no-personal-modules"


def effective(user: dict) -> list[str]:
    grants = user.get("permissions")
    if grants == []:
        return list(MODULES)
    if not isinstance(grants, list) or NONE in grants:
        return []
    return [key for key in MODULES if key in grants]


def validate(grants: list[str]) -> list[str]:
    if len(set(grants)) != len(grants) or not all(key in MODULES for key in grants):
        raise ValueError("包含未知或重复的业务权限")
    if "store" in grants and "bi" not in grants:
        raise ValueError("店铺看板需要经营分析中的个人店铺连接")
    return [key for key in MODULES if key in grants] or [NONE]
