"""BI 数据源：领星「产品表现」。一次调用 = 一个店铺的一天。

契约（apidoc.lingxing.com《查询产品表现》，2026-11-29 逐字段核对）：

* 路由 ``POST /bd/productPerformance/openApi/asinList``
* 单店查询时 ``sid`` 传**字符串**；``start_date`` = ``end_date`` = 当天，双闭区间
* ``summary_field=asin`` → 每行唯一键 asin+sid；``length`` 上限 10000
* ``currency_code`` 只支持 CNY / USD，不传 = 原币
* 数值字段**有的是字符串**（``"amount": "0.00"``、``"cvr": "0.0000"``），有的是整数，
  ``buy_box_percentage`` 可能是 ``null`` —— 一律走 :func:`_num`。
* ASIN 在 ``asins[0].asin``、父 ASIN 在 ``parent_asins[0].parent_asin``（都是列表）。

将来接亚马逊官方 SP-API（``GET_SALES_AND_TRAFFIC_REPORT``）时，另写一个同样返回
:func:`normalize_row` 形状的函数即可，数据仓和查询层不用动。
"""
from __future__ import annotations

import asyncio
import math
import re
from typing import Any, Callable, Dict, List, Optional

from app.services import lingxing_service as _gw
from app.services.bi.warehouse import POINT_METRICS, SUM_METRICS

ROUTE = "/bd/productPerformance/openApi/asinList"
PAGE = 1000
MAX_PAGES = 20
CALL_GAP_S = 1.2


def _num(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool) or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def _first(items: Any, key: str) -> str:
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict) and it.get(key):
                return str(it[key])
    return ""


def normalize_row(r: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """领星一行 → 数据仓一行。没有 ASIN 的行（极少见的汇总行）丢掉。"""
    asin = _first(r.get("asins"), "asin") or str(r.get("asin") or "")
    if not asin:
        return None
    out: Dict[str, Any] = {
        "asin": asin.upper(),
        "parent_asin": (_first(r.get("parent_asins"), "parent_asin") or "").upper(),
        "item_name": str(r.get("item_name") or "")[:300],
        "image": str(r.get("small_image_url") or ""),
    }
    for m in SUM_METRICS:
        out[m] = _num(r.get(m))
        if out[m] is None:
            raise ValueError(f"缺失或无效的必需指标 {m}")
    for m in POINT_METRICS:
        out[m] = _num(r.get(m))
    # Buybox：文档只写了「Buybox」没说是百分数还是小数。入库统一成 0~1 的小数：
    # 大于 1 的一定是百分数（98.5 → 0.985）。
    bb = out.get("buy_box_percentage")
    if bb is not None and bb > 1:
        out["buy_box_percentage"] = bb / 100
    # 大类排名在接口里是一个数，0 表示没有排名
    if not out.get("cate_rank"):
        out["cate_rank"] = None
    return out


def _page(payload: Any, offset: int) -> tuple:
    if not isinstance(payload, dict) or payload.get("code", 0) not in (0, "0") or payload.get("_account_errors"):
        raise ValueError("产品表现返回异常")
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        raise ValueError("产品表现缺少 data.list")
    counts = [obj[key] for obj in (data, payload) for key in ("total", "total_count") if key in obj]
    if not counts or any(not re.fullmatch(r"[0-9]+", str(n)) for n in counts) or len(set(map(int, counts))) != 1:
        raise ValueError("无法确认产品表现总行数")
    total = int(counts[0])
    if total > PAGE * MAX_PAGES or len(data["list"]) != min(PAGE, total - offset):
        raise ValueError("产品表现分页不完整或超过上限")
    if "offset" in data and str(data["offset"]) != str(offset):
        raise ValueError("产品表现分页偏移不符")
    return data["list"], total


def _checked_row(r: Any, sid: int, day: str, currency: str) -> Dict[str, Any]:
    if not isinstance(r, dict):
        raise ValueError("产品表现行格式错误")
    parts = [r]
    for field in ("asins", "parent_asins"):
        if field in r:
            if not isinstance(r[field], list) or any(not isinstance(i, dict) for i in r[field]):
                raise ValueError("商品标识结构异常")
            parts.extend(r[field])
    ids = {str(i["sid"]) for i in parts if "sid" in i}
    if ids != {str(sid)} or r.get("currency_code") != currency:
        raise ValueError("产品表现店铺或折算币种不符")
    if any(r[k] != day for k in ("day", "date", "start_date", "end_date") if k in r):
        raise ValueError("产品表现日期不符")
    asins = {str(i["asin"]).upper() for i in parts if i.get("asin")}
    if len(asins) != 1 or not re.fullmatch(r"[A-Z0-9]{10}", next(iter(asins))):
        raise ValueError("ASIN 缺失或冲突")
    n = normalize_row(r)
    if n is None:
        raise ValueError("缺少 ASIN")
    return n


async def fetch_store_day(sid: int, day: str, currency: str, *,
                          check: Optional[Callable[[], None]] = None) -> List[Dict[str, Any]]:
    """校验全部页后才交给日事务。总数是原始行数，完全相同的重复行只入库一次。"""
    merged: Dict[str, Dict[str, Any]] = {}
    originals = {}
    expected = None
    for page in range(MAX_PAGES):
        if page:
            await asyncio.sleep(CALL_GAP_S)
        if check:
            check()
        params = {
            "offset": page * PAGE, "length": PAGE,
            "sort_field": "volume", "sort_type": "desc",
            "sid": str(sid),                       # 单店必须是字符串（文档原话）
            "start_date": day, "end_date": day,
            "summary_field": "asin",
            "is_recently_enum": False,             # 全部商品：下架了但当天有退款的也要算进去
            "purchase_status": 0,                  # 退款按发生时间统计，和日报口径一致
        }
        if currency in ("CNY", "USD"):
            params["currency_code"] = currency
        payload = await _gw.call_openapi_read(ROUTE, params, method="POST", caller="bi")
        rows, total = _page(payload, page * PAGE)
        for body in (payload, payload["data"]):
            if (str(body.get("sid", sid)) != str(sid) or body.get("currency_code", currency) != currency
                    or any(body[k] != day for k in ("day", "date", "start_date", "end_date") if k in body)):
                raise ValueError("产品表现返回范围不符")
        if expected is not None and total != expected:
            raise ValueError("产品表现分页总数变化")
        expected = total
        before = len(merged)
        for row in rows:
            item = _checked_row(row, sid, day, currency)
            if originals.setdefault(item["asin"], row) != row:
                raise ValueError(f"重复 ASIN 内容冲突 {item['asin']}")
            merged[item["asin"]] = item
        if page and len(merged) == before:
            raise ValueError("产品表现疑似重复分页")
        if page * PAGE + len(rows) == total:
            return list(merged.values())
    raise ValueError("产品表现超过分页上限")
