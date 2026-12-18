"""我的店铺 · 利润与库存。

利润按店铺当地业务日分别读取店铺与 ASIN 报表，不从商品利润反推店铺原值。
商品明细完整时才允许单独标识商品汇总，来源毛利不再次扣减费用。

* ``fba_stock`` —— ``/erp/sc/routing/fba/fbaStock/fbaList``。字段从 2026-09 的真实
  缓存里逐个核对过（50+ 个），这里只用其中意义明确的那些。

两条必须守住的事
----------------
1. **不跨币种求和。** 一个账号下有 UK/JP/US 店，GBP 和 JPY 直接相加没有意义。
   汇总一律按店铺（= 币种）分组，界面上逐店显示。
2. **连不上领星时退回最近一次缓存，并且照实说。** 返回里的 ``stale`` 写明失败原因，
   ``synced_at`` 写明数据是哪天的 —— 旧数据不能冒充新数据。

FBA 覆盖缺口是**估算**：日均销量取同店同链接近 30 天销量 ÷ 30，历史供货天数仅保留原值，
从今天起的缺口 = 日均 × 覆盖天数 − 可售。补货报告独立读取领星建议。在途何时可售未知时只提示风险。
"""
from __future__ import annotations

import asyncio
import json as _json
import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core import marketplaces as _mkt
from app.services import inventory_data, lingxing_data as _data
from app.services.inventory_data import _f, _quantity
from app.services import lingxing_openapi as _openapi
from app.services import lingxing_service as _gw

logger = logging.getLogger("seller_os.services.store_insights")

#: 库存 / 利润都不是秒级变化的数据；30 分钟缓存足够，也护住领星的限流（~340ms/次）。
_TTL_S = 1800
#: 每页条数。fbaList 的真实调用一直用 50，没验证过更大的页，不冒这个险。
_INV_PAGE = 50
#: 每店最多翻这么多页（50 × 40 = 2000 个 SKU），防止一个异常的 total 把限流打满。
_INV_MAX_PAGES = 40
_PROFIT_PAGE = 200
_PROFIT_MAX_PAGES = 10


def _i(v: Any) -> int:
    x = _f(v)
    return int(x) if x is not None else 0


# ── 店铺 ─────────────────────────────────────────────────────────────────────

async def _stores(sids: Optional[List[int]], *, force: bool,
                  stale: List[str]) -> Dict[int, Dict[str, Any]]:
    """sid → 店铺元数据（名称、币种、站点）。连不上时退回缓存。"""
    try:
        res = await _data.fetch_dataset("sellers", {}, force=force, caller="store_insights")
        rows = res.get("rows") or []
    except (_gw.LingXingError, ValueError) as exc:
        hit = _data.latest_cached("sellers")
        if not hit:
            raise
        stale.append(str(exc))
        rows = hit["rows"] or []
    out: Dict[int, Dict[str, Any]] = {}
    for row in rows if isinstance(rows, list) else []:
        meta = _mkt.store_meta(row)
        sid = meta["sid"]
        if not isinstance(sid, int):
            continue
        if sids is not None and sid not in sids:
            continue
        if sids is not None and sid in out:
            raise _gw.LingXingError("当前目录中所选店铺编号重复")
        out[sid] = meta
    if sids is not None and (not sids or set(sids).difference(out)):
        raise _gw.LingXingError("所选店铺不在当前目录中")
    return out


