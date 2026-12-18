"""自动化报告引擎：环节 → 取数、计算、（必要时）判断 → 统一结构的结论。见 model.py。"""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Dict, Optional

from app.services import company_evidence
from app.services.auto_reports import market, model, stores
from app.services.auto_reports.model import EngineError

__all__ = ["ENGINES", "LIVE", "PARAMS", "Ctx", "EngineError", "run"]

Engine = Callable[["Ctx"], Awaitable[Dict[str, Any]]]


class Ctx:
    """一次运行的上下文：上次结论、可调参数、进度。"""

    def __init__(self, prev: Optional[Dict[str, Any]] = None, params: Optional[Dict[str, Any]] = None,
                 progress: Optional[Callable[[str], None]] = None):
        self.prev, self.params = prev, params or {}
        self._progress = progress

    def progress(self, text: str) -> None:
        if self._progress:
            self._progress(text)


ENGINES: Dict[str, Engine] = {
    "category_scan": market.category_scan, "category_weekly": market.category_weekly, "listing_watch": market.listing_watch,
    "ad_patrol": stores.ad_patrol, "stock_alert": stores.stock_alert, "restock": stores.restock,
}
#: 不定时跑、打开就现读的
LIVE: Dict[str, Engine] = {"asin_alert": market.asin_alert}

#: 可调参数：键 → (名称, 默认, 最小, 最大, 单位)
PARAMS: Dict[str, Dict[str, tuple]] = {
    "ad_patrol": {"days": ("看最近", 7, 1, 30, "天")},
    "stock_alert": {"warn_days": ("可撑不足", 21, 3, 120, "天就预警")},
}


_REVIEW = {
    "ad_patrol": ((("广告指标", "归因窗口"), ("搜索词", "广告组")), "调整前请分广告组核对搜索词和归因窗口。"),
    "stock_alert": ((("跨仓去重", "可售量"), ("库龄", "周转")), "请核对跨仓重复和库龄。60 天缺口仅为本报告的估算。"),
    "restock": ((("需求窗口", "交期"), ("补货测算", "采购交接")), "请核对需求窗口和交期。领星建议量仍需采购确认。"),
}


async def run(step_id: str, ctx: Ctx, muted: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """跑一个环节。EngineError 变成 error 结论；别的异常照抛（调用方记失败）。"""
    fn = ENGINES.get(step_id) or LIVE.get(step_id)
    if fn is None:
        raise KeyError(step_id)
    try:
        rep = await fn(ctx)
    except EngineError as exc:
        rep = model.report("error", str(exc), fix=exc.fix, fix_link=exc.link)
    result = model.finish(rep, ctx.prev, muted or {})
    if step_id in _REVIEW and result["verdict"] in {"ok", "act"}:
        topics, hint = _REVIEW[step_id]
        refs = await asyncio.to_thread(company_evidence.report_references, topics)
        if refs:
            result["notes"].append(hint + " 企业知识参考 " + "、".join(refs))
    return result
