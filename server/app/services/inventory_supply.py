"""库存页补充数据。只缓存按当前主连接授权范围筛过的展示字段，不保存采购价格或联系人。"""

from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from weakref import WeakValueDictionary

from app.services import lingxing_data as data, lingxing_service as gw, store_accounts
from app.services.auto_reports import Ctx, EngineError, stores
from app.services.store_insights_service import _quantity as qty

_WAREHOUSES = "/erp/sc/data/local_inventory/warehouse"
_STOCK = "/erp/sc/routing/data/local_inventory/inventoryDetails"
_AWD = "/basicOpen/openapi/storage/awdWarehouseDetail"
_PO = "/erp/sc/routing/data/local_inventory/purchaseOrderList"
_OWS = "/erp/sc/routing/owms/inbound/listInbound"
_FBA_SHIPMENTS = "/erp/sc/data/fba_report/shipmentList"
_AWD_PLANS = "/amzStaServer/openapi/awd/inbound-plan/page"
_LISTING = "/erp/sc/data/mws/listing"
_PERFORMANCE = data.READ_DATASETS["product_performance"]["route"]
_CALLER = "inventory_supply"
_TTL = 1800
# 同一路由只允许一个在途请求。按事件循环隔离，最后一个等待者退出后不保留锁。
_route_locks = WeakValueDictionary()


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _require(ok):
    if not ok:
        raise ValueError("身份或页数校验失败")


def _connection():
    stores._need_lingxing()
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


async def _listings(catalog):
    """用 Listing 的滚动销量。停售可能是缺货的结果，故保留停售行。"""
    result = []
    for sid in catalog:
        rows = await _pages(_LISTING, {"sid": sid, "is_delete": 0}, lambda r: _text(r.get("seller_sku")), 1000)
        for r in rows:
            _require(str(r.get("sid")) == sid and qty(r.get("is_delete")) == 0)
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
                    "status": qty(r.get("status")),
                    "condition": qty(r.get("item_condition")),
                    "available": qty(r.get("afn_fulfillable_quantity")),
                    "sales30": qty(r.get("thirty_volume")),
                }
            )
    return result


async def _history(catalog, today):
    """按 MSKU 取近 90 天。只接受一店一 ASIN 一 MSKU，禁止把 ASIN 销量分给各链接。"""

    def identity(r):
        prices = r.get("price_list")
        _require(isinstance(prices, list) and len(prices) == 1 and isinstance(prices[0], dict))
        return _text(prices[0].get("seller_sku"))

    result = []
    for sid in catalog:
        params = {
            "sid": sid,
            "start_date": str(today - timedelta(days=90)),
            "end_date": str(today - timedelta(days=1)),
            "summary_field": "msku",
            "sort_field": "volume",
            "sort_type": "desc",
            "is_recently_enum": False,
            "purchase_status": 0,
        }
        for r in await _pages(_PERFORMANCE, params, identity, 1000):
            asins = r.get("asins")
            _require(isinstance(asins, list) and len(asins) == 1 and isinstance(asins[0], dict))
            link = r["price_list"][0]
            _require(r.get("sids") == [int(sid)] and str(link.get("sid")) == str(asins[0].get("sid")) == sid)
            volume = qty(r.get("volume"))
            _require(volume is not None and volume == qty(link.get("volume")) and _text(asins[0].get("asin")))
            result.append({"sid": int(sid), "msku": identity(r), "asin": asins[0]["asin"], "sales90": volume})
    return result


async def _restock(catalog):
    rows = await stores.restock_pages(Ctx(), catalog, caller=_CALLER)
    out = []
    for sku, scope, main in rows:
        listings = []
        for node in main["item_list"] or [main]:
            info = node["basic_info"]
            listings.append(
                {"sid": int(info["sid"]), "fnsku": info["msku_fnsku_list"][0]["fnsku"], "asin": _text(info.get("asin"))}
            )
        out.append(
            dict(
                id=main["basic_info"]["hash_id"],
                msku=sku,
                scope=scope,
                listings=listings,
                **stores.restock_values(main),
            )
        )
    return out


async def _directory(kind):
    rows = await _pages(_WAREHOUSES, {"type": kind, "is_delete": "0"}, lambda x: qty(x.get("wid")))
    result = {}
    for row in rows:
        name = _text(row.get("name"))
        _require(name and qty(row.get("type")) == kind and qty(row.get("is_delete")) == 0)
        result[int(row["wid"])] = name
    return result


