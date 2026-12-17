"""卖家精灵 MCP V2。保留看板对外字段，缺失的指标不推算。"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Awaitable, Callable

from app.services import custom_source_mcp as mcp

_BASE = "https://mcp.sellersprite.com/v2/mcp"
# 与 tools/list 中的 name 完全一致。不要把接口文档的点号标识传给 tools/call。
REQUIRED_TOOLS = frozenset({
    "asin_detail", "asin_list", "asin_sales_trend", "keyword_asin_list",
    "keyword_trend", "keyword_aba_trend", "keyword_batch_info", "keyword_related_list",
    "category_search", "category_top_list", "category_report_detail",
})
_PRODUCT_FIELDS = ["asin", "title", "brand", "price", "bsr", "rating", "reviewCount",
                   "monthlySales", "monthlySalesScope", "variations", "coupon"]


ProgressFn = Callable[[str, int, int], Awaitable[None]]


def _key() -> str:
    from app.core import hub_settings
    return str(hub_settings.get("sellersprite_key") or "").strip()


def config(key: str) -> dict:
    if not key:
        raise ValueError("未配置卖家精灵 Key")
    return {"url": _BASE, "auth": {"mode": "header", "name": "secret-key", "value": key},
            "handshake": True, "timeout": 90}


def site(marketplace: str) -> str:
    name = marketplace.upper().strip()
    return "UK" if name == "GB" else name


async def _call_tool(client, name: str, args: dict) -> dict:
    payload = await mcp.call_tool(client, name, {**args, "marketplace": site(args["marketplace"])})
    if not isinstance(payload, dict) or payload.get("error") or "_text" in payload:
        raise ValueError(f"卖家精灵 {name} 返回错误或格式异常")
    data = payload.get("data", payload)
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError(f"卖家精灵 {name} 无可用数据")
    return data


async def _query(tool, marketplace, **kwargs):
    async with mcp.session(config(_key())) as client:
        return await _call_tool(client, tool, dict(marketplace=marketplace, **kwargs))


async def _run_steps(steps: list[tuple[str, str, dict]], progress: ProgressFn) -> tuple[dict, list[str]]:
    data: dict[str, Any] = {}
    errors: list[str] = []
    total = len(steps)
    async with mcp.session(config(_key())) as client:
        for i, (label, name, args) in enumerate(steps):
            await progress(label, i, total)
            try:
                data[label] = await _call_tool(client, name, args)
            except Exception as exc:  # noqa: BLE001 — collect, don't abort the whole run
                errors.append(f"{label}: {exc}")
    await progress("完成", total, total)
    return data, errors


async def keyword_pipeline(query: str, marketplace: str, progress: ProgressFn) -> tuple[dict, list[str]]:
    args = {"marketplace": marketplace, "keyword": query, "granularity": "MONTH"}
    return await _run_steps([
        ("关键词搜索/购买趋势", "keyword_trend",
         {**args, "metrics": ["searchVolume", "purchaseVolume", "purchaseRate"]}),
        ("ABA 排名趋势", "keyword_aba_trend", {**args, "metrics": ["abaRank"]}),
    ], progress)


async def asin_pipeline(asin: str, marketplace: str, progress: ProgressFn) -> tuple[dict, list[str]]:
    args = {"marketplace": marketplace, "asins": [asin]}
    return await _run_steps([
        ("商品详情", "asin_detail", args),
        ("销量趋势", "asin_sales_trend", {"marketplace": marketplace, "asin": asin,
                                      "metrics": ["parentSales", "childSales", "price"]}),
        ("流量关键词概览", "keyword_asin_list", args),
    ], progress)


_ASIN_RE = re.compile(r"^[A-Z0-9]{10}$")


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        cleaned = str(value).replace(",", "").replace("$", "").replace("%", "").strip()
        return float(cleaned) if cleaned else None
    except (TypeError, ValueError):
        return None


def _items(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        for key in ("items", "list", "results", "data", "rows"):
            found = value.get(key)
            if isinstance(found, list):
                return [item for item in found if isinstance(item, dict)]
    return []


def _keyword_exact(payload: Any, keyword: str) -> dict[str, Any]:
    rows = _items(payload)
    target = keyword.strip().lower()
    return next(
        (row for row in rows if _available(row) and str(row.get("keywords") or row.get("keyword") or "").strip().lower() == target),
        {},
    )


def _available(row: dict) -> bool:
    return str(row.get("resultStatus", "success")).lower() in {"success", "partial"}


def _product(payload, asin):
    return next((r for r in _items(payload) if _available(r)
                 and str(r.get("asin", "")).upper() == asin.upper()), {})


def _competition_index(row: dict[str, Any]) -> float | None:
    """Provider-neutral 0–100 pressure index derived from supply vs demand.

    SellerSprite exposes product count and monthly searches rather than a
    proprietary 0–100 competition score.  The bounded product share keeps the
    dashboard's opportunity matrix meaningful without pretending it is a raw
    SellerSprite field.
    """
    products = _num(row.get("products"))
    searches = _num(row.get("searchVolume", row.get("searches")))
    if products is None or searches is None:
        return None
    return round(max(0.0, min(100.0, 100.0 * products / max(products + searches, 1.0))), 2)


def _normalize_keyword_detail(row: dict[str, Any]) -> dict[str, Any] | None:
    if not row:
        return None
    searches = _num(row.get("searchVolume", row.get("searches")))
    bid = _num(row.get("bid"))
    purchase_rate = _num(row.get("purchaseRate"))
    return {
        **row,
        "月搜索量": searches,
        "推荐cpc竞价": bid,
        "searchVolume": searches,
        "averageCpc": bid,
        "purchaseRate": purchase_rate,
        "competitionIndex": _competition_index(row),
        "competitionMethod": "products_share_of_products_plus_searches",
        "provider": "sellersprite",
    }


def _normalize_keyword_trend(payload: Any) -> dict[str, Any]:
    rows = _items((payload.get("series") or {}).get("searchVolume", payload) if isinstance(payload, dict) else payload)
    normalized = []
    for row in rows:
        searches = _num(row.get("value", row.get("searchVolume", row.get("search", row.get("searches")))))
        if searches is None:
            continue
        normalized.append({**row, "time": row.get("date", row.get("time")), "searchVolume": searches, "value": searches})
    return {"data": normalized, "provider": "sellersprite"}


def _price_bands(products: list[dict[str, Any]], buckets: int = 5) -> list[dict[str, Any]]:
    def sales_total(rows):
        values = [p["est_sales"] for p in rows if p.get("est_sales") is not None]
        return sum(values) if values else None

    priced = [p for p in products if isinstance(p.get("price"), (int, float))]
    if not priced:
        return []
    prices = [p["price"] for p in priced]
    low, high = min(prices), max(prices)
    if high <= low:
        return [{"label": f"${low:.0f}", "min": low, "max": high,
                 "count": len(prices), "sales": sales_total(priced)}]
    width = (high - low) / buckets
    out: list[dict[str, Any]] = []
    for index in range(buckets):
        start = low + index * width
        end = low + (index + 1) * width if index < buckets - 1 else high
        # 区间左闭右开，仅最后一档包含最高价。
        members = [p for p in priced if start <= p["price"] and (p["price"] < end or index == buckets - 1)]
        sales = sales_total(members)
        out.append({
            "label": f"${start:.0f}–${end:.0f}",
            "min": round(start, 2),
            "max": round(end, 2),
            "count": len(members),
            "sales": round(sales, 1) if isinstance(sales, (int, float)) else None,
        })
    return out


# monthlySalesScope 是每个商品各自的标识。不能从 ASIN、变体数或旧版的固定文案推断。
# parentSales 只用于从 asin_sales_trend 明确读取该指标的历史点。
_SALES_LABELS = {"representative_variant": "代表变体", "parentSales": "父体"}


def sales_fields(scope: Any) -> dict[str, str | None]:
    raw = scope.strip() if isinstance(scope, str) else ""
    return {"sales_scope": raw or None, "sales_basis": _SALES_LABELS.get(raw, "口径未确认")}


def _normalize_market_product(row: dict[str, Any], rank: int) -> dict[str, Any]:
    return {
        "rank": rank,
        "asin": str(row.get("asin") or row.get("ASIN") or ""),
        "title": row.get("title") or row.get("productName"),
        "brand": row.get("brand"),
        "image": row.get("imageUrl") or row.get("image"),
        "price": _num(row.get("price", row.get("avgPrice"))),
        "bsr": _num(row.get("bsr")),
        "est_sales": _num(row.get("monthlySales", row.get("sales"))),
        **sales_fields(row.get("monthlySalesScope")),
        "rating": _num(row.get("rating")),
        "review_count": _num(row.get("reviewCount", row.get("reviews"))),
    }


def _empty_pulse(asin: str, marketplace: str, error: str | None) -> dict[str, Any]:
    fields = (
        "title", "brand", "image", "price", "bsr", "bsr_category", "sub_rank",
        "sub_category", "est_sales", "rating", "review_count", "variations",
        "coupon", "deal", "inventory",
    )
    return {
        "asin": asin,
        "marketplace": marketplace,
        "data_source": "sellersprite",
        "error": error,
        **dict.fromkeys(fields),
    }


async def home_asin_pulse(asin: str, marketplace: str) -> dict[str, Any]:
    try:
        payload = await _query("asin_list", marketplace, asins=[asin], includeFields=_PRODUCT_FIELDS)
    except Exception as exc:
        return _empty_pulse(asin, marketplace, str(exc))
    row = _product(payload, asin)
    if not row:
        return _empty_pulse(asin, marketplace, "卖家精灵未返回该 ASIN 的商品详情")
    return {**_empty_pulse(asin, marketplace, None),
            **{key: row.get(key) for key in ("title", "brand", "coupon")},
            **{key: _num(row.get(key)) for key in ("price", "bsr", "rating", "variations")},
            "review_count": _num(row.get("reviewCount")), "est_sales": _num(row.get("monthlySales")),
            **sales_fields(row.get("monthlySalesScope")), "raw_report": payload}


async def _keyword(keyword, marketplace):
    return _keyword_exact(await _query("keyword_batch_info", marketplace, keywords=[keyword]), keyword)


async def home_keyword_pulse(keyword: str, marketplace: str) -> dict[str, Any]:
    detail_result, trend_result = await asyncio.gather(
        _keyword(keyword, marketplace),
        _query("keyword_trend", marketplace, keyword=keyword, metrics=["searchVolume"]),
        return_exceptions=True,
    )
    detail_error = str(detail_result) if isinstance(detail_result, Exception) else None
    trend_error = str(trend_result) if isinstance(trend_result, Exception) else None
    detail = None if detail_error else _normalize_keyword_detail(detail_result)
    trend = None if trend_error else _normalize_keyword_trend(trend_result)
    if detail is None and detail_error is None:
        detail_error = "卖家精灵未返回该关键词数据"
    return {
        "keyword": keyword,
        "marketplace": marketplace,
        "data_source": "sellersprite",
        "detail": detail,
        "detail_error": detail_error,
        "trend": trend,
        "trend_error": trend_error,
    }


async def home_keyword_extends(keyword: str, marketplace: str) -> tuple[list[dict[str, Any]], str | None]:
    try:
        payload = await _query("keyword_related_list", marketplace, seedKeyword=keyword, page={"size": 50})
    except Exception as exc:
        return [], str(exc)
    out = [{"keyword": row["keyword"], "monthly_search": _num(row.get("searchVolume")),
            "cpc": _num(row.get("ppcBid")), "seasonality": None,
            "evidence_sales": _num(row.get("purchaseVolume"))}
           for row in _items(payload) if row.get("keyword") and _available(row)
           and row["keyword"].casefold() != keyword.casefold()]
    return out, None if out else "卖家精灵未返回拓展词"


async def home_keyword_purchase_evidence(keyword: str, marketplace: str) -> float | None:
    try:
        return _num((await _keyword(keyword, marketplace)).get("purchaseVolume"))
    except mcp.CustomSourceError:
        return None


async def _resolve_home_node(query, marketplace):
    if re.fullmatch(r"\d+(?::\d+)*", query):
        return query, None, "nodeId"
    if _ASIN_RE.fullmatch(query.upper()):
        row = _product(await _query("asin_detail", marketplace, asins=[query.upper()],
                                    includeFields=["asin", "categoryId", "categoryPath"]), query)
        if row.get("categoryId"):
            return str(row["categoryId"]), (row.get("categoryPath") or [None])[-1], "asin"
    else:
        rows = _items(await _query("category_search", marketplace, keyword=query))
        exact = [r for r in rows if str(r.get("name", "")).casefold() == query.casefold()]
        candidates = exact or rows
        if len(candidates) == 1 and candidates[0].get("categoryId"):
            row = candidates[0]
            return str(row["categoryId"]), row.get("name"), "name"
    raise ValueError("无法唯一确定类目，请输入完整的类目节点路径")


async def home_category(
    query: str, marketplace: str, mode: str = "category", top_n: int = 30,
) -> dict[str, Any]:
    query = query.strip()
    size = min(100, max(1, top_n))
    result = {"query": query, "marketplace": marketplace, "mode": mode, "source": mode, "error": None,
              "node_id": "", "category_name": None, "summary": None, "bands": [], "top": [], "data_source": "sellersprite"}
    try:
        if mode == "keyword":
            raw = await _query("asin_list", marketplace, keyword=query, page={"size": size},
                               includeFields=_PRODUCT_FIELDS)
            result.update(summary_kind="keyword_purchases", sample_basis="标题含关键词的商品")
            purchases = await home_keyword_purchase_evidence(query, marketplace)
        else:
            node, name, source = await _resolve_home_node(query, marketplace)
            result.update(node_id=node.split(":")[-1], node_id_path=node, category_name=name, source=source)
            raw = await _query("category_top_list", marketplace, categoryId=node, dimension="product", topN=size)
    except Exception as exc:
        return {**result, "error": str(exc)}
    products = [_normalize_market_product(row, row.get("ranking", i + 1))
                for i, row in enumerate(_items(raw)[:size]) if row.get("asin") and _available(row)]
    prices = [p["price"] for p in products if p["price"] is not None]
    sales = [p["est_sales"] for p in products if p["est_sales"] is not None]
    return {**result, "error": None if products else "无商品数据", "bands": _price_bands(products),
            "top": products, "data_month": raw.get("dataMonth"), "sales_basis": "预估月销",
            "summary": {"count": len(products),
                        "avg_price": round(sum(prices) / len(prices), 2) if prices else None,
                        "total_sales": purchases if mode == "keyword" else (sum(sales) if sales else None)}}


async def home_market_metrics(query: str, marketplace: str) -> dict[str, Any]:
    exact, market, errors = {}, {}, []
    node_path, category_name = "", None
    try:
        exact = await _keyword(query, marketplace)
    except Exception as exc:
        errors.append(str(exc))
    try:
        node_path, category_name, _ = await _resolve_home_node(query.strip(), marketplace)
        market = await _query("category_report_detail", marketplace, categoryId=node_path,
                              includeFields=["totalSales", "name", "avgPrice"])
        category_name = market.get("name") or category_name
    except Exception as exc:
        errors.append(str(exc))
    total_sales = _num(market.get("totalSales"))
    search_volume = _num(exact.get("searchVolume"))
    avg_price = _num(exact.get("avgPrice"))
    has_any = any(value is not None for value in (search_volume, total_sales, avg_price))
    return {
        "query": query,
        "marketplace": marketplace,
        "data_source": "sellersprite",
        "search_volume": search_volume,
        "total_sales": total_sales,
        "avg_price": avg_price,
        "node_id": node_path.split(":")[-1] if node_path else "",
        "node_id_path": node_path,
        "category_name": category_name, "warnings": errors,
        "period_start": market.get("periodStart"), "period_end": market.get("periodEnd"),
        "error": None if has_any else ("；".join(errors) or "卖家精灵无可用大盘数据"),
    }


def _trend_day(value: Any) -> str | None:
    match = re.search(r"(\d{4})[^\d]?(\d{1,2})", str(value or ""))
    return f"{int(match.group(1)):04d}-{int(match.group(2)):02d}-01" if match else None


async def _series(tool, marketplace, metric, **kwargs):
    try:
        payload = await _query(tool, marketplace, metrics=[metric], **kwargs)
        points = _items((payload.get("series") or {}).get(metric))
        out = [(day, value) for p in points if (day := _trend_day(p.get("date")))
               and (value := _num(p.get("value"))) is not None]
        return out, None if out else f"卖家精灵未返回 {metric} 趋势"
    except Exception as exc:
        return [], str(exc)


async def home_keyword_trend_series(keyword: str, marketplace: str):
    return await _series("keyword_trend", marketplace, "searchVolume", keyword=keyword)


async def home_product_trend_series(asin: str, marketplace: str):
    return await _series("asin_sales_trend", marketplace, "parentSales", asin=asin)