async def _pages(dataset: str, base: Dict[str, Any], *, page: int, max_pages: int,
                 force: bool, match: Callable[[Dict[str, Any]], bool],
                 stale: List[str]) -> Tuple[List[Dict[str, Any]], str]:
    """翻页拉完一个店的数据。返回 (rows, 最早的 synced_at)。

    第一页就失败：退回这个店最近一次的缓存（只有第一页，所以只是部分数据 —— 由
    调用方在 stale 里说明）。中途某页失败：保留已经拿到的，记一笔，不整店作废。
    """
    out: List[Dict[str, Any]] = []
    synced = ""
    seen = set()
    # 刚确认过连不上（1 分钟内）就别再挨个店去撞令牌接口了：11 个店就是 11 次
    # 注定失败的调用，还会占掉领星的限流配额。直接走缓存。
    if not force and _recently_failed():
        hit = _data.latest_cached(dataset, match)
        if hit:
            stale.append(_openapi.connection_state().get("error") or "领星连接失败")
            rows = hit["rows"] if isinstance(hit["rows"], list) else []
            return [r for r in rows if isinstance(r, dict)], hit["synced_at"]
    for i in range(max_pages):
        params = {**base, "length": page, "offset": i * page}
        try:
            res = await _data.fetch_dataset(dataset, params, ttl=_TTL_S, force=force,
                                            caller="store_insights")
        except (_gw.LingXingError, ValueError) as exc:
            if i == 0:
                hit = _data.latest_cached(dataset, match)
                if not hit:
                    raise
                stale.append(str(exc))
                rows = hit["rows"] if isinstance(hit["rows"], list) else []
                return [r for r in rows if isinstance(r, dict)], hit["synced_at"]
            stale.append(f"第 {i + 1} 页起读取失败：{exc}")
            break
        rows = res.get("rows")
        if not isinstance(rows, list) or len(rows) > page or res.get("count", len(rows)) != len(rows):
            stale.append(f"第 {i + 1} 页库存明细不完整")
            break
        stamp = res.get("synced_at") or ""
        if not _fresh_stock(stamp):
            stale.append(f"第 {i + 1} 页库存时间待核")
        if stamp and (not synced or stamp < synced):
            synced = stamp
        for r in rows:
            if not isinstance(r, dict) or str(r.get("sid", base["sid"])) != base["sid"]:
                stale.append(f"第 {i + 1} 页库存行或店铺不符")
                return out, synced
            key = (r.get("msku") or r.get("sku"), r.get("asin"), r.get("fnsku"))
            if key in seen:
                stale.append(f"第 {i + 1} 页库存记录重复")
                return out, synced
            seen.add(key)
            out.append(r)
        if len(rows) < page:
            break
    else:
        stale.append("已达分页上限，无法确认库存完整")
    return out, synced


def _recently_failed(window_s: float = 60.0) -> bool:
    st = _openapi.connection_state()
    return st.get("ok") is False and (time.time() - float(st.get("checked_at") or 0)) < window_s


# ── 库存 ─────────────────────────────────────────────────────────────────────

def _fresh_stock(stamp: str) -> bool:
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(stamp)).total_seconds()
        return 0 <= age <= _TTL_S
    except (TypeError, ValueError):
        return False


