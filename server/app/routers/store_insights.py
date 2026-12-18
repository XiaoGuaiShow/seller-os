"""我的店铺 · 利润 / 库存。和 /api/cockpit 一样挂 require_admin：都是自家店铺经营数据。"""
from __future__ import annotations

import logging
from typing import Any, Dict, Literal

from fastapi import APIRouter, Depends, HTTPException, Response

from app.core.security import require_admin
from app.services import lingxing_service as _gw
from app.services import store_insights_service as _svc
from app.services import procurement_trace
from app.services.store_accounts import parse_sids

logger = logging.getLogger("seller_os.routers.store_insights")
router = APIRouter(dependencies=[Depends(require_admin)])


@router.get("/inventory")
async def inventory(sids: str = "", target_days: int = 60, warn_days: int = 21,
                    force: bool = False) -> Dict[str, Any]:
    """FBA 库存 + 断货预警 + 补货建议（估算）。"""
    try:
        return await _svc.inventory(parse_sids(sids), target_days=target_days,
                                    warn_days=warn_days, force=force)
    except (_gw.LingXingError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/inventory/supply")
async def supply(part: Literal["stock", "transfers", "demand"] = "stock", force: bool = False) -> Dict[str, Any]:
    """库存页专用的只读分仓、采购与补货依据。与 FBA 读取互不阻塞。"""
    from app.services import inventory_supply
    from app.services.auto_reports import EngineError

    try:
        result = await inventory_supply.snapshot(part, force=force)
        if part == "stock" and procurement_trace.configured():
            result["procurement_trace_enabled"] = True
        return result
    except (_gw.LingXingError, EngineError, ValueError) as exc:
        raise HTTPException(400, "无法核对领星主连接及授权店铺，分仓和采购待核") from exc


@router.post("/inventory/procurement-trace")
async def trace_purchase(body: procurement_trace.TraceRequest, response: Response) -> Dict[str, Any]:
    """查询单张采购单关联的发货与物流，仅返回当前授权店铺的保存记录。"""
    response.headers["Cache-Control"] = "no-store"
    try:
        return await procurement_trace.lookup(body)
    except procurement_trace.StoreChanged:
        raise HTTPException(409, "店铺目录已过期、连接有变化或身份不完整，请刷新库存页核对") from None
    except procurement_trace.TraceUnavailable as exc:
        raise HTTPException(503, str(exc)) from None


@router.get("/profit")
async def profit(sids: str = "", days: int = 7, force: bool = False) -> Dict[str, Any]:
    """按 ASIN 的毛利（领星利润报表口径），近 1~7 天。"""
    try:
        return await _svc.profit(parse_sids(sids), days=days, force=force)
    except (_gw.LingXingError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
