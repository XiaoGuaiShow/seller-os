"""库存页和预警共用的领星只读分页、缓存与分站近 30 天销量。"""

from __future__ import annotations

import asyncio
import hashlib
import math
from datetime import timedelta
from typing import Any, Optional
from weakref import WeakValueDictionary

from app.services import lingxing_data as data, lingxing_service as gw, store_accounts

_AWD = "/basicOpen/openapi/storage/awdWarehouseDetail"
_OWS = "/erp/sc/routing/owms/inbound/listInbound"
_FBA_SHIPMENTS = "/erp/sc/data/fba_report/shipmentList"
_AWD_PLANS = "/amzStaServer/openapi/awd/inbound-plan/page"
_LISTING = "/erp/sc/data/mws/listing"
_PERFORMANCE = data.READ_DATASETS["product_performance"]["route"]
_CALLER = "inventory_supply"
_TTL = 1800
# 同一路由只允许一个在途请求。按事件循环隔离，最后一个等待者退出后不保留锁。
_route_locks = WeakValueDictionary()


def _f(v: Any) -> Optional[float]:
    """领星的数字常以字符串出现（"0.00"）；空串 / None / 非数字 → None。"""
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _quantity(value: Any) -> Optional[int]:
    """件数缺失或无效时保留未知，不能把空值当成库存为零。"""
    n = _f(value)
    return int(n) if n is not None and n >= 0 and n.is_integer() and not isinstance(value, bool) else None


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _require(ok):
    if not ok:
        raise ValueError("身份或页数校验失败")


def connection():
    _require(gw.is_master_enabled())
    account = store_accounts.primary()
    _require(not store_accounts.is_multi() and account.enabled and account.configured)
    # 同一主账号槽位换绑后，不得沿用原连接的缓存。
    return hashlib.sha256(f"{account.host}|{account.appid}".encode()).hexdigest()


async def _pages(route, params, key, size=200):
    """整批核齐再使用。AWD 的总数在 data 内，备货单页码从 1 开始。"""
    result, seen, total = [], set(), None
    for index in range(40):
        _require(not store_accounts.is_multi())
        paging = {"page": index + 1, "page_size": size} if route == _OWS else {"offset": len(result), "length": size}
        if route == _AWD_PLANS:
            paging = {"page": index + 1, "length": size}
        lock = _route_locks.setdefault((asyncio.get_running_loop(), route), asyncio.Lock())
        async with lock:
            _require(not store_accounts.is_multi())
            body = await gw.call_openapi_read(route, {**params, **paging}, caller=_CALLER)
            if route in (_PERFORMANCE, _LISTING, _FBA_SHIPMENTS, _AWD_PLANS):
                # 令牌桶容量为 1。并发浏览器也须按同一接口串行，避免耗尽令牌桶。
                await asyncio.sleep(1.2)
        _require(
            isinstance(body, dict)
            and body.get("code") == 0
            and not body.get("_account_errors")
            and not body.get("error_details")
            and body.get("success") is not False
        )
        nested = route in (_AWD, _PERFORMANCE)
        envelope = body.get("data") if nested else body
        _require(isinstance(envelope, dict))
        rows, count = envelope.get("list" if nested else "data"), envelope.get("total")
        if route == _FBA_SHIPMENTS:
            # 货件条数在外层 total，商品明细在 data.list[].item_list。
            _require(isinstance(rows, dict))
            rows = rows.get("list")
        if route == _AWD_PLANS:
            _require(isinstance(rows, dict) and rows.get("current") == index + 1)
            rows, count = rows.get("records"), rows.get("total")
        _require(type(count) is int and 0 <= count <= size * 40)
        if total is None:
            total = count
        _require(count == total and isinstance(rows, list) and len(rows) == min(size, total - len(result)))
        for row in rows:
            _require(isinstance(row, dict))
            identity = key(row)
            _require(identity and identity not in seen)
            seen.add(identity)
            result.append(row)
        if len(result) == total:
            return result
    raise ValueError("超过读取上限")