def _inventory_row(r: Dict[str, Any], store: Dict[str, Any], *,
                   target_days: int, warn_days: int, complete: bool = True,
                   sales30: Optional[int] = None) -> Dict[str, Any]:
    fulfillable = _quantity(r.get("afn_fulfillable_quantity"))
    parts = [_quantity(r.get(f"afn_inbound_{stage}_quantity")) for stage in ("shipped", "receiving", "working")]
    inbound = None if None in parts else sum(parts)
    reserved = _quantity(r.get("afn_reserved_quantity"))
    unsellable = _quantity(r.get("afn_unsellable_quantity"))
    days_supply = _f(r.get("historical_days_of_supply"))
    # 历史供货天数采用历史平均库存，不能代入当前库存。预警和件数都按未舍入的销量计算。
    sold = _quantity(sales30) if complete else None
    velocity = Fraction(sold, 30) if sold is not None else None
    cover_days = fulfillable / velocity if fulfillable and velocity else None
    restock = None
    # 现有库存明细没有在途转为可售的日期。只在资料齐全且没有在途时估算。
    if fulfillable and velocity and inbound == 0 and reserved is not None and unsellable is not None:
        restock = max(0, math.ceil(velocity * target_days - fulfillable))
    excess = _f(r.get("estimated_excess_quantity")) or 0.0
    age_365 = _i(r.get("inv_age_365_plus_days"))
    age_181 = (_i(r.get("inv_age_181_to_270_days")) + _i(r.get("inv_age_271_to_365_days")))

    if fulfillable == 0:
        status = "out"
    elif fulfillable is None:
        status = "unknown"
    elif cover_days is not None and cover_days < warn_days:
        status = "low"          # 快断货
    elif excess > 0 or age_365 > 0:
        status = "excess"       # 冗余 / 长库龄
    elif restock is None:
        status = "unknown"
    else:
        status = "ok"

    return {
        "sid": store["sid"],
        "store": store["name"],
        "currency": store["currency"],
        "msku": str(r.get("msku") or r.get("sku") or ""),
        "asin": str(r.get("asin") or ""),
        "name": str(r.get("product_name") or r.get("name") or ""),
        "image": str(r.get("product_image") or ""),
        "fnsku": str(r.get("fnsku") or ""),
        "sku": str(r.get("sku") or ""),
        "channel": str(r.get("fulfillment_channel_name") or "").strip().upper(),
        "customer_orders": _quantity(r.get("reserved_customerorders")),
        "transferring": _quantity(r.get("reserved_fc_transfers")),
        "processing": _quantity(r.get("reserved_fc_processing")),
        "researching": _quantity(r.get("afn_researching_quantity")),
        "inbound_parts": dict(zip(("shipped", "receiving", "working"), parts)),
        "fulfillable": fulfillable,
        "inbound": inbound,
        "reserved": reserved,
        "unsellable": unsellable,
        "days_of_supply": days_supply,
        "daily_sales": float(round(velocity, 2)) if velocity is not None else None,
        "cover_days": float(cover_days) if cover_days is not None else None,
        "restock": restock,
        "excess": int(excess),
        "age_181_365": age_181,
        "age_365_plus": age_365,
        "storage_next_month": _f(r.get("estimated_storage_cost_next_month")),
        "health": str(r.get("fba_inventory_level_health_status") or ""),
        "recommended_action": str(r.get("recommended_action") or ""),
        "sell_through": _f(r.get("sell_through")),
        "status": status,
        # 有近期销量的缺货链接仍需提醒。库存全零不能据此推断已下架。
        "dormant": fulfillable == 0 and inbound == 0 and reserved == 0 and unsellable == 0 and not velocity,
    }


async def _stock_batches(stores, force):
    """各店按原有顺序分页，和 Listing 销量并行读取。"""
    batches = {}
    for sid in stores:
        gaps: List[str] = []

        def match(p: Dict[str, Any], _sid: int = sid) -> bool:
            return str(p.get("sid")) == str(_sid) and int(p.get("offset") or 0) == 0
        try:
            raw, synced = await _pages("fba_stock", {"sid": str(sid)}, page=_INV_PAGE,
                                       max_pages=_INV_MAX_PAGES, force=force,
                                       match=match, stale=gaps)
        except (_gw.LingXingError, ValueError) as exc:
            batches[sid] = ([], "", gaps, str(exc) or "读取 FBA 库存失败")
            continue
        batches[sid] = (raw, synced, gaps, "")
    return batches


def _listing_connection():
    try:
        return inventory_data.connection()
    except (ValueError, _gw.LingXingError):
        return None


async def _listing_sales(connection, stores, force):
    """复用库存页的分站销量，不能用整组销量、其他站点或旧记录补齐。"""
    if not connection or not stores or any(sid <= 0 for sid in stores) or _listing_connection() != connection:
        return {}
    catalog = {str(sid): f"{meta['name'] or '店铺'} #{sid}" for sid, meta in stores.items()}
    today = datetime.now(timezone(timedelta(hours=8))).date()
    source = await inventory_data.listing_source(connection, catalog, today, force=force)
    if source["stale"] or not _fresh_stock(source["synced_at"]):
        return {}
    sales = {}
    for item in source["rows"]:
        if item["channel"] != "FBA" or not all((item["asin"], item["msku"], item["fnsku"])):
            continue
        key = (item["sid"], item["msku"], item["asin"], item["fnsku"])
        sales[key] = item["sales30"] if key not in sales else None
    return sales


