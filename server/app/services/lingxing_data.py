"""领星 read-data layer: a config-driven dataset registry + local cache.

The 浏览/分析 panels are driven by :data:`READ_DATASETS` — each entry maps a
friendly dataset key to a real OpenAPI read route, its parameter schema (for the
UI form), and the columns worth showing. Fetches go through the gateway
(:func:`lingxing_service.call_openapi_read`, so master-switch + rate-limit +
audit all apply) and are cached in ``lingxing_cache`` to respect the API rate
limit and make repeat views instant.

Adding a dataset = one registry entry; no panel code changes.
"""
from __future__ import annotations

import hashlib
import logging
import json
import math
import sqlite3
from contextlib import closing, contextmanager, nullcontext
from datetime import date, datetime, timedelta, timezone
from functools import partial
from typing import Any, Dict, List, Optional

from app.core import marketplaces as _mkt
from app.services import lingxing_service as _gw

logger = logging.getLogger("seller_os.services.lingxing_data")

# Default cache freshness (seconds). Panels can force-refresh.
_DEFAULT_TTL_S = 1800


def _col(key: str, label: str) -> Dict[str, str]:
    return {"key": key, "label": label}


def _promo_dataset(key: str, label: str, route: str, *,
                   extra_columns: List[Dict[str, str]],
                   hint: str = "") -> Dict[str, Any]:
    """四个促销活动列表接口共用的规格（形状完全一致，只有返回字段不同）。

    窗口默认「过去 30 天 ~ 未来 60 天」：倒计时要看的是**还没结束**的活动，
    但已经开始的活动其 start_date 在过去，所以窗口必须两头都留。
    领星限制单次查询跨度 ≤90 天，30+60=90 正好贴着上限。
    """
    return {
        "label": f"促销·{label}", "group": "促销", "route": route, "method": "POST",
        "params": [
            {"name": "start_date", "type": "date", "default": "-30d", "label": "活动起(≤90天跨度)"},
            {"name": "end_date", "type": "date", "default": "+60d", "label": "活动止"},
            {"name": "sids", "type": "sids", "label": "店铺SID(逗号分隔,可空=全部)"},
            {"name": "length", "type": "int", "default": 200}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("promotion_id", "活动ID"), _col("name", "名称"),
                    _col("origin_status", "平台状态"),
                    _col("promotion_start_time", "开始"), _col("promotion_end_time", "结束"),
                    *extra_columns,
                    _col("sales_amount", "销售额"), _col("sales_volume", "销量"),
                    _col("last_sync_time", "最后同步")],
        "hint": hint,
        "promo_kind": key,
    }