async def shipments(catalog, today):
    """只保留核对货件所需字段。is_closed 是 ERP 标记，不能替代亚马逊货件状态。"""
    params = {
        "sid": ",".join(sorted(catalog)),
        "start_date": str(today - timedelta(days=179)),
        "end_date": str(today),
    }

    def identity(row):
        sid, shipment = _quantity(row.get("sid")), _text(row.get("shipment_id"))
        _require(str(sid) in catalog and shipment)
        return sid, shipment

    rows = await _pages(_FBA_SHIPMENTS, params, identity, size=100)
    out = []
    for row in rows:
        sid, shipment = identity(row)
        status = _text(row.get("shipment_status")).upper()
        flag = _quantity(row.get("is_awd"))
        if status in ("DELETED", "CANCELLED"):
            continue
        items = row.get("item_list")
        _require(isinstance(items, list) and items)
        seen = set()
        for item in items:
            _require(isinstance(item, dict))
            # 同一货件重复返回某商品时无法分辨多个批次与重复行，整批降级。
            msku, fnsku, asin = (_text(item.get(k)) for k in ("msku", "fnsku", "asin"))
            _require(msku and (msku, fnsku, asin) not in seen)
            seen.add((msku, fnsku, asin))
            out.append(
                {
                    "sid": sid,
                    "shipment": shipment,
                    "status": status,
                    "from_awd": bool(flag) if flag in (0, 1) else None,
                    "msku": msku,
                    "fnsku": fnsku,
                    "asin": asin,
                    "sku": _text(item.get("sku")),
                    "sent": _quantity(item.get("quantity_shipped")),
                    "received": _quantity(item.get("quantity_received")),
                }
            )
    return out


async def _listings(catalog):
    """用 Listing 的滚动销量。停售可能是缺货的结果，故保留停售行。"""
    result = []
    for sid in catalog:
        rows = await _pages(_LISTING, {"sid": sid, "is_delete": 0}, lambda r: _text(r.get("seller_sku")), 1000)
        for r in rows:
            _require(str(r.get("sid")) == sid and _quantity(r.get("is_delete")) == 0)
            channel = _text(r.get("fulfillment_channel_type")).upper()
            if channel == "FBM":
                continue
            result.append(
                {
                    "sid": int(sid),
                    "msku": r["seller_sku"],
                    "asin": _text(r.get("asin")),
                    "fnsku": _text(r.get("fnsku")),
                    "channel": channel,
                    "status": _quantity(r.get("status")),
                    "condition": _quantity(r.get("item_condition")),
                    "available": _quantity(r.get("afn_fulfillable_quantity")),
                    "sales30": _quantity(r.get("thirty_volume")),
                }
            )
    return result


async def read_source(dataset, params, loader, catalog, account, force):
    key = data._params_hash(dataset, params)
    hit = None if force else data._cache_get(dataset, key, _TTL)
    stale = False
    if hit is None:
        try:
            rows = await asyncio.wait_for(loader(catalog), timeout=120)
            _require(account == connection())
            hit = {"payload": rows, "synced_at": data._cache_put(dataset, key, params, rows)}
        except (ValueError, TypeError, gw.LingXingError, TimeoutError):
            hit = data._cache_get(dataset, key, 86400)
            stale = True
    return {
        "rows": hit["payload"] if hit else [],
        "synced_at": hit["synced_at"] if hit else "",
        "stale": stale,
    }


# 库存和销量接口并发打开时，共用本次 Listing 分页。仅合并同一事件循环、连接、店铺和日期的请求。
_listing_reads = WeakValueDictionary()


async def listing_source(connection, catalog, today, *, force):
    dataset = "inventory_board_listings"
    params = {"connection": connection, "stores": sorted(catalog.items()), "day": str(today)}
    key = (asyncio.get_running_loop(), data._params_hash(dataset, params), force)
    task = _listing_reads.get(key)
    if task is None or task.done():
        task = asyncio.create_task(read_source(dataset, params, _listings, catalog, connection, force))
        _listing_reads[key] = task
    return await asyncio.shield(task)