async def inventory(sids: Optional[List[int]] = None, *, target_days: int = 60,
                    warn_days: int = 21, force: bool = False) -> Dict[str, Any]:
    target_days = max(7, min(int(target_days or 60), 365))
    warn_days = max(1, min(int(warn_days or 21), 180))
    stale: List[str] = []
    connection = _listing_connection()
    stores = await _stores(sids, force=force, stale=stale)
    batches, sales = await asyncio.gather(
        _stock_batches(stores, force), _listing_sales(None if stale else connection, stores, force)
    )
    if sales and connection != _listing_connection():
        sales = {}
    rows: List[Dict[str, Any]] = []
    per_store: List[Dict[str, Any]] = []
    oldest = ""
    catalog_stale = bool(stale)
    for sid, meta in stores.items():
        raw, synced, gaps, error = batches[sid]
        if error:
            per_store.append({"sid": sid, "store": meta["name"], "error": error})
            continue
        if gaps:
            stale.append(f"{meta['name']}：{'、'.join(dict.fromkeys(gaps))}")
        store_rows = []
        for r in raw:
            channel = str(r.get("fulfillment_channel_name") or "").strip().upper()
            if channel == "FBM":
                continue
            key = (sid, r.get("msku"), r.get("asin"), r.get("fnsku"))
            matched = channel == "FBA" and str(r.get("sid")) == str(sid) and all(isinstance(v, str) and v for v in key[1:])
            store_rows.append(_inventory_row(
                r, meta, target_days=target_days, warn_days=warn_days, complete=not (catalog_stale or gaps),
                sales30=sales.get(key) if matched else None,
            ))
        rows.extend(store_rows)
        live = [x for x in store_rows if not x["dormant"]]
        storage = [x["storage_next_month"] for x in live if x["storage_next_month"] is not None]
        per_store.append({
            "sid": sid, "store": meta["name"], "currency": meta["currency"],
            "skus": len(live), "dormant": len(store_rows) - len(live),
            "out": sum(1 for x in live if x["status"] == "out"),
            "low": sum(1 for x in live if x["status"] == "low"),
            "excess": sum(1 for x in live if x["status"] == "excess"),
            "storage_next_month": round(sum(storage), 2) if storage and not gaps else None,
            "synced_at": synced,
        })
        if synced and (not oldest or synced < oldest):
            oldest = synced

    order = {"out": 0, "low": 1, "unknown": 2, "excess": 3, "ok": 4}
    rows.sort(key=lambda x: (x["dormant"], order.get(x["status"], 9),
                             x["cover_days"] if x["cover_days"] is not None else 1e9))
    live = [x for x in rows if not x["dormant"]]
    return {
        "rows": rows,
        "stores": per_store,
        "summary": {
            "skus": len(live),
            "out": sum(1 for x in live if x["status"] == "out"),
            "low": sum(1 for x in live if x["status"] == "low"),
            "excess": sum(1 for x in live if x["status"] == "excess"),
            "restock_skus": sum(1 for x in live if x["restock"]),
            "dormant": len(rows) - len(live),
        },
        "params": {"target_days": target_days, "warn_days": warn_days},
        "synced_at": oldest,
        "stale": "；".join(dict.fromkeys(stale)) if stale else "",
    }


# ── 利润 ─────────────────────────────────────────────────────────────────────

# 两份报表独立核对、独立缓存。不能用数据浏览的某一页替代整个期间。
_SELLER_PROFIT_ROUTE = "/bd/profit/statistics/open/seller/list"
_ASIN_CACHE = "asin_profit.complete"


def _decimal(value: Any) -> Optional[Decimal]:
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and _f(number) is not None else None
    except (InvalidOperation, ValueError, OverflowError):
        return None