def _product(row, sid, wid):
    product, sku = qty(row.get("product_id")), _text(row.get("sku"))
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
            sid = qty(row.get("sid"))
            if str(sid) not in catalog:
                continue
            _require(_text(row.get("wname")) == name)
            out.append(
                dict(
                    **_product(row, sid, wid),
                    name=name,
                    msku=_text(row.get("seller_sku")),
                    asin=_text(row.get("asin")),
                    available=qty(row.get("available_distributable_quantity")),
                    reserved=qty(row.get("reserved_distributable_quantity")),
                    inbound=qty(row.get("awd_actual_quantity_shipped")),
                    marked=qty(row.get("awd_quantity_shipped")),
                    to_fba=qty(row.get("awd_to_fba_quantity_shipped")),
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
        wid, sid = qty(r.get("wid")), qty(r.get("seller_id"))
        _require(wid in names)
        if sid != 0 and str(sid) not in catalog:
            # 账号级的通用库存只给该主连接管理员单独核对，不能贴给任一站。
            continue
        if not (sid and _text(r.get("fnsku"))) and all(
            qty(r.get(k)) == 0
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
                total=qty(r.get("product_total")),
                available=qty(r.get("product_valid_num")),
                locked=qty(r.get("product_lock_num")),
                pending=qty(r.get("quantity_receive")),
                transfer=qty(r.get("product_onway")),
            )
        )
    return out


async def _orders(catalog, today):
    params = {
        "search_field_time": "update_time",
        "start_date": str(today - timedelta(days=364)),
        "end_date": str(today),
    }
    rows = await _pages(_PO, params, lambda r: _text(r.get("order_sn")))
    out = []
    for order in rows:
        status = qty(order.get("status"))
        _require(status is not None or str(order.get("status")) == "-1")
        if status != 2:
            continue
        items = order.get("item_list")
        _require(isinstance(items, list) and items)
        seen = set()
        for item in items:
            _require(isinstance(item, dict))
            sid = qty(item.get("sid"))
            if sid != 0 and str(sid) not in catalog:
                continue
            _require(qty(item.get("is_delete")) in (0, 1))
            if int(item["is_delete"]):
                continue
            line = qty(item.get("id"))
            _require(line and line not in seen)
            seen.add(line)
            out.append(
                dict(
                    **_product(item, sid, qty(item.get("wid"))),
                    order=order["order_sn"],
                    line=line,
                    name=_text(item.get("ware_house_name")),
                    ordered=qty(item.get("quantity_real")),
                    received=qty(item.get("quantity_entry")),
                    pending=qty(item.get("quantity_receive")),
                    returned=qty(item.get("quantity_return")),
                    exchanged=qty(item.get("quantity_exchange")),
                    due=_text(item.get("expect_arrive_time")),
                )
            )
    return out


async def _shipments(catalog, today):
    """只保留核对货件所需字段。is_closed 是 ERP 标记，不能替代亚马逊货件状态。"""
    params = {
        "sid": ",".join(sorted(catalog)),
        "start_date": str(today - timedelta(days=179)),
        "end_date": str(today),
    }

    def identity(row):
        sid, shipment = qty(row.get("sid")), _text(row.get("shipment_id"))
        _require(str(sid) in catalog and shipment)
        return sid, shipment

    rows = await _pages(_FBA_SHIPMENTS, params, identity, size=100)
    out = []
    for row in rows:
        sid, shipment = identity(row)
        status = _text(row.get("shipment_status")).upper()
        flag = qty(row.get("is_awd"))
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
                    "sent": qty(item.get("quantity_shipped")),
                    "received": qty(item.get("quantity_received")),
                }
            )
    return out


async def _awd_shipments(catalog, today):
    """按备货单和店铺关联实际货件。多对多关系不拆分数量，保留待核。"""
    result = {}
    seen = set()
    for days in range(0, 360, 90):
        end = today - timedelta(days=days)
        rows = await _pages(
            _AWD_PLANS,
            {
                "sidList": sorted(map(int, catalog)),
                "dateType": 2,
                "startDateTime": str(end - timedelta(days=89)),
                "endDateTime": str(end),
            },
            lambda r: (qty(r.get("sid")), _text(r.get("orderId"))),
            size=20,
        )
        for plan in rows:
            sid = qty(plan.get("sid"))
            plan_id = _text(plan.get("orderId"))
            _require(str(sid) in catalog and plan_id and (sid, plan_id) not in seen)
            seen.add((sid, plan_id))
            shipments = plan.get("awdShipmentVOS")
            if shipments is None:
                continue
            _require(isinstance(shipments, list))
            for item in shipments:
                _require(isinstance(item, dict) and qty(item.get("sid")) == sid)
                _require(_text(item.get("orderId")) == plan_id)
                number = _text(item.get("shipmentId"))
                orders = item.get("stockOrderIdList") or []
                _require(isinstance(orders, list))
                order_ids = {_text(v) for v in orders} | {_text(item.get("stockOrderId"))}
                order_ids.discard("")
                for order in order_ids:
                    link = (sid, order)
                    if not number or len(order_ids) != 1 or link in result:
                        result[link] = None
                    else:
                        result[link] = (number, _text(item.get("status")).upper())
    return [
        {"sid": sid, "order": order, "shipment": pair[0], "status": pair[1]}
        for (sid, order), pair in result.items()
        if pair
    ]


