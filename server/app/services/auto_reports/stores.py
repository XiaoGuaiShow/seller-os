"""店铺类：广告巡检、库存预警、补货建议、否词候选。全部是规则，不用模型。"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Dict, List

from app.services.auto_reports import model as m

_FIX_STORE = "到领星检查这个应用授权了哪些店铺；主力店不在里面，这里就永远是空的"


def _param(ctx, key: str, default: int) -> int:
    """页面上的阈值。0 是有效值，不能用 `or 默认值`。"""
    v = (ctx.params or {}).get(key)
    try:
        return int(v) if v is not None and v != "" else default
    except (TypeError, ValueError):
        return default


def _need_lingxing() -> None:
    from app.services import lingxing_openapi as lo
    from app.services import lingxing_service as gw
    if not lo.is_configured():
        raise m.EngineError("还没有连领星", fix="到系统配置连上领星", link="settings:conn:lingxing")
    if not gw.is_master_enabled():
        raise m.EngineError("领星数据开关没开", fix="到系统配置打开领星", link="settings:conn:lingxing")


def _names(rows: List[Dict[str, Any]]) -> str:
    names = [str(r.get("store") or r.get("name") or "") for r in rows]
    return "、".join(n for n in names[:4] if n) + (f" 等 {len(names)} 家" if len(names) > 4 else "")


async def _waste_terms(sids: Dict[int, Dict[str, Any]], days: int, ctx, errors: List[str]) -> List[Dict[str, Any]]:
    """复用优化器的日期、数据完整性、广告组和点击门槛。"""
    from app.services import lingxing_optimizer as opt
    from app.services import lingxing_service as gw
    out = []
    for n, (sid, st) in enumerate(sids.items(), 1):
        ctx.progress(f"搜索词 {n}/{len(sids)}：{st['store']}")
        try:
            result = await opt.run_store(sid, patrol_days=days)
        except (gw.LingXingError, ValueError) as exc:
            errors.append(f"{st['store']} 搜索词：{exc}")
            continue
        errors.extend(f"{st['store']} {gap}" for gap in result["gaps"])
        for candidate in result["candidates"]:
            metrics = candidate["metrics"]
            out.append(dict(sid=sid, store=st["store"], currency=st["currency"],
                            campaign_id=candidate["campaign_id"], ad_group_id=candidate["ad_group_id"],
                            query=candidate["target_name"], clicks=metrics["clicks"], cost=metrics["spend"],
                            intent=candidate["payload"], start=result["start_date"], end=result["end_date"]))
    return out


async def ad_patrol(ctx) -> Dict[str, Any]:
    from app.services import ads_board_service as ads
    _need_lingxing()
    days = _param(ctx, "days", 7)
    ctx.progress(f"取各店近 {days} 天的广告报表")
    b = await ads.board(days=days, top=500, caller="automation")
    stores, errs = b.get("by_store") or [], b.get("errors") or []
    skipped = (b.get("scope") or {}).get("skipped") or []
    if not stores and skipped:
        return m.report("nodata", f"领星里的 {len(skipped)} 家店都没开广告", notes=[f"没开广告：{_names(skipped)}"], fix=_FIX_STORE)
    if errs and len(errs) == len(stores) and not (b.get("totals") or {}).get("impressions"):
        raise m.EngineError(f"{len(errs)} 家店的广告报表都没取到：{errs[0]['error']}", fix="到系统配置检查领星", link="settings:conn:lingxing")
    tot = b.get("totals") or {}
    if not tot.get("impressions") and not tot.get("spend"):
        n = b.get("configured_campaigns") or 0
        return m.report("nodata", f"{len(stores)} 家店近 {days} 天没有任何广告曝光",
                        stats=[("店铺", len(stores)), ("广告活动", n), ("曝光", 0)], fix=_FIX_STORE,
                        notes=[f"有广告的店：{_names(stores)}"] + ([f"没开广告：{_names(skipped)}"] if skipped else [])
                        + ([f"{len(errs)} 家店有取数失败：{errs[0]['error']}"] if errs else []))
    items: List[Dict[str, Any]] = []
    camp = {(c["sid"], c["campaign_id"]): c for c in b.get("by_campaign") or []}
    level = {"crit": "high", "warn": "mid", "info": "low"}
    for a in b.get("anomalies") or []:
        c = camp.get((a["sid"], a["campaign_id"])) or {}
        cur = c.get("currency") or ""
        acts = []
        if a.get("intent"):
            it = a["intent"]
            acts.append(m.ticket(f"建工单：日预算 {it['cur_value']:g} → {it['new_value']:g}", it))
        acts.append(m.link("看这个活动", "/store?tab=ads"))
        items.append(m.item(m.key_of("ad", a["code"], a["sid"], a["campaign_id"]), f"{a['name']} · {a['label']}",
                            level=level.get(a["severity"], "mid"), why=a.get("detail") or "", group=a.get("store") or "", actions=acts,
                            sort=c.get("spend") or 0, facts=[("花费", m.money(c.get("spend"), cur)), ("销售额", m.money(c.get("sales"), cur)),
                                                             ("ACOS", m.pct(c.get("acos"), frac=True)), ("目标", m.pct(c.get("target_acos"), frac=True)),
                                                             ("日预算", m.money(c.get("daily_budget"), cur))]))
    errors: List[str] = [f"{e['store']}：{e['error']}" for e in errs]
    active = {s["sid"]: s for s in stores if s.get("clicks")}
    terms = await _waste_terms(active, days, ctx, errors)
    terms.sort(key=lambda t: -t["cost"])
    for t in terms[:20]:
        items.append(m.item(m.key_of("term", t["sid"], t["campaign_id"], t["ad_group_id"], t["query"]), f"搜索词「{t['query']}」{int(t['clicks'])} 次点击 0 单",
                            level="high" if t["clicks"] >= 20 else "mid", group=t["store"], sort=t["cost"],
                            why=f"活动 {t['campaign_id']} · 广告组 {t['ad_group_id']} · {t['start']} 至 {t['end']} "
                                f"花费 {m.money(t['cost'], t['currency'])}，没有成交",
                            actions=[m.ticket("建否词工单", t["intent"])]))
    # 花费分币种说，不相加
    spend: Dict[str, float] = {}
    for s in stores:
        if s.get("spend"):
            spend[s.get("currency") or ""] = spend.get(s.get("currency") or "", 0) + s["spend"]
    waste: Dict[str, float] = {}
    for t in terms:
        waste[t["currency"]] = waste.get(t["currency"], 0) + t["cost"]
    hi = sum(1 for i in items if i["level"] == "high")
    head = (f"{len(items)} 处要处理，{hi} 处紧急" if hi else f"{len(items)} 处可以优化") if items else "各活动都在正常范围"
    pending = [s["store"] for s in stores if not (s.get("target") or {}).get("target_acos")]
    if not items and (errors or pending):
        head = "部分建议依据待核" if errors else "目标待确认，暂停预算建议"
    if waste:
        head += "。零单搜索词花费 " + "、".join(m.money(v, c) for c, v in waste.items())
    return m.report("act" if items else "nodata" if errors or pending else "ok", head, items=items, stats=[
        ("店铺", len(stores)), (f"近 {days} 天花费", "、".join(m.money(v, c) for c, v in spend.items()) or "0"),
        ("ACOS", m.pct(tot.get("acos"), frac=True) if len(spend) == 1 else "看各店"), ("0 单词", len(terms))],
        notes=([f"依据不完整：{errors[0]}"] if errors else [])
        + (["、".join(pending) + " 目标待确认，暂停预算建议"] if pending else [])
        + ([f"没开广告：{_names(skipped)}"] if skipped else []),
        tables=[{"title": "各店", "columns": ["店铺", "花费", "销售额", "ACOS", "目标 ACOS", "订单"], "rows": [
            [s["store"], m.money(s.get("spend"), s.get("currency")), m.money(s.get("sales"), s.get("currency")), m.pct(s.get("acos"), frac=True),
             m.pct((s.get("target") or {}).get("target_acos"), frac=True), m.big(s.get("orders"))] for s in stores]}])


async def _inventory(ctx, target: int, warn: int) -> Dict[str, Any]:
    from app.services import store_insights_service as si
    _need_lingxing()
    ctx.progress("取各店 FBA 库存")
    d = await si.inventory(target_days=target, warn_days=warn, force=True)
    bad = [s for s in d["stores"] if s.get("error")]
    if d["stores"] and len(bad) == len(d["stores"]):
        raise m.EngineError(f"{len(bad)} 家店的库存都没取到：{bad[0]['error']}", fix="到系统配置检查领星", link="settings:conn:lingxing")
    d["_bad"] = bad
    return d


def _stock_notes(d: Dict[str, Any]) -> List[str]:
    out = []
    if d.get("stale"):
        out.append(f"库存数据不完整或使用了缓存，相关店铺暂停估算。数据时间 {d.get('synced_at') or '待核'}。{d['stale']}"[:240])
    if d["_bad"]:
        out.append(f"没取到：{_names(d['_bad'])}")
    if d["summary"].get("dormant"):
        out.append(f"{d['summary']['dormant']} 个 SKU 库存各项均为零，未计入")
    return out


def _empty_stock(d: Dict[str, Any]) -> Dict[str, Any]:
    ok = [s for s in d["stores"] if not s.get("error")]
    return m.report("nodata", "没有可用于判断的库存记录", stats=[("已读取店铺", len(ok)), ("库存全零", d["summary"].get("dormant", 0))],
                    notes=_stock_notes(d), fix=_FIX_STORE)


def _daily_label(r: Dict[str, Any]) -> str:
    value = r["daily_sales"]
    if value is None:
        return "—"
    return f"{value:.2f}"


def _stock_risk(r: Dict[str, Any]) -> str:
    if r["fulfillable"] is None:
        return "可售数量待核"
    if r["inbound"]:
        return f"在途 {r['inbound']} 件，到货时间待核"
    if r.get("reserved") and not r["fulfillable"]:
        return f"预留 {r['reserved']} 件，释放时间待核"
    if r["fulfillable"] == 0:
        return "可售为零"
    if r["daily_sales"] == 0:
        return "近 30 天无销量"
    if r["daily_sales"] is None:
        return "近 30 天分站销量待核"
    return "库存数据待核"


async def stock_alert(ctx) -> Dict[str, Any]:
    warn = _param(ctx, "warn_days", 21)
    d = await _inventory(ctx, 60, warn)
    live = [r for r in d["rows"] if not r["dormant"]]
    if not live:
        return _empty_stock(d)
    notes = _stock_notes(d)
    quiet = 0
    items = []
    n = dict.fromkeys(("out", "low", "excess", "unknown"), 0)
    for r in live:
        status = r["status"]
        if status == "unknown" and r["daily_sales"] == 0 and r["fulfillable"] and all(
            r.get(k) is not None for k in ("inbound", "reserved", "unsellable")
        ):
            # 销量明确为零且库存完整时，仅汇总说明。库龄异常仍需逐行提示。
            if not (r["age_181_365"] or r["age_365_plus"] or r["excess"]):
                quiet += 1
                continue
            status = "excess"
        if status in n:
            n[status] += 1
        name = r["name"] or r["msku"]
        base = [("可售", r["fulfillable"]), ("预留", r.get("reserved")), ("在途", r["inbound"]),
                ("不可售", r.get("unsellable")), ("近 30 天日均", _daily_label(r)), ("ASIN", r["asin"])]
        to = m.link("看库存", f"/store?tab=inventory&q={r['msku']}")
        if status == "out":
            items.append(m.item(m.key_of("out", r["sid"], r["msku"]), f"{r['msku']} 当前无可售库存", level="mid",
                                why=f"{name}　{_stock_risk(r)}，暂不估算覆盖缺口",
                                group=r["store"], facts=base, actions=[to], image=r["image"], sort=1e6))
        elif status == "low":
            cd = r["cover_days"] or 0
            items.append(m.item(m.key_of("low", r["sid"], r["msku"]), f"{r['msku']} 可售预计撑 {cd:g} 天", level="high" if cd <= warn / 2 else "mid",
                                why=name + (f"　从今天起覆盖 60 天，估算缺口 {r['restock']} 件" if r["restock"] is not None
                                            else f"　{_stock_risk(r)}，暂不估算覆盖缺口"), group=r["store"], facts=base,
                                actions=[to], image=r["image"], sort=1e5 - cd))
        elif status == "unknown":
            items.append(m.item(m.key_of("unknown", r["sid"], r["msku"]), f"{r['msku']} 库存待核",
                                why=_stock_risk(r), group=r["store"], facts=base, actions=[to], image=r["image"]))
        elif r["age_365_plus"] or r["age_181_365"] or r["excess"]:
            old = r["age_365_plus"] + r["age_181_365"]
            items.append(m.item(m.key_of("old", r["sid"], r["msku"]), f"{r['msku']} " + (f"{old} 件库龄超过 180 天" if old else f"冗余 {r['excess']} 件"),
                                level="mid" if r["age_365_plus"] else "low", group=r["store"], image=r["image"], actions=[to],
                                why=name + (f"　下月仓储费 {m.money(r['storage_next_month'], r['currency'])}" if r["storage_next_month"] else "")
                                + (f"　亚马逊建议：{r['recommended_action']}" if r["recommended_action"] else ""),
                                facts=[*base, ("365 天以上", r["age_365_plus"] or "")], sort=r["storage_next_month"] or 0))
    if quiet:
        note = f"{quiet} 个 SKU 近 30 天无销量，未估算可售天数"
        if quiet == len(live):
            return m.report("nodata", note, notes=notes, stats=[("库存 SKU", len(live))])
        notes.append(note)
    parts = [f"{n[k]} 个{label}" for k, label in (("low", "快断货"), ("out", "无可售库存"),
                                                ("excess", "压货"), ("unknown", "待核")) if n[k]]
    if d.get("stale") or d["_bad"]:
        parts.append("部分库存待核")
    head = "，".join(parts) or ("有长库龄库存需复核" if items else f"{len(live) - quiet} 个 SKU 未发现库存预警")
    return m.report("act" if items else "nodata" if parts else "ok", head, items=items, notes=notes,
                    stats=[("库存 SKU", len(live)), (f"不足 {warn} 天", n["low"]), ("无可售", n["out"]), ("压货", n["excess"])])


_RESTOCK_ROUTE = "/erp/sc/routing/restocking/analysis/getSummaryList"
_DIRECTIONS = (
    ("采购", "quantity_sug_purchase", "sug_date_purchase"),
    ("本地仓发 FBA", "quantity_sug_local_to_fba", "sug_date_send_local"),
    ("本地仓发海外仓", "quantity_sug_local_to_oversea", "sug_date_send_local"),
    ("海外仓发 FBA", "quantity_sug_oversea_to_fba", "sug_date_send_oversea"),
)


def _require_scope(ok: bool) -> None:
    if not ok:
        raise m.EngineError("领星补货记录重复或关联商品、店铺待核，已暂停建议",
                            fix="请核对领星补货列表的主行、共享店铺和 MSKU 对应关系")


def _restock_scope(row: dict, stores: Dict[str, str], seen_ids: set, seen_listings: set) -> tuple:
    """主行是建议单位。子行只确认归属，不参与库存、销量或建议量计算。"""
    def identity(node, kind):
        _require_scope(isinstance(node, dict) and isinstance(node.get("basic_info"), dict))
        info = node["basic_info"]
        key, sid = info.get("hash_id"), str(info.get("sid"))
        _require_scope(info.get("data_type") == 2 and info.get("node_type") == kind and sid in stores)
        _require_scope(isinstance(key, str) and key.strip() and key not in seen_ids)
        seen_ids.add(key)
        pairs = info.get("msku_fnsku_list")
        _require_scope(isinstance(pairs, list) and pairs and all(isinstance(p, dict) for p in pairs))
        sku = pairs[0].get("msku")
        _require_scope(isinstance(sku, str) and sku.strip() and all(p.get("msku") == sku for p in pairs))
        _require_scope(all(isinstance(p.get("fnsku"), str) and p["fnsku"].strip() for p in pairs))
        return sid, sku, [p["fnsku"] for p in pairs]

    _require_scope(isinstance(row, dict) and isinstance(row.get("item_list"), list))
    children = row["item_list"]
    sid, sku, fnskus = identity(row, 1 if children else 3)
    sids = []
    if children:
        _require_scope(len(children) == len(fnskus))
        child_fnskus = []
        for child in children:
            child_sid, child_sku, child_fns = identity(child, 2)
            _require_scope(child_sku == sku and len(child_fns) == 1 and not child.get("item_list"))
            child_fnskus.extend(child_fns)
            sids.append(child_sid)
        _require_scope(sid in sids and sorted(child_fnskus) == sorted(fnskus))
    else:
        _require_scope(len(fnskus) == 1)
        sids.append(sid)
    for store in sids:
        _require_scope((store, sku) not in seen_listings)
        seen_listings.add((store, sku))
    return sku, "、".join(stores[s] for s in sorted(sids))


async def _restock_rows(ctx) -> List[tuple]:
    from app.services import lingxing_data as data, store_accounts

    # sid_list 不属于多账号网关的 sid/sids 拆分契约，不能向其它账号广播店铺编号。
    if store_accounts.is_multi():
        raise m.EngineError("多领星账号的补货范围待核，已暂停建议")
    ctx.progress("核对领星店铺")
    catalog = await data.fetch_dataset("sellers", {}, caller="restock", force=True)
    return await restock_pages(ctx, restock_catalog(catalog))


def restock_catalog(catalog: dict) -> dict:
    stores = {}
    _require_scope(isinstance(catalog, dict) and isinstance(catalog.get("rows"), list) and not catalog.get("cached"))
    for entry in catalog["rows"]:
        _require_scope(isinstance(entry, dict))
        sid = str(entry.get("sid"))
        _require_scope(sid.isdecimal() and int(sid) > 0 and sid not in stores)
        stores[sid] = f"{entry.get('name') or '店铺'} #{sid}"
    return stores


async def restock_pages(ctx, stores: dict, *, caller: str = "restock") -> list:
    from app.services import lingxing_service as gw, store_accounts

    if not stores:
        return []

    rows, seen_ids, seen_listings = [], set(), set()
    total = None
    # 整批查授权店铺，沿用 ERP 当前补货模式。只按主行翻页，绝不按子行计数。
    page_size, max_pages = 50, 40
    for page in range(max_pages):
        ctx.progress(f"读取领星补货建议，第 {page + 1} 页")
        params = {"sid_list": sorted(stores), "data_type": 2, "offset": len(rows), "length": page_size}
        if store_accounts.is_multi():
            raise m.EngineError("多领星账号的补货范围待核，已暂停建议")
        result = await gw.call_openapi_read(_RESTOCK_ROUTE, params, caller=caller)
        if (not isinstance(result, dict) or result.get("code") != 0 or result.get("_account_errors")
                or not isinstance(result.get("data"), list) or type(result.get("total")) is not int):
            raise m.EngineError("领星补货列表返回异常，已暂停建议")
        batch, count = result["data"], result["total"]
        if total is None:
            total = count
            if total > page_size * max_pages:
                break
        if count != total or count < len(rows) or len(batch) != min(page_size, count - len(rows)):
            raise m.EngineError("领星补货列表数量变化或缺页，已暂停建议")
        for row in batch:
            sku, scope = _restock_scope(row, stores, seen_ids, seen_listings)
            rows.append((sku, scope, row))
        if len(rows) == total:
            return rows
    raise m.EngineError("领星补货列表超过本次读取上限，已暂停建议")


def _source_date(value: Any, fmt: str = "%Y-%m-%d") -> str:
    if isinstance(value, str):
        try:
            if datetime.strptime(value, fmt).strftime(fmt) == value:
                return value
        except ValueError:
            pass
    return ""


def restock_values(row: dict) -> dict:
    """库存页与补货报告共用同一个主行、四个方向和建议校验。"""
    from app.services.store_insights_service import _quantity, _f

    def section(key):
        return row[key] if isinstance(row.get(key), dict) else {}

    basic = row["basic_info"]
    amazon, scm, sug = section("amazon_quantity_info"), section("scm_quantity_info"), section("suggest_info")
    sync = _source_date(basic.get("sync_time"), "%Y-%m-%d %H:%M:%S")
    available = _quantity(amazon.get("afn_fulfillable_quantity"))
    effective = _quantity(amazon.get("amazon_quantity_valid"))
    inbound = _quantity(amazon.get("amazon_quantity_shipping"))
    local = _quantity(scm.get("sc_quantity_local_valid"))
    overseas = _quantity(scm.get("sc_quantity_oversea_valid"))
    transit = _quantity(scm.get("sc_quantity_oversea_shipping"))
    ordered = _quantity(scm.get("sc_quantity_purchase_shipping"))
    sales = _quantity(section("sales_info").get("sales_total_30"))
    raw_avg = sug.get("estimated_sale_avg_quantity")
    avg = None if isinstance(raw_avg, bool) else _f(raw_avg)
    if avg is not None and avg < 0:
        avg = None
    stock = [available, effective, inbound, local, overseas, transit, ordered]
    quantities = [_quantity(sug.get(k)) for _, k, _ in _DIRECTIONS]
    dates = [_source_date(sug.get(k)) for _, _, k in _DIRECTIONS]
    risk = _quantity(sug.get("out_stock_flag"))
    risk_date = _source_date(sug.get("out_stock_date")) if risk == 1 else ""
    excluded = _quantity(section("ext_info").get("restock_status"))

    issues = []
    if not sync or None in stock or None in quantities or risk not in (0, 1) or excluded not in (0, 1):
        issues.append("补货数据待核")
    if not sales or not avg:
        issues.append("销量依据待核")
    if any(q and not day for q, day in zip(quantities, dates)):
        issues.append("建议日期待核")
    if excluded == 1 and any(quantities):
        issues.append("无需补货标记与建议量冲突")
    trusted = not issues and (risk != 1 or bool(risk_date))
    if risk == 1:
        issues.append("预计断货 " + (risk_date or "日期待核"))
    if available == 0:
        issues.append("当前无可售库存")
    if ordered:
        issues.append(f"采购待交付 {ordered} 件")

    return {
        "available": available,
        "effective": effective,
        "inbound": inbound,
        "local": local,
        "overseas": overseas,
        "transit": transit,
        "ordered": ordered,
        "sales": sales,
        "avg": avg,
        "risk": risk,
        "risk_date": risk_date,
        "sync": sync,
        "issues": issues,
        "trusted": trusted,
        "excluded": excluded,
        "directions": [
            {"label": label, "quantity": q if trusted and not excluded else None, "date": day}
            for (label, _, _), q, day in zip(_DIRECTIONS, quantities, dates)
        ],
    }


def _restock_line(sku: str, scope: str, row: dict, items: list, supply: list, advice: list) -> tuple:
    v = restock_values(row)
    basic = row["basic_info"]
    available, inbound, local = v["available"], v["inbound"], v["local"]
    overseas, transit, ordered = v["overseas"], v["transit"], v["ordered"]
    stock = [available, v["effective"], inbound, local, overseas, transit, ordered]
    sales, avg, risk, sync = v["sales"], v["avg"], v["risk"], v["sync"]
    issues, trusted, excluded = v["issues"], v["trusted"], v["excluded"]

    def show(v):
        return "待核" if v is None else str(v)

    # 不完整时仅保留来源数量，不用 FBA 覆盖缺口顶替领星建议。
    directions, actions = [], []
    for direction in v["directions"]:
        label, q, day = direction["label"], direction["quantity"], direction["date"]
        if not trusted:
            directions.append("待核")
        elif excluded:
            directions.append("无需补货")
        else:
            directions.append(f"{q} 件" + (f" · {day}" if day else ""))
            if q:
                actions.append(f"建议{label} {q} 件（{day}）")
    supply.append([sku, scope, *map(show, stock), show(sales), show(avg), sync or "待核"])
    advice.append([sku, scope, *directions, "，".join(issues) or "—", sync or "待核"])
    if issues or actions:
        title = "，".join(actions) or issues[0]
        why = issues if actions else issues[1:]
        if not actions and trusted and not excluded:
            why = [*why, "领星本期建议量均为 0 件"]
        items.append(m.item(m.key_of("lx-restock", basic["hash_id"]), f"{sku} · {title}",
                            group=scope, level="high" if risk or available == 0 else "mid" if actions else "low",
                            sort=1 if actions else 0,
                            why="，".join(why), facts=[("FBA 可售", show(available)), ("FBA 在途", show(inbound)),
                            ("本地仓可用", show(local)), ("海外仓可用", show(overseas)),
                            ("海外仓在途", show(transit)), ("采购待交付", show(ordered)),
                            ("预测日均", show(avg)), ("领星更新", sync or "待核")]))
    return bool(actions), not trusted


async def restock(ctx) -> Dict[str, Any]:
    """采购和发货建议只读领星主行，不从 FBA 缺口或多个仓库的数量反推。"""
    from app.services import lingxing_service as gw

    _need_lingxing()
    try:
        rows = await _restock_rows(ctx)
    except (gw.LingXingError, ValueError) as exc:
        raise m.EngineError("领星补货列表读取失败，已暂停建议", fix="请检查领星连接和补货列表读取权限") from exc
    if not rows:
        return m.report("nodata", "领星没有返回补货记录", fix=_FIX_STORE)
    items, supply, advice = [], [], []
    suggested = pending = 0
    for sku, scope, row in rows:
        positive, uncertain = _restock_line(sku, scope, row, items, supply, advice)
        suggested += positive
        pending += uncertain
    headline = f"领星返回 {len(rows)} 条补货记录，{suggested} 条有采购或发货建议"
    if pending:
        headline += f"，{pending} 条待核"
    return m.report("act" if items else "ok", headline, items=items,
                    stats=[("补货记录", len(rows)), ("有建议", suggested), ("待核", pending)],
                    notes=["按领星当前补货设置读取，共享库存只看汇总行。各方向独立，建议日期不代表到货承诺。",
                           "FBA 补货有效量与当前可售量分列。海外仓包含不同仓型，采购待交付不再与仓库数量相加。"],
                    tables=[{"title": "领星建议量与建议日期", "columns": ["MSKU", "关联店铺",
                             *[d[0] for d in _DIRECTIONS], "风险与待核项", "领星更新"], "rows": advice},
                            {"title": "库存与预测依据（件）", "columns": ["MSKU", "关联店铺", "FBA 可售",
                             "FBA 补货有效量", "FBA 在途", "本地仓可用", "海外仓可用", "海外仓在途",
                             "采购待交付", "近 30 天销量", "预测日均", "领星更新"], "rows": supply}])


async def neg_candidates(ctx, sids: List[int]) -> Dict[str, Any]:
    """规则引擎跑指定店铺，返回 {negs, errors, harvest}。"""
    from app.services import lingxing_optimizer as opt
    negs, harvest, errors = [], [], []
    for n, sid in enumerate(sids, 1):
        ctx.progress(f"分析店铺 {n}/{len(sids)}")
        t0 = time.time()

        def prog(phase: str, a: int, b: int, n: int = n) -> None:
            ctx.progress(f"店铺 {n}/{len(sids)}：{phase} {a}/{b}")
        try:
            res = await opt.run_store(int(sid), progress=prog)
        except Exception as exc:  # noqa: BLE001 —— 一家店失败不影响别家
            errors.append(f"店铺 {sid}：{exc}")
            continue
        if res.get("gaps"):
            errors.append(f"店铺 {sid}：{'。'.join(res['gaps'])}")
        for c in res.get("candidates") or []:
            (negs if c.get("lever") == "否词" and c.get("payload") else harvest if c.get("lever") == "收割" else []).append(c)
        ctx.progress(f"店铺 {n}/{len(sids)} 用时 {time.time() - t0:.0f} 秒")
    return {"negs": negs, "harvest": harvest, "errors": errors}


async def ad_sids() -> Dict[int, str]:
    """开了广告的店：sid → 店名。"""
    from app.services import ads_board_service as ads
    usable, _ = await ads._stores(None)
    return {sid: str(v.get("name") or sid) for sid, v in usable.items()}