def _profit_row(r: Dict[str, Any], store: Dict[str, Any]) -> Dict[str, Any]:
    """金额保留来源精度。毛利率以同口径毛利和销售额交叉校验，不按绝对值猜单位。"""
    sales = _decimal(r.get("totalSalesAmount"))
    ads = _decimal(r.get("totalAdsCost"))
    profit = _decimal(r.get("grossProfit"))
    raw = r.get("grossRate")
    rate = None
    conflict = False
    if sales and profit is not None:
        ratio = profit / sales
        if raw is None or raw == "":
            rate = ratio
        else:
            # 新旧报表样本分别有比率和百分数。仅接受能由金额独立核实的值。
            text = str(raw).strip()
            given = _decimal(text.removesuffix("%"))
            if given is not None:
                value = given / 100 if text.endswith("%") else given
                half_rate = Decimal("0.00005")
                # 美元报表的毛利到分、比率到四位。按两个末位的半单位核对，
                # 与这两种精度相容时保留来源比率，不用已舍入金额反推显示值。
                if (store["currency"] == "USD" and sales.normalize().as_tuple().exponent >= -2
                        and profit.normalize().as_tuple().exponent >= -2
                        and value.normalize().as_tuple().exponent >= -4):
                    if abs(sales * value - profit) <= Decimal("0.005") + abs(sales) * half_rate:
                        rate = value
                elif abs(value - ratio) <= half_rate:
                    rate = ratio
                # 已核实的美元报表给的是小数比率，冲突不能换个单位再试。
                # 仅对其他来源保留旧版无百分号百分数的兼容校验。
                usd_report = store["currency"] == "USD" and ("dataDate" in r or "postedDateLocale" in r)
                if (rate is None and not usd_report and not text.endswith("%")
                        and abs(given / 100 - ratio) <= half_rate):
                    rate = ratio
            conflict = rate is None
    return {
        "sid": store["sid"], "store": store["name"], "currency": store["currency"],
        "asin": str(r.get("asin") or "").strip().upper(),
        "sales": _f(sales), "ads_cost": _f(ads), "profit": _f(profit),
        "margin": _f(rate), "margin_conflict": conflict,
        # 费用按原符号展示。支出与冲销方向尚待单独核对，不推算广告费占比。
        "tacos": None,
    }


def _profit_page(body: Any, offset: int) -> tuple:
    if (not isinstance(body, dict) or str(body.get("code")) != "0"
            or body.get("success") is False or body.get("_account_errors")):
        raise ValueError("利润报表返回异常")
    data = body.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("records"), list):
        raise ValueError("利润报表缺少明细")
    total = str(data.get("total"))
    if not total.isascii() or not total.isdecimal() or str(data.get("offset", offset)) != str(offset):
        raise ValueError("利润报表总数或分页位置异常")
    return data["records"], int(total)


def _check_profit_scope(row: dict, store: dict, base: dict, *, seller: bool) -> None:
    if not isinstance(row, dict) or str(row.get("sid")) != str(store["sid"]):
        raise ValueError("店铺不符")
    if row.get("currencyCode") != store["currency"]:
        raise ValueError("币种缺失或不符")
    _check_profit_dates(row, base, seller=seller)


def _check_profit_dates(row: dict, base: dict, *, seller: bool) -> None:
    for key in ("startDate", "endDate"):
        if key in row and row[key] != base[key]:
            raise ValueError("报表期间不符")
    start, end = base["startDate"], base["endDate"]
    # 单日 ASIN 记录必须能核实业务日。多日汇总的 dataDate 可以是期间末日。
    if not seller and start == end and row.get("dataDate") != start:
        raise ValueError("商品报表日期缺失或不符")
    for key in ("postedDateLocale", "dataDate"):
        if key in row:
            try:
                day = date.fromisoformat(str(row[key])).isoformat()
            except ValueError:
                raise ValueError("报表日期无效") from None
            if not start <= day <= end:
                raise ValueError("报表日期不符")