_WAREHOUSES = "/erp/sc/data/local_inventory/warehouse"
_STOCK = "/erp/sc/routing/data/local_inventory/inventoryDetails"
_PO = "/erp/sc/routing/data/local_inventory/purchaseOrderList"


async def _directory(kind):
    rows = await _pages(_WAREHOUSES, {"type": kind, "is_delete": "0"}, lambda x: _quantity(x.get("wid")))
    result = {}
    for row in rows:
        name = _text(row.get("name"))
        _require(name and _quantity(row.get("type")) == kind and _quantity(row.get("is_delete")) == 0)
        result[int(row["wid"])] = name
    return result


def _product(row, sid, wid):
    product, sku = _quantity(row.get("product_id")), _text(row.get("sku"))
    _require(product and sku and wid)
    return {"sid": sid, "wid": wid, "product": product, "sku": sku, "fnsku": _text(row.get("fnsku"))}


async def _awd(catalog, names):
    if not names:
        return []
    # AWD 明细使用仓名而非仓号，按仓号限定请求，不靠仓名相似度匹配。
    out = []
    for wid, name in names.items():
        rows = await _pages(
            _AWD,
            {"wids": str(wid), "search_field": "sku", "is_hide_zero_stock": 0},
            lambda r: (str(r.get("sid")), r.get("seller_sku"), r.get("fnsku"), r.get("product_id")),
        )
        for row in rows:
            sid = _quantity(row.get("sid"))
            if str(sid) not in catalog:
                continue
            _require(_text(row.get("wname")) == name)
            out.append(
                dict(
                    **_product(row, sid, wid),
                    name=name,
                    msku=_text(row.get("seller_sku")),
                    asin=_text(row.get("asin")),
                    available=_quantity(row.get("available_distributable_quantity")),
                    reserved=_quantity(row.get("reserved_distributable_quantity")),
                    inbound=_quantity(row.get("awd_actual_quantity_shipped")),
                    marked=_quantity(row.get("awd_quantity_shipped")),
                    to_fba=_quantity(row.get("awd_to_fba_quantity_shipped")),
                )
            )
    return out


async def _inventory(catalog, kind, names):
    if not names:
        return []
    rows = await _pages(
        _STOCK,
        {"wid": ",".join(map(str, sorted(names)))},
        lambda r: (str(r.get("wid")), str(r.get("seller_id")), str(r.get("product_id")), r.get("fnsku")),
        size=500,
    )
    out = []
    for r in rows:
        wid, sid = _quantity(r.get("wid")), _quantity(r.get("seller_id"))
        _require(wid in names)
        if sid != 0 and str(sid) not in catalog:
            # 账号级的通用库存只给该主连接管理员单独核对，不能贴给任一站。
            continue
        if not (sid and _text(r.get("fnsku"))) and all(
            _quantity(r.get(k)) == 0
            for k in ("product_total", "product_valid_num", "product_lock_num", "quantity_receive", "product_onway")
        ):
            continue
        name = names[wid]
        out.append(
            dict(
                **_product(r, sid, wid),
                name=name,
                kind=kind,
                factory=kind == 1 and name.endswith(("工厂仓", "工厂仓库")),
                total=_quantity(r.get("product_total")),
                available=_quantity(r.get("product_valid_num")),
                locked=_quantity(r.get("product_lock_num")),
                pending=_quantity(r.get("quantity_receive")),
                transfer=_quantity(r.get("product_onway")),
            )
        )
    return out


async def purchase_rows(today):
    params = {
        "search_field_time": "update_time",
        "start_date": str(today - timedelta(days=364)),
        "end_date": str(today),
    }
    return await _pages(_PO, params, lambda r: _text(r.get("order_sn")))
