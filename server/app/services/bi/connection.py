"""统一账号自助管理本人经营分析只读连接。平台设置和写操作不经此接口。"""
from __future__ import annotations

from contextlib import contextmanager

import httpx

from app.core.security import workspace_id

from app.core import hub_settings as settings
from app.services import lingxing_data, lingxing_openapi, lingxing_service, store_accounts
from app.services.bi import scope, warehouse


def personal_stores(sids: list[int] | None = None) -> dict[int, dict]:
    if workspace_id() is None:
        raise ValueError("需要统一登录账号")
    available = scope.catalog()["stores"]
    selected = list(available) if sids is None else sids
    if not selected or len(set(selected)) != len(selected) or any(
            type(s) is not int or s not in available for s in selected):
        raise ValueError("请选择当前账号已核验的店铺")
    return {s: available[s] for s in selected}


def store_identity(store: dict) -> tuple:
    return (store["sid"], store["seller_id"], store["marketplace_id"], store["group"])


@contextmanager
def checked_stores(sids: list[int] | None = None):
    """空筛选只展开本人的有效目录。首读后固定 AppID，避免同号店铺复用旧缓存。"""
    selected = personal_stores(sids)
    known = warehouse.stores()
    new = [store for sid, store in selected.items() if sid not in known]
    if new:
        warehouse.save_stores(new)
    expected = [store_identity(s) for s in selected.values()]
    yield selected
    latest = personal_stores(list(selected))
    if expected != [store_identity(s) for s in latest.values()]:
        raise ValueError("读取期间店铺已变化，请重新核验")


def summary() -> dict:
    account = store_accounts.primary()
    return {"appid": account.appid, "has_secret": bool(account.secret),
            "bound": bool(warehouse.stores())}


def set_currency(currency: str) -> dict:
    saved = settings.save({"bi_currency": currency})
    return {"currency": saved["bi_currency"]}


def save(body: dict) -> dict:
    """只收明确的业务字段。数据仓已有店铺后禁止换绑，以免同号店铺混入历史。"""
    if set(body) == {"enabled"} and body["enabled"] is False:
        settings.save({"lingxing_enabled": False})
        return {"enabled": False}
    if (set(body) != {"appid", "secret", "enabled"} or body["enabled"] is not True
            or not isinstance(body["appid"], str) or not isinstance(body["secret"], str)):
        raise ValueError("请核对领星连接参数")
    appid, secret = body["appid"].strip(), body["secret"].strip()
    current = store_accounts.primary()
    if not appid or len(appid) > 128 or len(secret) > 512:
        raise ValueError("请核对 AppID 和 AppSecret")
    if current.appid != appid and warehouse.stores():
        raise ValueError("此账号已有历史店铺，不能更换 AppID")
    if not secret and (not current.secret or appid != current.appid):
        raise ValueError("首次连接或更换 AppID 时必须填写 AppSecret")
    settings.save({
        "lingxing_openapi_appid": appid,
        "lingxing_openapi_secret": secret or current.secret,
        "lingxing_openapi_host": store_accounts.DEFAULT_HOST,
        "lingxing_enabled": True,
    })
    lingxing_openapi.reset_connection_state()
    return {"enabled": True}


async def verify_catalog() -> dict:
    if not lingxing_service.is_master_enabled() or not lingxing_openapi.is_configured():
        raise ValueError("请先保存并启用领星只读连接")
    try:
        await lingxing_data.fetch_dataset("sellers", {}, caller="bi", force=True)
    except (lingxing_service.LingXingError, httpx.HTTPError, ValueError, TimeoutError):
        raise ValueError("店铺目录核验失败，请检查领星凭据与店铺读取权限") from None
    verified = scope.catalog()["stores"]
    return {"verified": len(verified)}
