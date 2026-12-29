"""统一登录账号的只读看板。明确列举入口，不转发管理、采购追踪和调整操作。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date as calendar_date, datetime
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.core.security import require_module, require_personal_workspace
from app.routers import cockpit
from app.services import ads_board_service, inventory_supply, lingxing_data, lingxing_service
from app.services import promotions_service, store_accounts, store_insights_service
from app.services.auto_reports import EngineError
from app.services.bi import connection

router = APIRouter(prefix="/store", dependencies=[Depends(require_personal_workspace), Depends(require_module("store"))])


@contextmanager
def _read(sids: str):
    try:
        with connection.checked_stores(store_accounts.parse_sids(sids)) as stores:
            yield stores
    except (lingxing_service.LingXingError, ValueError, httpx.HTTPError, EngineError, TimeoutError):
        raise HTTPException(400, "无法核实所选店铺与报表，请检查个人连接并重新核验目录") from None


@router.get("/inventory")
async def inventory(sids: str = "", target_days: int = 60, warn_days: int = 21, force: bool = False):
    with _read(sids) as stores:
        return await store_insights_service.inventory(
            list(stores), target_days=target_days, warn_days=warn_days, force=force)


@router.get("/inventory/supply")
async def supply(part: Literal["stock", "transfers", "demand"] = "stock", force: bool = False):
    with _read("") as stores:
        return await inventory_supply.snapshot(part, force=force, allowed_sids=set(stores))


@router.get("/profit")
async def profit(sids: str = "", days: int = 7, force: bool = False):
    with _read(sids) as stores:
        return await store_insights_service.profit(list(stores), days=days, force=force)


@router.get("/promotions")
async def promotions(sids: str = "", horizon_days: int = 30, include_ended: bool = False, force: bool = False):
    with _read(sids) as stores:
        return await promotions_service.board(list(stores), horizon_days=horizon_days,
                                              include_ended=include_ended, force=force)


@router.get("/ads")
async def ads(response: Response, sids: str = "", days: int = 7, top: int = Query(25, ge=1, le=10000),
              force: bool = False, currency: Literal["USD", "CNY"] = ads_board_service.DEFAULT_CURRENCY,
              ad_type: Literal["all", "sp", "sb", "sd"] = ads_board_service.DEFAULT_AD_TYPE,
              sliced: bool = False, preview: bool = False, since: datetime | None = None):
    with _read(sids) as stores:
        try:
            return await cockpit.ads(response, sids=",".join(map(str, stores)), days=days, top=top,
                                     force=force, currency=currency, ad_type=ad_type, sliced=sliced,
                                     preview=preview, since=since)
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
            raise HTTPException(400, "无法核对个人广告报表，请检查范围并重新刷新") from None


@router.get("/ads/hourly")
async def hourly(sid: int, campaign_ids: str, date: str = "", force: bool = False):
    with _read(str(sid)) as stores:
        ids = [c.strip() for c in campaign_ids.replace("，", ",").split(",")]
        if (not stores[sid]["has_ads"] or not all(ids) or len(ids) != len(set(ids))
                or len(ids) > ads_board_service.MAX_HOURLY_CAMPAIGNS):
            raise HTTPException(400, "请核对店铺与活动范围")
        if date and calendar_date.fromisoformat(date).isoformat() != date:
            raise HTTPException(400, "请核对日期")
        # 小时报表的上游参数只有活动 ID 和日期，不能仅凭浏览器提交的 sid 判断归属。
        known = await lingxing_data.ad_config(stores[sid], "sp_campaigns", "ads_board", force=force)
        if not set(ids).issubset(known):
            raise HTTPException(400, "活动不在所选店铺的 SP 活动目录中")
        return await ads_board_service.hourly(sid, ids, date=date or None, force=force)