# dataset key -> spec. ``params`` types: string|int|date|sids/ints (csv→list[int]).
# ``date`` defaults accept relative tokens like "-1d"/"-7d" resolved at call time.
READ_DATASETS: Dict[str, Dict[str, Any]] = {
    "sellers": {
        "label": "店铺列表", "group": "基础", "route": "/erp/sc/data/seller/lists",
        "method": "GET", "params": [], "row_key": "sid",
        "columns": [_col("sid", "SID"), _col("name", "店铺"), _col("marketplace", "站点"),
                    _col("country", "国家"), _col("seller_id", "SellerID"), _col("region", "区域")],
        "hint": "所有可访问店铺；其它数据集的 sid 来自这里。",
    },
    "fba_stock": {
        "label": "FBA 库存", "group": "库存", "route": "/erp/sc/routing/fba/fbaStock/fbaList",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "string", "label": "店铺SID(逗号分隔)"},
            {"name": "length", "type": "int", "default": 50, "label": "条数"},
            {"name": "offset", "type": "int", "default": 0, "label": "偏移"},
        ],
        "columns": [_col("msku", "MSKU"), _col("asin", "ASIN"), _col("product_name", "品名"),
                    _col("afn_fulfillable_quantity", "可售"), _col("total_fulfillable_quantity", "总可用"),
                    _col("afn_inbound_shipped_quantity", "在途"), _col("afn_unsellable_quantity", "不可售")],
    },
    "sp_campaigns": {
        "label": "SP 广告活动", "group": "广告", "route": "/pb/openapi/newad/spCampaigns",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "int", "label": "店铺SID"},
            {"name": "state", "type": "string", "label": "状态(enabled/paused/archived)"},
            {"name": "length", "type": "int", "default": 50}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("campaign_id", "活动ID"), _col("name", "活动名"), _col("state", "状态"),
                    _col("daily_budget", "日预算"), _col("targeting_type", "投放")],
        "hint": "广告活动的预算/状态 —— 也是后续受控写操作的前置数据。",
    },
    "sp_adgroups": {
        "label": "SP 广告组", "group": "广告", "route": "/pb/openapi/newad/spAdGroups",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "int", "label": "店铺SID"},
            {"name": "state", "type": "string", "label": "状态(enabled/paused/archived)"},
            {"name": "length", "type": "int", "default": 100}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("ad_group_id", "广告组ID"), _col("name", "名称"), _col("default_bid", "默认竞价"),
                    _col("state", "状态"), _col("campaign_id", "活动ID")],
        "hint": "广告组默认竞价 —— 调默认竞价(adgroup_bid)的目标ID与当前值看这里。",
    },
    "sp_keywords": {
        "label": "SP 关键词", "group": "广告", "route": "/pb/openapi/newad/spKeywords",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "int", "label": "店铺SID"},
            {"name": "state", "type": "string", "label": "状态(enabled/paused/archived)"},
            {"name": "length", "type": "int", "default": 100}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("keyword_id", "关键词ID"), _col("keyword_text", "词"), _col("match_type", "匹配"),
                    _col("bid", "竞价"), _col("state", "状态"), _col("campaign_id", "活动ID")],
        "hint": "关键词竞价 —— 调 bid(keyword_bid)的目标ID与当前竞价看这里。",
    },
    "sp_targets": {
        "label": "SP 定向", "group": "广告", "route": "/pb/openapi/newad/spTargets",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "int", "label": "店铺SID"},
            {"name": "state", "type": "string", "label": "状态(enabled/paused/archived)"},
            {"name": "length", "type": "int", "default": 100}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("target_id", "定向ID"), _col("bid", "竞价"), _col("state", "状态"),
                    _col("expression", "表达式"), _col("campaign_id", "活动ID")],
        "hint": "定向竞价 —— 调 bid(target_bid)的目标ID与当前竞价看这里。",
    },
    "sp_campaign_report": {
        "label": "SP 活动报表", "group": "广告", "route": "/pb/openapi/newad/spCampaignReports",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "int", "label": "店铺SID"},
            {"name": "report_date", "required": True, "type": "date", "default": "-1d", "label": "报表日期"},
            {"name": "length", "type": "int", "default": 50}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("campaign_id", "活动ID"), _col("impressions", "曝光"), _col("clicks", "点击"),
                    _col("cost", "花费"), _col("orders", "订单"), _col("sales", "销售额")],
    },
    "sp_product_ads": {
        "label": "SP 投放商品", "group": "广告", "route": "/pb/openapi/newad/spProductAds",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "int", "label": "店铺SID"},
            {"name": "state", "type": "string", "label": "状态"},
            {"name": "length", "type": "int", "default": 200}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("ad_id", "广告ID"), _col("asin", "ASIN"), _col("sku", "SKU"),
                    _col("campaign_id", "活动ID"), _col("ad_group_id", "广告组ID"), _col("state", "状态")],
        "hint": "活动投放的 ASIN —— 用于把活动映射到产品毛利(per-campaign 目标ACOS)。",
    },
    "sp_keyword_report": {
        "label": "SP 关键词报表", "group": "广告", "route": "/pb/openapi/newad/spKeywordReports",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "int", "label": "店铺SID"},
            {"name": "report_date", "required": True, "type": "date", "default": "-1d", "label": "报表日期"},
            {"name": "length", "type": "int", "default": 300}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("keyword_id", "关键词ID"), _col("keyword_text", "词"), _col("match_type", "匹配"),
                    _col("impressions", "曝光"), _col("clicks", "点击"), _col("cost", "花费"),
                    _col("orders", "订单"), _col("sales", "销售额")],
        "hint": "关键词级表现 —— 降/加 bid 的依据。",
    },
    "sp_target_report": {
        "label": "SP 定向报表", "group": "广告", "route": "/pb/openapi/newad/spTargetReports",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "int", "label": "店铺SID"},
            {"name": "report_date", "required": True, "type": "date", "default": "-1d", "label": "报表日期"},
            {"name": "length", "type": "int", "default": 300}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("target_id", "定向ID"), _col("targeting_expression", "表达式"),
                    _col("impressions", "曝光"), _col("clicks", "点击"), _col("cost", "花费"),
                    _col("orders", "订单"), _col("sales", "销售额")],
        "hint": "定向级表现 —— 定向 bid 的依据。",
    },
    "sp_search_term_report": {
        "label": "SP 搜索词报表", "group": "广告", "route": "/pb/openapi/newad/queryWordReports",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "int", "label": "店铺SID"},
            {"name": "report_date", "required": True, "type": "date", "default": "-1d", "label": "报表日期"},
            {"name": "length", "type": "int", "default": 300}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("query", "搜索词"), _col("target_text", "投放词"), _col("match_type", "匹配"),
                    _col("impressions", "曝光"), _col("clicks", "点击"), _col("cost", "花费"),
                    _col("orders", "订单"), _col("sales", "销售额"), _col("campaign_id", "活动ID")],
        "hint": "真实搜索词 —— 否词(高点击0单)与收割(≥3单)的依据。",
    },
    "asin_profit": {
        "label": "ASIN 利润", "group": "财务", "route": "/bd/profit/statistics/open/asin/list",
        "method": "POST",
        "params": [
            {"name": "sids", "type": "sids", "label": "店铺SID(逗号分隔,可空=全部)"},
            {"name": "startDate", "required": True, "type": "date", "default": "-7d", "label": "起始(≤7天跨度)"},
            {"name": "endDate", "required": True, "type": "date", "default": "-1d", "label": "结束"},
            {"name": "length", "type": "int", "default": 50}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("asin", "ASIN"), _col("storeName", "店铺"), _col("totalSalesAmount", "销售额"),
                    _col("totalAdsCost", "广告花费"), _col("grossProfit", "毛利"), _col("grossRate", "毛利率")],
    },
    # --- 统计 ----------------------------------------------------------------
    # 经营分析（BI）的数据来源。字段与限流按 apidoc.lingxing.com《查询产品表现》
    # 2026-11-29 核对：单次跨度 ≤92 天；唯一键 asin+sid；令牌桶容量 1，必须串行，
    # 单店请求之间间隔 ≥1 秒（多店 ≥10 秒）。BI 同步按「每店每天」调。
    "product_performance": {
        "label": "产品表现", "group": "统计", "route": "/bd/productPerformance/openApi/asinList",
        "method": "POST",
        "params": [
            {"name": "sid", "required": True, "type": "string", "label": "店铺SID（单店）"},
            {"name": "start_date", "required": True, "type": "date", "default": "-1d", "label": "开始（≤92天跨度）"},
            {"name": "end_date", "required": True, "type": "date", "default": "-1d", "label": "结束"},
            {"name": "summary_field", "type": "string", "default": "asin", "label": "汇总维度 asin/parent_asin/msku/sku"},
            {"name": "currency_code", "type": "string", "default": "CNY", "label": "折算币种 CNY/USD，空=原币"},
            {"name": "sort_field", "type": "string", "default": "volume"},
            {"name": "sort_type", "type": "string", "default": "desc"},
            {"name": "length", "type": "int", "default": 200}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("item_name", "标题"), _col("volume", "销量"), _col("order_items", "订单"),
                    _col("amount", "销售额"), _col("sessions_total", "Sessions"), _col("cvr", "CVR"),
                    _col("buy_box_percentage", "Buybox"), _col("spend", "广告花费"), _col("acos", "ACOS"),
                    _col("tacos", "TACoS"), _col("predict_gross_profit", "订单毛利"), _col("return_rate", "退款率")],
        "hint": "经营分析的数据源。每行一个 ASIN（同 ASIN 在不同店是不同行）。",
    },
    # --- 促销活动 ------------------------------------------------------------
    # 领星这块数据**不是 API 直连亚马逊拿的**，是「LINGXING助手」浏览器插件抓回
    # 去的（官方原话：需要登录助手保持后台在线）。所以每条记录都带 last_sync_time，
    # 上层必须把新鲜度如实显示出来 —— 插件掉线时倒计时会静静地停在旧值上，
    # 那比没有倒计时更危险。
    #
    # 四个接口形状完全一致（start_date/end_date/sids/offset/length，窗口 ≤90 天），
    # 差别只在返回字段，所以用一个工厂生成。
    "promo_coupon": _promo_dataset(
        "coupon", "优惠券", "/basicOpen/promotionalActivities/coupon/list",
        extra_columns=[_col("discount", "折扣"), _col("budget", "预算"), _col("cost", "已花"),
                       _col("draw_quantity", "领取"), _col("exchange_quantity", "兑换")],
        hint="优惠券活动：起止时间用于倒计时，budget/cost 用于预算耗尽预警。",
    ),
    "promo_seckill": _promo_dataset(
        "seckill", "秒杀(BD/LD)", "/basicOpen/promotionalActivities/secKill/list",
        extra_columns=[_col("promotion_type", "类型"), _col("product_quantity", "商品数"),
                       _col("seckill_fee", "秒杀费"), _col("sold_rate", "售出率"),
                       _col("page_view", "浏览量")],
        hint="秒杀：promotion_type 1=Best Deal 2=Lightning Deal。",
    ),
    "promo_manage": _promo_dataset(
        "manage", "管理促销", "/basicOpen/promotionalActivities/manage/list",
        extra_columns=[_col("promotion_type", "类型"), _col("product_quantity", "商品数")],
        hint="管理促销。注意路由里的 manage 是业务名词不是动词 —— 读写判定见 "
             "lingxing_openapi.classify_route 的注释。",
    ),
    "promo_vip_discount": _promo_dataset(
        "vip_discount", "会员/Prime 折扣", "/basicOpen/promotionalActivities/vipDiscount/list",
        extra_columns=[_col("customer_target", "面向人群"), _col("product_quantity", "商品数")],
        hint="Prime 专享折扣 / 会员折扣。",
    ),
    "promo_listing": {
        "label": "ASIN 维度促销", "group": "促销", "route": "/basicOpen/promotion/listingList",
        "method": "POST",
        "params": [
            {"name": "site_date", "required": True, "type": "date", "default": "0d", "label": "站点日期"},
            {"name": "start_time", "type": "date", "default": "-30d", "label": "活动起(≤90天跨度)"},
            {"name": "end_time", "type": "date", "default": "+60d", "label": "活动止"},
            {"name": "sids", "type": "sids", "label": "店铺SID(逗号分隔,可空=全部)"},
            {"name": "status", "type": "ints", "default": "0,1,2,3", "label": "促销状态(0其他 1进行中 2已过期 3未开始)"},
            {"name": "product_status", "type": "ints", "default": "1", "label": "商品状态(-1删除 0停售 1在售)"},
            {"name": "promotion_category", "type": "ints", "default": "1,2,3,4",
             "label": "促销类型(1券 2秒杀 3管理促销 4会员折扣)"},
            {"name": "length", "type": "int", "default": 200}, {"name": "offset", "type": "int", "default": 0},
        ],
        "columns": [_col("asin", "ASIN"), _col("item_name", "标题"), _col("seller_sku", "MSKU"),
                    _col("store_name", "店铺"), _col("sales_price", "优惠价"),
                    _col("afn_fulfillable_quantity", "FBA可售")],
        "hint": "**按 ASIN** 列促销窗口（promotion_list 里带每条促销的起止时间与类型）—— "
                "「哪个 ASIN 的券要结束了」只能从这里拿，活动列表接口不带 ASIN。",
    },
    # --- 广告·小时级 ----------------------------------------------------------
    # 亚马逊后台看小时数据很难受，这是驾驶舱「比后台好用」的底牌之一。
    # 代价：一次调用只能取**一个活动**一天的 24 个点，撞限流很快 ——
    # 只能后台同步进缓存，绝不能让页面直连。
    "sp_campaign_hour": {
        "label": "SP 活动小时数据", "group": "广告", "route": "/pb/openapi/newad/spCampaignHourData",
        "method": "POST",
        "params": [
            {"name": "report_date", "required": True, "type": "date", "default": "0d", "label": "报表日期(近60天)"},
            {"name": "campaign_id", "required": True, "type": "int", "label": "广告活动ID"},
        ],
        "columns": [_col("hour", "小时"), _col("impressions", "曝光"), _col("clicks", "点击"),
                    _col("cost", "花费"), _col("orders", "订单"), _col("sales", "销售额"),
                    _col("acos", "ACOS"), _col("cpc", "CPC")],
        "hint": "单个活动当天 24 小时的曲线。按活动逐个取，注意限流。",
    },
}