async def _transfers(catalog):
    names = await _directory(6)
    if not names:
        return []
    rows = await _pages(
        _OWS,
        {"status": 50, "is_delete": 0, "r_wid": sorted(names)},
        lambda r: _text(r.get("overseas_order_no")),
        size=50,
    )
    out = []
    for order in rows:
        wid = qty(order.get("r_wid"))
        _require(wid in names and qty(order.get("status")) == 50 and qty(order.get("is_delete")) == 0)
        _require(isinstance(order.get("products"), list))
        for item in order["products"]:
            _require(isinstance(item, dict))
            sid = qty(item.get("sid"))
            if str(sid) in catalog:
                out.append(
                    dict(
                        **_product(item, sid, wid),
                        order=order["overseas_order_no"],
                        sent=qty(item.get("stock_num")),
                        received=qty(item.get("receive_num")),
                        due=_text(order.get("estimated_time")),
                    )
                )
    return out


def scope_key(connection, catalog):
    return data._params_hash("inventory_scope", {"connection": connection, "stores": sorted(catalog.items())})


async def snapshot(part="stock", *, force=False):
    connection = _connection()
    sellers = await data.fetch_dataset("sellers", {}, caller=_CALLER, force=True)
    catalog = stores.restock_catalog(sellers)
    _require(catalog and connection == _connection())
    today = datetime.now(timezone(timedelta(hours=8))).date()
    scope = {"connection": connection, "stores": sorted(catalog.items())}
    result = {"stores": catalog, "sources": {}, "warnings": [], "scope": scope_key(connection, catalog)}
    # 两路 AWD 读取按需共用同一次仓库目录，全部命中缓存时不请求仓库。
    awd_directory = None

    async def read_awd(catalog, locks=False):
        nonlocal awd_directory
        if awd_directory is None:
            awd_directory = asyncio.create_task(_directory(6))
        names = await asyncio.shield(awd_directory)
        return await _inventory(catalog, 6, names) if locks else await _awd(catalog, names)

    async def local_stock(catalog, kind):
        return await _inventory(catalog, kind, await _directory(kind))

    readers = {
        "restock": ("领星补货", _restock),
        "awd": ("AWD", read_awd),
        "local": ("本地仓", lambda c: local_stock(c, 1)),
        "overseas": ("其他海外仓", lambda c: local_stock(c, 3)),
        "locks": ("AWD 锁定", lambda c: read_awd(c, locks=True)),
        "orders": ("采购明细", lambda c: _orders(c, today)),
    }
    if part == "demand":
        readers = {"listings": ("Listing 销量", _listings), "history": ("90 天销量", lambda c: _history(c, today))}
        result["through"] = str(today - timedelta(days=1))
    elif part == "transfers":
        readers = {
            "transfers": ("AWD 备货单", _transfers),
            "shipments": ("FBA 货件", lambda c: _shipments(c, today)),
            "awd_shipments": ("AWD 货件", lambda c: _awd_shipments(c, today)),
        }

    async def read(name, title, loader):
        dataset = "inventory_board_" + name
        params = (
            {**scope, "day": str(today)}
            if name in ("orders", "shipments", "awd_shipments") or part == "demand"
            else scope
        )
        key = data._params_hash(dataset, params)
        hit = None if force else data._cache_get(dataset, key, _TTL)
        stale = False
        if hit is None:
            try:
                rows = await asyncio.wait_for(loader(catalog), timeout=120)
                _require(connection == _connection())
                hit = {"payload": rows, "synced_at": data._cache_put(dataset, key, params, rows)}
            except (ValueError, TypeError, EngineError, gw.LingXingError, TimeoutError):
                hit = data._cache_get(dataset, key, 86400)
                stale = True
                result["warnings"].append(title + ("读取不全，仅供查看旧记录" if hit else "读取不全，待核"))
        result["sources"][name] = {
            "rows": hit["payload"] if hit else [],
            "synced_at": hit["synced_at"] if hit else "",
            "stale": stale,
        }

    try:
        await asyncio.gather(*(read(k, title, loader) for k, (title, loader) in readers.items()))
    finally:
        if awd_directory and not awd_directory.done():
            awd_directory.cancel()
            await asyncio.gather(awd_directory, return_exceptions=True)
    _require(connection == _connection())
    if part == "transfers":
        sources = result["sources"]
        links = sources.pop("awd_shipments")
        orders = sources["transfers"]
        by_order = {(r["sid"], r["order"]): r for r in links["rows"]}
        # 不改写备货单缓存。旧状态不参与本次核对，备货单本身仍可查看。
        orders["status_synced_at"] = links["synced_at"]
        orders["status_stale"] = links["stale"]
        if not links["stale"] and not orders["stale"]:
            orders["rows"] = [{**r, **by_order.get((r["sid"], r["order"]), {})} for r in orders["rows"]]
    return result