async def _profit_report(store: dict, base: dict, *, seller: bool, force: bool) -> tuple:
    """同一店铺、期间、币种只缓存完整批次。部分商品行可查阅，不参与合计或排名。"""
    from app.services import store_accounts

    account = store_accounts.by_index(store_accounts.split_sid(store["sid"])[0])
    if not account or not account.enabled or account.id != store.get("erp_account", "main"):
        return [], "", "领星账号不符"
    dataset = "seller_profit.complete" if seller else _ASIN_CACHE
    route = _SELLER_PROFIT_ROUTE if seller else _data.READ_DATASETS["asin_profit"]["route"]
    scope = {**base, "account": account.id, "seller": store.get("seller_id"),
             "site": store.get("marketplace_id"), "currency": store["currency"]}
    key = _data._params_hash(dataset, scope)
    old = _data._cache_get(dataset, key, 7 * 86400)
    if old:
        # 旧版本写入的完整批次没有校验 dataDate，命中和失败回退前都要复查。
        try:
            for row in old["payload"]["data"]:
                _check_profit_scope(row, store, base, seller=seller)
        except (ValueError, KeyError, TypeError):
            old = None
    if not force and old:
        stamp = datetime.fromisoformat(old["synced_at"])
        if 0 <= (datetime.now(timezone.utc) - stamp).total_seconds() <= _TTL_S:
            failed = _data._cache_get(dataset + ".failed", key, _TTL_S)
            reason = ("上次刷新失败，仅供查阅旧记录"
                      if failed and failed["payload"] == old["synced_at"] else "")
            return old["payload"]["data"], old["synced_at"], reason
    rows: List[dict] = []
    seen = set()
    total = None
    try:
        if not force and _recently_failed():
            raise _gw.LingXingError("领星连接失败")
        for _ in range(_PROFIT_MAX_PAGES):
            params = {**base, "length": _PROFIT_PAGE, "offset": len(rows)}
            if seller:
                params["currencyCode"] = store["currency"]
            body = await _gw.call_openapi_read(route, params, method="POST", caller="store_insights")
            page, count = _profit_page(body, len(rows))
            if total is not None and count != total:
                raise ValueError("报表总数变化")
            total = count
            if seller and total > 1:
                raise ValueError("多条店铺记录，期间口径待核")
            if len(page) > _PROFIT_PAGE or len(rows) + len(page) > total:
                raise ValueError("报表行数与总数不符")
            for row in page:
                _check_profit_scope(row, store, base, seller=seller)
                if not seller:
                    asin = str(row.get("asin") or "").strip().upper()
                    if not asin or asin in seen:
                        raise ValueError("ASIN 缺失或重复")
                    seen.add(asin)
                rows.append(row)
            if len(rows) == total:
                synced = _data._cache_put(dataset, key, scope, {"data": rows})
                return rows, synced, ""
            if not page:
                raise ValueError("报表提前返回空页")
        raise ValueError("超过报表翻页上限")
    except (_gw.LingXingError, TimeoutError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "读取失败"
        if old:
            # 强制刷新失败后，普通刷新也不能把同一份旧缓存当成本次完整结果。
            _data._cache_put(dataset + ".failed", key, scope, old["synced_at"])
            if not rows:
                return old["payload"]["data"], old["synced_at"], f"{reason}，仅供查阅旧记录"
        return rows, "", reason


def _product_totals(raw: List[dict], store: dict) -> dict:
    # 每项指标分别校验；缺一项不影响其他可核实金额，绝不先逐行舍入。
    totals = {}
    for key in ("totalSalesAmount", "grossProfit", "totalAdsCost"):
        values = [_decimal(r.get(key)) for r in raw]
        if values and None not in values:
            totals[key] = sum(values, Decimal(0))
    return _profit_row(totals, store)


async def profit(sids: Optional[List[int]] = None, *, days: int = 7,
                 force: bool = False) -> Dict[str, Any]:
    days = max(1, min(int(days or 7), 7))
    stale: List[str] = []
    stores = await _stores(sids, force=force, stale=stale)
    rows: List[dict] = []
    per_store: List[dict] = []
    now = datetime.now(timezone.utc)
    for sid, store in stores.items():
        meta = {"sid": sid, "store": store["name"], "currency": store["currency"],
                "marketplace": store.get("code")}
        if not store["currency"] or not store.get("marketplace_id") or not store.get("code"):
            per_store.append({**meta, "error": "无法核对站点或币种"})
            continue
        today = now.astimezone(_mkt.tzinfo(store["marketplace_id"], country=store.get("country", ""))).date()
        start = (today - timedelta(days=days)).isoformat()
        end = (today - timedelta(days=1)).isoformat()
        base = {"sids": [sid], "startDate": start, "endDate": end}
        seller, ts, seller_gap = await _profit_report(store, base, seller=True, force=force)
        raw, detail_ts, detail_gap = await _profit_report(store, base, seller=False, force=force)
        details = [_profit_row(r, store) for r in raw]
        if not detail_gap and any(x["sales"] is None or x["profit"] is None for x in details):
            detail_gap = "部分商品缺少销售额或毛利"
        if detail_gap:
            for row in details:
                row["partial"] = True
        rows.extend(details)
        source = "store"
        values = _profit_row(seller[0] if seller else {}, store)
        if seller_gap or values["profit"] is None:
            seller_gap = seller_gap or "店铺毛利缺失"
            if raw and not detail_gap:
                source, values = "products", _product_totals(raw, store)
            else:
                source, values = "missing", _profit_row({}, store)
        values.pop("asin")
        if detail_gap and detail_ts and "旧记录" in detail_gap:
            stale.append(f"{store['name']} 商品报表{detail_gap}")
        per_store.append({
            **meta, **values, "source": source, "start": start, "end": end,
            "store_gap": seller_gap, "detail_gap": detail_gap,
            "asins": len(details), "synced_at": ts if source == "store" else detail_ts,
            "detail_synced_at": detail_ts,
            "losing": None if detail_gap else sum(x["profit"] < 0 for x in details),
        })
    complete = all(not s.get("detail_gap") and not s.get("error") for s in per_store)
    if complete:
        rows.sort(key=lambda x: (x["currency"], x["profit"]))
    return {
        "rows": rows, "stores": per_store,
        "summary": {"asins": len(rows), "losing": sum(s["losing"] for s in per_store) if complete else None,
                    "stores": sum("error" not in s for s in per_store)},
        "window": "按店铺当地日期，不含今天" if stores else "",
        "days": days, "stale": "；".join(dict.fromkeys(stale)),
    }


# ── 单个 ASIN（给 ASIN 详情页用：只读缓存，不发起新的领星调用）────────────────

def cached_for_asin(asin: str) -> Dict[str, Any]:
    """在已有缓存里找这个 ASIN 的库存与利润。详情页打开时不该替用户烧领星配额。"""
    asin = (asin or "").strip().upper()
    out: Dict[str, Any] = {"inventory": [], "profit": [], "inventory_synced_at": "", "profit_synced_at": ""}
    for dataset, key in (("fba_stock", "inventory"), ("asin_profit", "profit")):
        try:
            conn = _gw.connect()
            try:
                cur = conn.execute(
                    "SELECT payload_json, synced_at, params_json FROM lingxing_cache WHERE dataset IN (?,?) "
                    "AND payload_json LIKE ? ORDER BY synced_at DESC LIMIT 20",
                    (dataset, _ASIN_CACHE if key == "profit" else dataset, f"%{asin}%"))
                hits = cur.fetchall()
            finally:
                conn.close()
        except Exception:
            logger.debug("cached_for_asin(%s) 读缓存失败", dataset, exc_info=True)
            continue
        seen = set()
        for payload_json, synced_at, params_json in hits:
            try:
                rows = _data._extract_rows(_json.loads(payload_json))
                params = _json.loads(params_json or "{}") if key == "profit" else {}
            except Exception:
                continue
            for r in rows if isinstance(rows, list) else []:
                if not isinstance(r, dict) or str(r.get("asin") or "").upper() != asin:
                    continue
                ident = ((r.get("sid"), r.get("currencyCode")) if key == "profit"
                         else (r.get("msku") or r.get("sid") or r.get("storeName"), dataset))
                if key == "profit" and (not r.get("sid") or not r.get("currencyCode")):
                    continue
                if ident in seen:
                    continue
                if key == "profit" and params.get("startDate") and params.get("endDate"):
                    try:
                        _check_profit_dates(r, params, seller=False)
                    except ValueError:
                        continue
                seen.add(ident)
                store = {"sid": r.get("sid"), "name": str(r.get("storeName") or r.get("wname") or ""),
                         "currency": ""}
                if dataset == "fba_stock":
                    out[key].append(_inventory_row(r, store, target_days=60, warn_days=21,
                                                   complete=_fresh_stock(synced_at)))
                else:
                    store["currency"] = r["currencyCode"]
                    out[key].append({**_profit_row(r, store), "synced_at": synced_at,
                                     "start": params.get("startDate"), "end": params.get("endDate")})
                if not out[f"{key}_synced_at"]:
                    out[f"{key}_synced_at"] = synced_at
    return out