def catalog() -> List[Dict[str, Any]]:
    """Registry view for the UI (key/label/group/params/columns/hint)."""
    out = []
    for key, d in READ_DATASETS.items():
        params = d.get("params", [])
        # 浏览页按当前结果导出 CSV。活动日报一次返回整日，不提供单页参数。
        if key == "sp_campaign_report":
            params = [p for p in params if p["name"] not in ("length", "offset")]
        out.append({
            "key": key, "label": d["label"], "group": d.get("group", ""),
            "params": params, "columns": d.get("columns", []),
            "hint": d.get("hint", ""), "method": d["method"],
        })
    return out


def _resolve_date(token: Any, today: Optional[date] = None) -> Any:
    """Resolve relative date tokens like '-1d'/'-7d'/'0d' to YYYY-MM-DD."""
    if not isinstance(token, str) or not token:
        return token
    t = token.strip()
    if t.endswith("d") and (t[:-1].lstrip("+-").isdigit()):
        days = int(t[:-1].lstrip("+"))
        if t.startswith("-"):
            days = -abs(days)
        try:
            return ((today or datetime.now(timezone.utc).date()) + timedelta(days=days)).isoformat()
        except OverflowError as exc:
            raise ValueError("报表日期超出范围") from exc
    return token


def _coerce(spec_params: List[Dict[str, Any]], given: Dict[str, Any]) -> Dict[str, Any]:
    """Validate + coerce user params against the dataset schema; fill defaults."""
    out: Dict[str, Any] = {}
    for p in spec_params:
        name, typ = p["name"], p.get("type", "string")
        val = given.get(name, p.get("default"))
        if typ == "date":
            val = _resolve_date(val)
        if val in (None, ""):
            if p.get("required"):
                raise ValueError(f"缺少必填参数: {name}（{p.get('label', name)}）")
            continue
        if typ == "int":
            try:
                val = int(val)
            except (TypeError, ValueError):
                raise ValueError(f"参数 {name} 需为整数")
        elif typ in ("sids", "ints"):
            if isinstance(val, str):
                val = [int(x) for x in val.replace("，", ",").split(",") if x.strip().isdigit()]
            elif isinstance(val, list):
                val = [int(x) for x in val]
        out[name] = val
    return out


def _params_hash(dataset: str, params: Dict[str, Any]) -> str:
    raw = dataset + "|" + json.dumps(params, sort_keys=True, ensure_ascii=False, default=str)
    # 多个领星账号时，同一组参数（比如不带 sid 的店铺列表）的结果取决于启用了哪些账号 ——
    # 把账号集合算进缓存键，加 / 停用账号后不会读到旧的合并结果。只有主账号时哈希和以前一样。
    from app.services import store_accounts as _accts
    if _accts.is_multi():
        raw += "|accts=" + ",".join(a.id for a in _accts.active())
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def seller_binding() -> Optional[str]:
    """个人目录只绑定当前工作区的领星连接。主机配置还受环境变量影响，保留原校验。"""
    from app.core import hub_settings, security

    uid = security.workspace_id()
    if uid is None:
        return None
    # 个人设置按字段原样保留未改的密文。重新启用或轮换再改回时会生成新的密文，
    # 因此同一 AppID 也不能复用上次连接的核验结果。缓存只保存摘要。
    stored = hub_settings._read_stored(strict=True)
    keys = ("lingxing_enabled", "lingxing_openapi_host", "lingxing_openapi_appid",
            "lingxing_openapi_secret", "lingxing_accounts")
    raw = json.dumps([uid, {k: stored.get(k) for k in keys}], sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def invalidate(dataset: str) -> int:
    """删掉一个数据集的全部缓存（加 / 删领星账号后店铺清单要立刻重拉）。返回删掉的行数。"""
    try:
        conn = _gw.connect()
        try:
            cur = conn.execute("DELETE FROM lingxing_cache WHERE dataset=?", (dataset,))
            conn.commit()
            return cur.rowcount or 0
        finally:
            conn.close()
    except Exception:
        logger.debug("invalidate(%s) 失败（旁路，已忽略）", dataset, exc_info=True)
        return 0


@contextmanager
def campaign_cache_reader(enabled: bool):
    """单店历史窗口共用读连接，不保留事务或结果。写入仍按原批次独立提交。"""
    if not enabled:
        yield None
        return
    try:
        with closing(_gw.connect()) as reader:
            reader.execute("PRAGMA query_only=ON")
            yield reader
    except sqlite3.Error as exc:
        raise _gw.LingXingError("广告日报缓存暂时无法读取") from exc


def _cache_get(dataset: str, ph: str, ttl: int,
               reader: Optional[sqlite3.Connection] = None) -> Optional[Dict[str, Any]]:
    try:
        with nullcontext(reader) if reader is not None else closing(_gw.connect()) as conn:
            row = conn.execute(
                "SELECT payload_json, synced_at FROM lingxing_cache WHERE dataset=? AND params_hash=?",
                (dataset, ph)).fetchone()
    except Exception:
        if reader is not None:
            # 读连接故障不能当成大量缓存缺失，避免对领星发起整期重取。
            raise
        return None
    if not row:
        return None
    payload_json, synced_at = row
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(synced_at)).total_seconds()
    except Exception:
        age = ttl + 1
    if age > ttl:
        return None
    try:
        return {"payload": json.loads(payload_json), "synced_at": synced_at}
    except Exception:
        return None


def _cache_put(dataset: str, ph: str, params: Dict[str, Any], payload: Any) -> str:
    ts = datetime.now(timezone.utc).isoformat()
    try:
        conn = _gw.connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO lingxing_cache "
                "(dataset, params_hash, params_json, payload_json, synced_at) VALUES (?,?,?,?,?)",
                (dataset, ph, json.dumps(params, ensure_ascii=False, default=str),
                 json.dumps(payload, ensure_ascii=False, default=str), ts))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        if _gw.scheduled_read_check.get() is not None:
            raise RuntimeError("后台同步写入个人缓存失败") from None
        logger.debug("_gw.connect 失败（旁路，已忽略）", exc_info=True)
    return ts


def _extract_rows(payload: Any) -> Any:
    """Best-effort pull of the row list from a LingXing response envelope."""
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for k in ("list", "records", "rows", "items"):
                if isinstance(data.get(k), list):
                    return data[k]
            return data
        return data
    return payload


def latest_cached(dataset: str, match: Optional[Any] = None) -> Optional[Dict[str, Any]]:
    """这个数据集**最近一次**成功拉到的缓存，不看 TTL。

    给「连不上领星时也要有东西看」用：凭证失效期间，利润 / 库存页显示最后一次的
    真实数据并标明日期，比一片空白有用得多 —— 但调用方**必须**把 synced_at 和
    失败原因一起显示出来，不能让旧数据冒充新数据。

    ``match(params) -> bool`` 用来挑参数：带相对日期的数据集（利润是「过去 7 天」）
    每天的参数哈希都不同，只能按参数内容挑，不能按哈希查。
    返回 ``{rows, synced_at, params}`` 或 None。
    """
    try:
        conn = _gw.connect()
        try:
            cur = conn.execute(
                "SELECT params_json, payload_json, synced_at FROM lingxing_cache "
                "WHERE dataset=? ORDER BY synced_at DESC LIMIT 500", (dataset,))
            rows = cur.fetchall()
        finally:
            conn.close()
    except Exception:
        logger.debug("latest_cached(%s) 读缓存失败", dataset, exc_info=True)
        return None
    for params_json, payload_json, synced_at in rows:
        try:
            params = json.loads(params_json or "{}")
            if match is not None and not match(params):
                continue
            payload = json.loads(payload_json)
        except Exception:
            continue
        return {"rows": _extract_rows(payload), "synced_at": synced_at, "params": params}
    return None


class CacheMiss(Exception):
    """只读预览缺少完整缓存，交给正式查询取数。"""


async def fetch_dataset(dataset: str, params: Optional[Dict[str, Any]] = None, *,
                        force: bool = False, ttl: Optional[int] = None,
                        caller: str = "panel", cache_only: bool = False) -> Dict[str, Any]:
    """Resolve params → serve fresh cache or call the gateway → cache → return.

    Returns ``{dataset, rows, count, synced_at, cached, params}``.
    """
    spec = READ_DATASETS.get(dataset)
    if not spec:
        raise ValueError(f"未知数据集: {dataset}")
    resolved = _coerce(spec.get("params", []), params or {})
    ph = _params_hash(dataset, resolved)
    ttl = _DEFAULT_TTL_S if ttl is None else ttl

    if not force:
        hit = _cache_get(dataset, ph, ttl)
        if hit is not None:
            rows = _extract_rows(hit["payload"])
            return {"dataset": dataset, "rows": rows,
                    "count": len(rows) if isinstance(rows, list) else None,
                    "synced_at": hit["synced_at"], "cached": True, "params": resolved}

    if cache_only:
        raise CacheMiss
    binding = seller_binding() if dataset == "sellers" else None
    payload = await _gw.call_openapi_read(spec["route"], resolved,
                                          method=spec["method"], caller=caller)
    if binding is not None:
        if binding != seller_binding():
            raise ValueError("核验期间领星连接已变化，请重新核验店铺目录")
        if isinstance(payload, dict):
            payload = {**payload, "_seller_binding": binding}
    rows = _extract_rows(payload)
    if _gw.scheduled_read_check.get() is not None and dataset.startswith("promo_"):
        selected = {str(sid) for sid in resolved.get("sids", [])}
        if (not selected or not isinstance(payload, dict) or payload.get("code", 0) not in (0, "0")
                or payload.get("_account_errors") or (rows is not None and not isinstance(rows, list))
                or any(not isinstance(row, dict) or str(row.get("sid")) not in selected for row in rows or [])):
            raise ValueError("促销返回的店铺范围异常")
    synced_at = _cache_put(dataset, ph, resolved, payload)
    return {"dataset": dataset, "rows": rows,
            "count": len(rows) if isinstance(rows, list) else None,
            "synced_at": synced_at, "cached": False, "params": resolved}


# 完整日报独立缓存。显式单页请求仍使用 fetch_dataset。
_SP_PAGE = 300

# 仅用于看板整批读取，不向单页浏览或 SP 投放操作注册额外入口。
_BOARD_ROUTES = {
    "sb_campaign_report": "/pb/openapi/newad/hsaCampaignReports",
    "sd_campaign_report": "/pb/openapi/newad/sdCampaignReports",
    "sb_campaigns": "/pb/openapi/newad/hsaCampaigns",
    "sd_campaigns": "/pb/openapi/newad/sdCampaigns",
}


def _check_sp_rows(rows: Any, scope: dict, seen: set, profile: Optional[str], dataset: str) -> Optional[str]:
    """在同一店铺、日期内按广告账号和活动核对，重复行不能用来凑足总数。"""
    if not isinstance(rows, list):
        raise ValueError("日报明细格式异常")
    daily = "report_date" in scope
    for row in rows:
        if not isinstance(row, dict) or (daily and row.get("report_date") != scope["report_date"]):
            raise ValueError("日报业务日不符")
        for field in ("sid", "marketplace_id", "currency"):
            if field in row and str(row[field]) != str(scope[field]):
                raise ValueError("日报范围不符")
        pid, cid = str(row.get("profile_id")), str(row.get("campaign_id"))
        if not all(x.isascii() and x.isdecimal() and not x.startswith("0") for x in (pid, cid)):
            raise ValueError("缺少有效的广告账号或活动编号")
        if profile and profile != pid:
            raise ValueError("广告账号发生变化")
        profile = pid
        identity = (pid, cid)
        if dataset in ("sp_keyword_report", "sp_search_term_report", "sp_keywords"):
            group = str(row.get("ad_group_id"))
            tid = str(row.get("target_id" if dataset == "sp_search_term_report" else "keyword_id"))
            if not all(x.isascii() and x.isdecimal() and not x.startswith("0") for x in (group, tid)):
                raise ValueError("广告组或投放编号缺失")
            identity += (group, tid)
            if dataset == "sp_search_term_report":
                query = row.get("query")
                if not isinstance(query, str) or not query.strip():
                    raise ValueError("搜索词缺失")
                identity += (query.strip(),)
        if dataset in ("sp_product_ads", "sp_target_report"):
            field = "ad_id" if dataset == "sp_product_ads" else "target_id"
            group, obj = str(row.get("ad_group_id")), str(row.get(field))
            if not all(v.isascii() and v.isdecimal() and not v.startswith("0") for v in (group, obj)):
                raise ValueError("投放商品或定向编号缺失")
            identity = (pid, obj)
        if dataset in ("sp_adgroups", "sp_targets", "sp_negative_keywords"):
            group = str(row.get("ad_group_id") or "")
            if dataset == "sp_negative_keywords" and group in ("", "0"):
                group = "0"  # 活动级否词
            elif not group.isascii() or not group.isdecimal() or group.startswith("0"):
                raise ValueError("广告组编号不明确")
            identity += (group,)
            if dataset != "sp_adgroups":
                tid = str(row.get("target_id"))
                if not tid.isascii() or not tid.isdecimal() or tid.startswith("0"):
                    raise ValueError("投放编号缺失")
                identity += (tid,)
        if identity in seen:
            raise ValueError("日报活动重复" if dataset.endswith("_campaign_report") else "广告明细重复")
        seen.add(identity)
        if not daily:
            continue
        if row.get("attribution_complete", True) not in (True, 1, "1"):
            raise ValueError("归因尚未结束")
        for name in ("cost", "sales", "clicks", "orders", "impressions"):
            value = row.get(name)
            if type(value) not in (float, int, str):
                raise ValueError("缺少日报指标")
            try:
                number = float(value)
            except (ValueError, OverflowError):
                raise ValueError("日报指标异常") from None
            if not math.isfinite(number) or (name not in ("cost", "sales") and
                                              (number < 0 or not number.is_integer())):
                raise ValueError("日报指标异常")
    return profile


async def campaign_day(store: dict, day: str, *, ttl: int, force: bool,
                       caller: str = "ads_board", ad_type: str = "sp",
                       cache_only: bool = False, since: Optional[datetime] = None,
                       reader: Optional[sqlite3.Connection] = None) -> dict:
    return await sp_batch(store, f"{ad_type}_campaign_report", day, ttl=ttl, force=force, caller=caller,
                          cache_only=cache_only, since=since, reader=reader)


async def sp_batch(store: dict, dataset: str, day: Optional[str], *, ttl: int,
                   force: bool, caller: str, cache_only: bool = False, since: Optional[datetime] = None,
                   reader: Optional[sqlite3.Connection] = None) -> dict:
    """整批核对广告数据。各报表、配置与单页浏览缓存分开，缺页不返回部分结果。"""
    if dataset in ("sp_keywords", "sp_campaigns", "sp_adgroups", "sp_targets", "sp_negative_keywords", "sp_product_ads",
                   "sb_campaigns", "sd_campaigns"):
        if day is not None:
            raise ValueError("广告配置不按日报读取")
    elif dataset not in ("sp_campaign_report", "sp_search_term_report", "sp_keyword_report", "sp_target_report",
                         "sb_campaign_report", "sd_campaign_report") or not day:
        raise ValueError("请指定有效的广告日报和日期")
    cache_key, failure_key = dataset + ".complete", dataset + ".failed"
    from app.services import store_accounts

    scope = {k: store[k] for k in ("sid", "erp_account", "seller_id", "marketplace_id", "currency")}
    if day is not None:
        scope["report_date"] = day
    if dataset in ("sp_search_term_report", "sp_negative_keywords"):
        scope["target_type"] = "keyword"  # 保持原接口默认的关键词投放范围。
    sid = scope["sid"]
    account_index, _ = store_accounts.split_sid(sid)
    # 否词查重仅供工单核验，沿用 v2 的整批读取，不增加浏览入口。
    if dataset == "sp_negative_keywords":
        spec = {"route": "/pb/openapi/newad/spNegativeTargetsOrKeywords", "method": "POST"}
    elif dataset in _BOARD_ROUTES:
        spec = {"route": _BOARD_ROUTES[dataset], "method": "POST"}
    else:
        spec = READ_DATASETS[dataset]
    key = _params_hash(cache_key, scope)
    prior = None
    rows: List[Dict[str, Any]] = []
    seen: set = set()
    total = None
    pages = 0
    profile = None
    cursor = None
    cursors: set = set()

    def check_scope() -> None:
        account = store_accounts.by_index(account_index)
        if (not account or not account.enabled or account.id != scope["erp_account"]
                or not scope["currency"] or not scope["marketplace_id"]):
            raise ValueError("无法确认日报所属的账号或站点")

    try:
        check_scope()
        read = partial(_cache_get, reader=reader) if reader is not None else _cache_get
        old = read(cache_key, key, 365 * 86400)
        if old:
            try:
                saved = old["payload"]
                if (type(saved["total"]) is int and saved["total"] == len(saved["rows"])
                        and saved["scope"] == scope):
                    _check_sp_rows(saved["rows"], scope, set(), None, dataset)
                    ts = datetime.fromisoformat(old["synced_at"])
                    age = (datetime.now(timezone.utc) - ts).total_seconds()
                    if age >= 0:
                        prior = {**saved, "synced_at": old["synced_at"]}
                        # 分段核对只接受本轮取回的整批，长窗口中途跨过普通 TTL 也不重拉。
                        fresh = ts >= since if since is not None else age <= ttl
                        if not force and (cache_only or fresh):
                            # 同一份缓存一旦刷新失败，只作历史参考。新批次不会命中旧标记。
                            failed = read(failure_key, key, 365 * 86400 if cache_only or since else ttl)
                            failed_last = failed and failed["payload"] == old["synced_at"]
                            if cache_only:
                                return {**prior, "complete": True, "cached": True, "stale": bool(failed_last or not fresh)}
                            if failed_last and caller != "cockpit_sync":
                                return {"complete": False, "rows": [], "pages": 0, "total": None,
                                        "received": 0, "reason": "上次刷新失败", "prior": prior}
                            if not failed_last:
                                return {**prior, "complete": True, "cached": True}
            except (KeyError, ValueError, TypeError, OverflowError):
                pass  # 损坏的缓存不能作完整性证明
        if cache_only:
            raise CacheMiss
        while True:
            if pages >= 100:
                raise ValueError("日报超过单日请求上限")
            params = {"sid": sid, "length": _SP_PAGE}
            for k in ("report_date", "target_type"):
                if k in scope:
                    params[k] = scope[k]
            if cursor is None:
                params["offset"] = 0
            else:
                params["next_token"] = cursor
            pages += 1
            body = await _gw.call_openapi_read(spec["route"], params, method=spec["method"],
                                               caller=caller, cursor_v2=True)
            check_scope()
            if (not isinstance(body, dict) or str(body.get("code")) not in ("0", "200")
                    or body.get("success") is False or body.get("_account_errors") or body.get("error_details")):
                raise ValueError("广告数据返回异常")
            count = body.get("total")
            if type(count) is not int or count < 0 or (total is not None and count != total):
                raise ValueError("日报总数缺失或变化")
            total = count
            page = body.get("data")
            profile = _check_sp_rows(page, scope, seen, profile, dataset)
            if len(page) > _SP_PAGE or len(rows) + len(page) > total:
                raise ValueError("日报超过声明行数")
            if not page and len(rows) < total:
                raise ValueError("未取完就返回空页")
            rows.extend(page)
            # 领星 v2 末页仍会返回游标。核齐唯一活动数即停，不能多请求一页。
            if len(rows) == total:
                break
            cursor = body.get("next_token")
            if not isinstance(cursor, str) or not cursor.strip():
                raise ValueError("日报未取完且缺少有效游标")
            if cursor in cursors:
                raise ValueError("日报续页游标重复")
            cursors.add(cursor)
        if prior and prior["rows"] and profile and str(prior["rows"][0]["profile_id"]) != profile:
            raise ValueError("广告账号与历史批次不符")
        if dataset in ("sb_campaigns", "sd_campaigns"):
            # 看板仅展示名称和状态，避免在缓存保留品牌创意和落地页等大字段。
            fields = ("profile_id", "campaign_id", "name", "state", "serving_status")
            rows = [{k: row.get(k) for k in fields} for row in rows]
        batch = {"scope": scope, "rows": rows, "pages": pages, "total": total}
        ts = _cache_put(cache_key, key, scope, batch)
        if caller == "cockpit_sync":
            saved = read(cache_key, key, ttl)
            if not saved or not ts or saved["synced_at"] < ts:
                raise ValueError("广告数据未能写入缓存")
        return {**batch, "synced_at": ts, "complete": True, "cached": False}
    except (_gw.LingXingError, TimeoutError, ValueError) as exc:
        if prior:
            _cache_put(failure_key, key, scope, prior["synced_at"])
        limited = isinstance(exc, _gw.LingXingError) and any(
            x in str(exc).lower() for x in ("429", "限流", "频率", "too many requests", "rate limit"))
        reason = "日报请求失败" if isinstance(exc, (_gw.LingXingError, TimeoutError)) else str(exc)
        return {"complete": False, "rows": [], "pages": pages, "total": total,
                "received": len(rows), "reason": "日报请求受限" if limited else reason,
                "limited": limited, "prior": prior}


async def ad_config(store: dict, dataset: str, caller: str, *, force: bool = True,
                    cache_only: bool = False, since: Optional[datetime] = None) -> dict:
    ttl = 1800 if cache_only or caller == "cockpit_sync" else 300
    batch = await sp_batch(store, dataset, None, ttl=ttl, force=force, caller=caller,
                           cache_only=cache_only, since=since)
    if not batch["complete"]:
        raise _gw.LingXingError(batch["reason"])
    field = {"sp_keywords": "keyword_id", "sp_campaigns": "campaign_id", "sp_product_ads": "ad_id",
             "sb_campaigns": "campaign_id", "sd_campaigns": "campaign_id",
             "sp_adgroups": "ad_group_id", "sp_targets": "target_id",
             "sp_negative_keywords": "target_id"}[dataset]
    result = {}
    for row in batch["rows"]:
        key = str(row[field])
        if key in result:
            raise _gw.LingXingError("当前广告对象归属冲突")
        # 过期活动配置仍可提供名称，不能用旧预算发起调整。
        result[key] = {**row, "daily_budget": None} if batch.get("stale") else row
    return result


async def campaign_stores(sids: Optional[List[int]], *, caller: str, force: bool = False,
                          cache_only: bool = False) -> tuple:
    """返回 (可投广告的店铺, 被跳过的店铺及原因)。"""
    if cache_only:
        sellers = await fetch_dataset("sellers", {}, caller=caller, cache_only=True, ttl=86400)
    else:
        sellers = await fetch_dataset("sellers", {}, caller=caller, force=force)
    usable: Dict[int, Dict[str, Any]] = {}
    skipped: List[Dict[str, Any]] = []
    for row in (sellers.get("rows") or []):
        meta = _mkt.store_meta(row)
        sid = meta["sid"]
        if not isinstance(sid, int):
            continue
        if sids and sid not in sids:
            continue
        if sid in usable or any(s["sid"] == sid for s in skipped):
            raise _gw.LingXingError(f"店铺 {sid} 在目录中重复，无法确认广告归属")
        if not meta["has_ads"]:
            # 实测：这类店查广告报表回 code=102，不是我们的 bug，是没开广告。
            skipped.append({"sid": sid, "name": meta["name"], "reason": "该店未开通广告"})
            continue
        usable[sid] = meta
    if sids and set(sids).difference(usable, (x["sid"] for x in skipped)):
        raise _gw.LingXingError("所选店铺不在当前目录中，请重新选择")
    return usable, skipped


def campaign_ttl(age_days: int) -> int:
    """今天、近三日和较早的日报按不同频率刷新。"""
    if age_days <= 0:
        return 300
    return 6 * 3600 if age_days <= 3 else 7 * 86400


async def campaign_store(sid: int, *, caller: str) -> dict:
    stores, _ = await campaign_stores([sid], caller=caller)
    if sid not in stores:
        raise _gw.LingXingError(f"店铺 {sid} 未开通广告")
    return stores[sid]


def campaign_today(store: dict, now: datetime) -> date:
    return now.astimezone(_mkt.tzinfo(store["marketplace_id"], country=store["country"])).date()


async def _require_day(store: dict, day: str, age: int, caller: str, force: bool = False) -> dict:
    result = await campaign_day(store, day, ttl=campaign_ttl(age), force=force, caller=caller)
    if not result["complete"]:
        raise _gw.LingXingError(f"店铺 {store['sid']} {day} 活动日报不完整，{result['reason']}")
    return result


async def campaign_window(store: dict, today: date, ages: range, *, caller: str):
    """逐日返回核齐的日报。不能表达部分结果的入口遇缺口即停止，禁止跨账号合计。"""
    profile = None
    for age in ages:
        day = (today - timedelta(days=age)).isoformat()
        rows = (await _require_day(store, day, age, caller))["rows"]
        if rows:
            pid = str(rows[0]["profile_id"])
            if profile and profile != pid:
                raise _gw.LingXingError(f"店铺 {store['sid']} {day} 跨日广告账号不一致")
            profile = pid
        yield day, rows


async def campaign_export(params: dict, *, force: bool) -> dict:
    """浏览和 CSV 共用同一份结果，保留 read 接口原有的响应字段。"""
    spec = READ_DATASETS["sp_campaign_report"]
    values = _coerce(spec["params"], params)
    sid = values["sid"]
    store = await campaign_store(sid, caller="panel")
    today = campaign_today(store, datetime.now(timezone.utc))
    selected = date.fromisoformat(str(_resolve_date(params.get("report_date", "-1d"), today)))
    day = selected.isoformat()
    age = (today - selected).days
    result = await _require_day(store, day, age, "panel", force)
    return {"dataset": "sp_campaign_report", "rows": result["rows"], "count": result["total"],
            "synced_at": result["synced_at"], "cached": result["cached"],
            "params": {"sid": sid, "report_date": day}}
