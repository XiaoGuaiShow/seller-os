"""驾驶舱·广告看板 —— 比亚马逊后台好用的地方，全在"把数字翻译成该不该动手"。

后台给的是 ACOS 是多少；运营真正要判断的是**这个 ACOS 好不好、要不要动、动多少**。
所以这个看板做四件后台不做的事：

1. 目标与归因等待期和优化器一致。展示全期事实，预算按钮另核对等待期外的数据。
2. **今日预算消耗进度**：今天已花 / 日预算。后台要点进每个活动才看得到，
   而"下午三点就烧完预算"恰恰是最该当天处理的事。
3. **异常自动标注**，每条异常直接带一个**可执行的调整意图**（op_type + 目标 +
   建议值），界面上就是一个按钮。
4. **跨店铺一屏**：后台要一个个 profile 切。

三条实测得来的现实，写在代码里免得再踩
------------------------------------
* ``has_ads_setting = 0`` 的店铺（本机 TR / PL）调广告报表会回
  ``code=102 参数不合法``。按标志位跳过，并在 ``skipped`` 里说明原因 ——
  给用户看一排红色报错是最差的做法。
* 小时数据 ``spCampaignHourData`` **一次只能取一个活动一天**。11 个店 × 几十个
  活动 = 几百次调用，撞限流。所以它不在 board() 里，是单独按需取的接口，
  且调用数有上限。
* 按站点业务日区分今天、近期和历史的缓存时间。历史也可能回填，不能混用不同批次的分页。
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from app.core import hub_settings as _hs
from app.services import lingxing_data as _data
from app.services import lingxing_advice as advice
from app.services import lingxing_service as _gw
from app.services.lingxing_data import CacheMiss

logger = logging.getLogger("seller_os.services.ads_board")

_PAST_TTL_S = _data.campaign_ttl(4)
_TODAY_TTL_S = _data.campaign_ttl(0)
#: 小时数据单次最多拉多少个活动（保护限流）。
MAX_HOURLY_CAMPAIGNS = 12
DEFAULT_CURRENCY = "USD"
DEFAULT_AD_TYPE = "all"
AD_TYPES = ("sp", "sb", "sd")
BOARD_MAX_DAYS = 30
CampaignKey = tuple[int, str, str]


class BoardWarming(Exception):
    """本次已缓存完整日报，网页可在下一次请求中继续读取。"""


def board_ttl(age: int) -> int:
    """按店铺业务日分层。巡检和搜索词等仍使用各自的读取策略。"""
    if age <= 1:
        return 30 * 60
    if age <= 7:
        return 2 * 3600
    return 6 * 3600 if age <= 14 else 24 * 3600


SEVERITY_ORDER = {"crit": 0, "warn": 1, "info": 2}


def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _cfg() -> Dict[str, Any]:
    keys = ("lingxing_target_acos_factor", "lingxing_target_acos_override",
            "lingxing_margin_override", "lingxing_bid_min_clicks",
            "lingxing_neg_min_clicks", "lingxing_bid_step_pct",
            "lingxing_max_change_pct", "lingxing_opt_exclude_recent_days")
    return {k: _hs.get(k) for k in keys}


def _bucket() -> Dict[str, float]:
    return {"spend": 0.0, "sales": 0.0, "orders": 0.0, "clicks": 0.0, "impressions": 0.0}


def _add(b: Dict[str, float], row: Dict[str, Any]) -> None:
    b["spend"] += _f(row.get("cost"))
    b["sales"] += _f(row.get("sales"))
    b["orders"] += _f(row.get("orders"))
    b["clicks"] += _f(row.get("clicks"))
    b["impressions"] += _f(row.get("impressions"))


def _derive(m: Dict[str, float]) -> Dict[str, Any]:
    spend, sales = m["spend"], m["sales"]
    clicks, impr, orders = m["clicks"], m["impressions"], m["orders"]
    return {
        "spend": round(spend, 2), "sales": round(sales, 2), "orders": int(orders),
        "clicks": int(clicks), "impressions": int(impr),
        "acos": round(spend / sales, 4) if sales else None,
        "roas": round(sales / spend, 2) if spend else None,
        "ctr": round(clicks / impr, 4) if impr else None,
        "cvr": round(orders / clicks, 4) if clicks else None,
        "cpc": round(spend / clicks, 2) if clicks else None,
    }


def _pct_change(now: float, before: float) -> Optional[float]:
    if not before:
        return None
    return float(round((now - before) / before * 100, 1))


async def _stores(sids: Optional[List[int]], *, preview: bool = False, force: bool = False) -> tuple:
    return await _data.campaign_stores(sids, caller="ads_board", cache_only=preview, force=force)


def _month_rates(body: dict, month: str) -> dict[str, Decimal]:
    """领星「我的汇率」为 1 单位原币对应的人民币金额。空值、冲突值不能补猜。"""
    if (not isinstance(body, dict) or str(body.get("code")) != "0" or body.get("error_details")
            or body.get("success") is False or body.get("_account_errors")
            or not isinstance(body.get("data"), list) or type(body.get("total")) is not int
            or body["total"] != len(body["data"])):
        raise ValueError("月汇率响应不完整")
    rates = {}
    seen = set()
    for row in body["data"]:
        if not isinstance(row, dict) or row.get("date") != month or not isinstance(row.get("code"), str):
            raise ValueError("月汇率范围不符")
        code = row["code"]
        if code in seen:
            rates.pop(code, None)
            continue
        seen.add(code)
        try:
            rate = Decimal(str(row.get("my_rate")))
        except InvalidOperation:
            continue
        if rate.is_finite() and rate > 0 and (code != "CNY" or rate == 1):
            rates[code] = rate
    return rates


async def _load_rates(account: str, month: str, force: bool, *, preview: bool = False,
                      since: Optional[datetime] = None, stamps: Optional[list[str]] = None) -> dict[str, Decimal]:
    dataset = "ads.currency_month"
    scope = {"erp_account": account, "date": month}
    key = _data._params_hash(dataset, scope)
    cached = None if force else _data._cache_get(dataset, key, 365 * 86400 if preview else 3600)
    if cached and (since is None or datetime.fromisoformat(cached["synced_at"]) >= since):
        try:
            rates = _month_rates(cached["payload"], month)
            if stamps is not None:
                stamps.append(cached["synced_at"])
            return rates
        except ValueError:
            pass
    if preview:
        raise CacheMiss
    try:
        body = await _gw.call_openapi_read("/erp/sc/routing/finance/currency/currencyMonth",
                                          {"date": month}, read_account=account, caller="ads_board")
        rates = _month_rates(body, month)
    except (_gw.LingXingError, TimeoutError, ValueError):
        if force or since is not None:
            # 主动刷新已失败，下次切换币种不能悄悄恢复到旧的「我的汇率」。
            _data._cache_put(dataset, key, scope, None)
        raise
    synced = _data._cache_put(dataset, key, scope, body if rates else None)
    if stamps is not None and synced:
        stamps.append(synced)
    return rates


class _BoardFX:
    """同一次看板请求中，各店和两个窗口共享所属账号同月的同一份汇率。"""

    def __init__(self, currency: str, force: bool, *, preview: bool = False, since: Optional[datetime] = None,
                 warming: bool = False):
        self.currency = currency
        self.force = force
        self.preview = preview
        self.since = since
        self.warming = warming
        self.stamps: list[str] = []
        self.tables: dict[tuple, dict] = {}
        self.used: dict[tuple, dict] = {}
        self.missing: dict[str, set] = {"current": set(), "previous": set()}

    async def factor(self, store: dict, day: str, period: str, rows: list, paused: set) -> Optional[Decimal]:
        source, account, month = store["currency"], store["erp_account"], day[:7]
        if not self.warming and (source == self.currency or not any(_f(r["cost"]) or _f(r["sales"]) for r in rows)):
            return Decimal(1)
        key = (account, month)
        if key not in self.tables:
            try:
                self.tables[key] = {} if account in paused else await _load_rates(
                    account, month, self.force, preview=self.preview, since=self.since, stamps=self.stamps)
                if self.warming:
                    scope = {"erp_account": account, "date": month}
                    ds = "ads.currency_month"
                    if not _data._cache_get(ds, _data._params_hash(ds, scope), 3600):
                        raise _gw.LingXingError("汇率未写入缓存")
            except CacheMiss:
                self.tables[key] = {}
            except (_gw.LingXingError, TimeoutError, ValueError):
                logger.warning("广告汇率读取失败：%s %s", account, month)
                if self.since is not None or self.warming:
                    raise _gw.LingXingError(f"{month} 领星汇率读取失败，本轮核对未完成") from None
                self.tables[key] = {}
        rates = self.tables[key]
        label = store.get("erp_account_name") or ("主账号" if account == "main" else account)
        if self.warming:
            needed = {source, "USD", "CNY"} - rates.keys()
            if needed:
                raise _gw.LingXingError(f"{label} {month} 缺少领星汇率 {'、'.join(sorted(needed))}")
        missing = [code for code in (source, self.currency) if code not in rates]
        if missing:
            self.missing[period].update(f"{label} · {month} · {code}" for code in missing)
            return None
        used = self.used.setdefault(key, {"account": label, "month": month, "rates": {}})
        for code in (source, self.currency):
            used["rates"][code] = str(rates[code])
        return rates[source] / rates[self.currency]


def _summary_bucket() -> dict:
    return {"spend": Decimal(0), "sales": Decimal(0), "orders": 0, "clicks": 0, "impressions": 0}


def _add_summary(bucket: dict, row: dict, factor: Optional[Decimal]) -> Decimal:
    for key in ("orders", "clicks", "impressions"):
        bucket[key] += int(float(row[key]))
    if factor is None:
        return Decimal(0)  # 这个窗口的金额统一隐藏，数量仍可核对。
    cost = Decimal(str(row["cost"])) * factor
    bucket["spend"] += cost
    bucket["sales"] += Decimal(str(row["sales"])) * factor
    return cost


def _summary(bucket: dict, missing_rates: bool) -> dict:
    # 只在汇总后舍入，金额及衍生指标用同一份未舍入的合计。
    result = _derive(bucket)
    for key in ("spend", "sales", "acos", "roas", "cpc"):
        if result[key] is not None:
            result[key] = None if missing_rates else float(result[key])
    return result


async def _reports(store: dict, now: datetime, days: int, force: bool, paused: set,
                   types: tuple[str, ...] = ("sp",), deadline: Optional[float] = None, *,
                   preview: bool = False, since: Optional[datetime] = None,
                   stamps: Optional[list[str]] = None, warming: bool = False,
                   stale: Optional[set] = None, reader: Optional[sqlite3.Connection] = None) -> tuple:
    """同一站点各类型均完整才纳入当天。今日数据仅用于 SP 预算进度。"""
    today = _data.campaign_today(store, now)
    periods = {"today": {}, "current": {}, "previous": {}}
    gaps: List[dict] = []
    profile = None
    for age in range(2 * days + 1):
        if age and (warming or preview):
            # 命中缓存的协程不会主动让出事件循环。历史窗口也要让页面请求和取消信号及时执行。
            await asyncio.sleep(0)
        day = (today - timedelta(days=age)).isoformat()
        period = "today" if not age else "current" if age <= days else "previous"
        daily = []
        required = types if age or warming else tuple(t for t in types if t == "sp")
        if not required:
            continue
        for kind in required:
            gap = {"period": period, "date": day, "ad_type": kind}
            if store["erp_account"] in paused:
                gaps.append({**gap, "reason": "账号限流，已停止本轮读取"})
                break
            ttl = board_ttl(age) if warming or preview else _data.campaign_ttl(age)
            try:
                result = await _data.campaign_day(store, day, ttl=ttl, force=force and age <= 1, ad_type=kind,
                                                  caller="cockpit_sync" if warming else "ads_board",
                                                  cache_only=preview, since=since, reader=reader)
            except CacheMiss:
                if age:
                    raise
                gaps.append({**gap, "reason": "今日预算进度还未同步"})
                break
            if result.get("stale"):
                if not age:
                    gaps.append({**gap, "reason": "今日预算进度已过期"})
                    break
                if stale is not None:
                    stale.add(store["sid"])
            if result.get("limited"):
                paused.add(store["erp_account"])
            if not result["complete"]:
                if since is not None or warming:
                    raise _gw.LingXingError(f"{store['name']} {day} {kind.upper()} {result['reason']}，本轮核对未完成")
                gap["reason"] = result["reason"]
                if result.get("prior"):
                    old = result["prior"]
                    bucket = _bucket()
                    for row in old["rows"]:
                        _add(bucket, row)
                    gap["prior"] = {"synced_at": old["synced_at"], **_derive(bucket)}
                gaps.append(gap)
                break
            rows = result["rows"]
            if age and stamps is not None and result.get("synced_at"):
                stamps.append(result["synced_at"])
            if rows:
                pid = str(rows[0]["profile_id"])
                if profile and profile != pid:
                    if since is not None or preview or warming:
                        raise _gw.LingXingError(f"{store['name']} 跨日或跨类型广告账号不一致")
                    gaps.append({**gap, "reason": "跨日或跨类型广告账号不一致"})
                    break
                profile = pid
                if age or kind == "sp":
                    daily.extend({**row, "ad_type": kind} for row in rows)
            # 一次只在整批已核齐后让出请求，缓存命中或读取失败不触发续取。
            if deadline and not result["cached"] and time.monotonic() >= deadline and not gaps:
                # 缓存写入是尽力而为。未保存时不能让客户端循环重取相同日报。
                dataset = f"{kind}_campaign_report.complete"
                key = _data._params_hash(dataset, result["scope"])
                saved = _data._cache_get(dataset, key, _data.campaign_ttl(age))
                if not saved or saved["synced_at"] < result["synced_at"]:
                    raise _gw.LingXingError("广告日报未能缓存，请稍后重试")
                raise BoardWarming
        else:
            periods[period][day] = daily
    return periods, gaps


def _health(acos: Optional[float], target: Optional[float],
            breakeven: Optional[float], spend: float, sales: float) -> str:
    if sales <= 0 or spend < 0:
        return "unknown"
    if acos is None or target is None:
        return "unknown"
    if acos <= target:
        return "good"
    if breakeven and acos <= breakeven:
        return "watch"
    return "bad"


def _anomalies(camp: Dict[str, Any], cfg: Dict[str, Any],
               yesterday: Optional[Dict[str, float]], eligible: dict) -> List[Dict[str, Any]]:
    """确定性规则（不是 LLM）。每条带一个可以直接点的调整意图。

    只写**不需要历史基线**的规则 —— 需要跨天基线做差分的（活动被外部改预算、
    非预期暂停）由 agent 的巡检负责，它有基线快照，这里没有，硬做会误报。
    """
    out: List[Dict[str, Any]] = []
    step = advice.change_limit(cfg)
    min_clicks = int(_f(cfg.get("lingxing_bid_min_clicks")) or 15)
    budget = camp.get("daily_budget") or 0.0
    spend, sales = camp["spend"], camp["sales"]
    acos, target = camp.get("acos"), camp.get("target_acos")
    cid, sid = camp["campaign_id"], camp["sid"]

    # 使用未取整的比率作判断，且当前全期和已过等待期的数据必须同向。
    mature_acos = eligible["spend"] / eligible["sales"] if eligible["sales"] > 0 else None
    comparable = (target and mature_acos is not None and acos is not None
                  and eligible["orders"] > 0 and camp["orders"] > 0
                  and eligible["spend"] >= 0 and spend >= 0)
    good = bool(comparable and max(acos, mature_acos) <= target)

    def budget_intent(direction: int, reason: str) -> Optional[Dict[str, Any]]:
        if not target or not advice.enabled(camp):
            return None
        new = advice.bounded_price(budget, 2 * budget if direction > 0 else 0, step)
        if new is None:
            return None
        return {"op_type": "campaign_budget", "sid": sid, "target_id": cid,
                "target_name": camp.get("name") or cid,
                "cur_value": budget, "new_value": new, "rationale": reason}

    if "OUT_OF_BUDGET" in (camp.get("serving_status") or "").upper():
        out.append({
            "code": "ads.out_of_budget",
            "severity": "warn" if good else "info",
            "label": "预算已耗尽停投",
            "detail": "预算已耗尽。符合目标且依据齐全时才提供调整建议。",
            "intent": budget_intent(+1, "预算耗尽且 ACOS 优于目标，小幅提预算继续拿量") if good else None,
        })

    if budget > 0 and camp.get("today_spend") is not None:
        used = camp["today_spend"] / budget
        if used >= 0.95 and "OUT_OF_BUDGET" not in (camp.get("serving_status") or "").upper():
            out.append({
                "code": "ads.budget_capped",
                "severity": "info",
                "label": "今日预算见底",
                "detail": f"今天已花掉日预算的 {used:.0%}，接近停投。",
                "intent": budget_intent(+1, "今日预算见底，小幅提预算") if good else None,
            })

    if spend > 0 and sales == 0 and camp["clicks"] >= min_clicks:
        out.append({
            "code": "ads.spend_no_sales",
            "severity": "crit",
            "label": "有花费零销售额",
            "detail": f"{int(camp['clicks'])} 次点击，花费 {spend:.2f}，订单 {camp['orders']}，销售额为零。",
            "intent": budget_intent(-1, f"等待期外 {int(eligible['clicks'])} 次点击零订单")
            if camp["orders"] == 0 and advice.zero_orders(eligible, min_clicks) else None,
        })

    if acos is not None and target is not None and target > 0 and acos > target * 1.5 and spend > 0:
        out.append({
            "code": "ads.acos_breach",
            "severity": "crit" if (camp.get("breakeven_acos") and acos > camp["breakeven_acos"]) else "warn",
            "label": "ACOS 破位",
            "detail": (f"ACOS {acos:.0%} 已是目标 {target:.0%} 的 {acos / target:.1f} 倍"
                       + ("，高于手动毛利率参考线。"
                          if camp.get("breakeven_acos") and acos > camp["breakeven_acos"] else "。")),
            "intent": budget_intent(-1, f"等待期外 ACOS {mature_acos:.2%} 超目标 {target:.2%}")
            if comparable and mature_acos > target * 1.5 else None,
        })

    if yesterday and camp["impressions"] == 0 and yesterday.get("impressions", 0) > 1000:
        out.append({
            "code": "ads.impression_zero",
            "severity": "crit",
            "label": "曝光归零",
            "detail": f"昨天还有 {int(yesterday['impressions'])} 次曝光，今天为 0。多半是账号/合规/竞价问题，先查再改。",
            "intent": None,   # 这类不给一键改 —— 原因不在预算上，改预算是南辕北辙
        })

    if yesterday and camp.get("cpc") and yesterday.get("cpc"):
        jump = _pct_change(camp["cpc"], yesterday["cpc"])
        if jump is not None and jump >= 30:
            out.append({
                "code": "ads.cpc_jump",
                "severity": "warn",
                "label": "CPC 跳涨",
                "detail": f"CPC 比上一周期涨了 {jump:.0f}%（{yesterday['cpc']:.2f} → {camp['cpc']:.2f}）。",
                "intent": None,
            })
    return out


async def board(sids: Optional[List[int]] = None, *, days: int = 7,
                force: bool = False, top: int = 25,
                caller: str = "cockpit", currency: str = DEFAULT_CURRENCY,
                ad_type: str = "sp", deadline: Optional[float] = None,
                preview: bool = False, since: Optional[datetime] = None,
                refresh_stores: bool = False) -> Dict[str, Any]:
    """网页和预热显式指定广告类型，原有巡检保持 SP 范围。"""
    warming = caller == "cockpit_sync"
    types = AD_TYPES if ad_type == "all" else (ad_type,)
    if any(kind not in AD_TYPES for kind in types):
        raise ValueError("无效的广告类型")
    if not _gw.is_master_enabled():
        raise _gw.LingXingError("领星集成未启用（总开关关闭）")
    days = max(1, min(int(days), 60))
    stores, skipped = await _stores(sids, preview=preview, force=refresh_stores)
    cfg = _cfg()
    now = datetime.now(timezone.utc)

    if len(stores) == 1:
        currency = next(iter(stores.values()))["currency"]
    fx = _BoardFX(currency, force, preview=preview, since=since, warming=warming)
    stamps: list[str] = []
    stale: set[int] = set()
    totals, prev_totals = _summary_bucket(), _summary_bucket()
    campaign_spend: dict[CampaignKey, Decimal] = {}
    store_spend: dict[int, Decimal] = {}
    by_store: Dict[int, Dict[str, float]] = {}
    by_campaign: Dict[CampaignKey, Dict[str, Any]] = {}
    eligible: Dict[CampaignKey, dict] = defaultdict(_bucket)
    lag = advice.wait_days(cfg)
    prev_by_campaign: Dict[CampaignKey, Dict[str, float]] = defaultdict(_bucket)
    by_day: Dict[str, dict] = {}
    missing_fx_days: set[str] = set()
    today_spend: Dict[CampaignKey, float] = {}
    targets_by_store: Dict[int, Dict[str, Any]] = {}
    errors: List[Dict[str, Any]] = []
    campaigns_by_store: Dict[int, int] = {}
    missing = {"current": set(), "previous": set(), "today": set()}
    coverage: List[dict] = []
    paused: set = set()

    for sid, store in stores.items():
        problems: List[str] = []
        until = None if any(missing.values()) or paused else deadline
        with _data.campaign_cache_reader(warming or preview) as reader:
            periods, gaps = await _reports(store, now, days, force, paused, types, until,
                                           preview=preview, since=since, stamps=stamps, warming=warming,
                                           stale=stale, reader=reader)
        for gap in gaps:
            missing[gap["period"]].add(sid)
        coverage.append({"sid": sid, "store": store["name"], "marketplace": store["code"],
                         "currency": store["currency"], "gaps": gaps})
        if gaps:
            errors.append({"sid": sid, "store": store["name"], "failed": len(gaps),
                           "error": f"{gaps[0]['date']} {gaps[0]['ad_type'].upper()} {gaps[0]['reason']}"})
        if sid in missing["current"]:
            # 本店不参与排名或建议。保留可核实的日汇总，不把部分天数相加冒充本期。
            verified = []
            for day, rows in periods["current"].items():
                daily = _bucket()
                for row in rows:
                    _add(daily, row)
                verified.append({"date": day, **_derive(daily)})
            coverage[-1]["verified"] = verified
            continue

        configs = {}
        active_types = {r["ad_type"] for rows in periods["current"].values() for r in rows}
        for kind in types:
            if kind not in active_types or store["erp_account"] in paused:
                continue
            try:
                configs[kind] = await _data.ad_config(
                    store, f"{kind}_campaigns", "cockpit_sync" if warming else "ads_board",
                    force=force, cache_only=preview, since=since)
            except CacheMiss:
                # 活动名称和设置不参与金额，预览缺配置时仍可展示完整报表。
                continue
            except _gw.LingXingError as exc:
                if warming:
                    raise _gw.LingXingError(f"{store['name']} {kind.upper()} 活动列表未核齐。{exc}") from exc
                problems.append(f"{kind.upper()} 活动列表未核齐。{exc}")
        campaigns_by_store[sid] = sum(map(len, configs.values()))
        cutoff = (_data.campaign_today(store, now) - timedelta(days=lag)).isoformat()
        basis = advice.targets(cfg)
        if lag and "sp" in types:
            basis["note"] += (f"。本期均在 {lag} 天归因等待期内，暂停 SP 预算建议" if days <= lag
                              else f"。SP 预算建议另核对 {cutoff} 之前的数据，剔除最近 {lag} 天")
        targets_by_store[sid] = basis
        store_metrics = by_store.setdefault(sid, _bucket())
        store_spend[sid] = Decimal(0)
        for rows in periods["today"].values():
            for row in rows:
                today_spend[sid, "sp", str(row["campaign_id"])] = _f(row["cost"])
        if sid not in missing["previous"]:
            for day, rows in periods["previous"].items():
                factor = await fx.factor(store, day, "previous", rows, paused)
                for row in rows:
                    _add_summary(prev_totals, row, factor)
                    key = (sid, row["ad_type"], str(row["campaign_id"]))
                    _add(prev_by_campaign[key], row)
                if warming or preview:
                    await asyncio.sleep(0)
        for day, rows in periods["current"].items():
            db = by_day.setdefault(day, _summary_bucket())
            factor = await fx.factor(store, day, "current", rows, paused)
            if factor is None:
                missing_fx_days.add(day)
            for row in rows:
                cid = str(row.get("campaign_id"))
                kind = row["ad_type"]
                key = (sid, kind, cid)
                cost = _add_summary(db, row, factor)
                store_spend[sid] += cost
                campaign_spend[key] = campaign_spend.get(key, Decimal(0)) + cost
                _add(store_metrics, row)
                if kind == "sp" and day < cutoff:
                    _add(eligible[key], row)
                # _reports 已核对同店跨日账号，一项活动的配置只需匹配一次。
                entry = by_campaign.get(key)
                if entry is None:
                    conf = configs.get(kind, {}).get(cid, {})
                    if str(conf.get("profile_id")) != str(row["profile_id"]):
                        conf = {}
                    budget = advice.number(conf.get("daily_budget")) if kind == "sp" else 0
                    if kind == "sp" and not problems and (not conf.get("state") or budget <= 0):
                        problems.append("部分活动账号、状态或预算待核，暂停相关预算建议")
                    by_campaign[key] = entry = {
                        "sid": sid, "store": store["name"], "marketplace": store["code"],
                        "currency": store["currency"], "campaign_id": cid, "ad_type": kind,
                        "name": conf.get("name") or cid,
                        "state": conf.get("state", ""), "serving_status": conf.get("serving_status", ""),
                        "daily_budget": max(0, budget),
                        "targeting_type": conf.get("targeting_type", ""),
                        **_bucket(),
                    }
                _add(entry, row)
            if warming or preview:
                await asyncio.sleep(0)

        if problems:
            # 取不到和没花钱是两回事：这家店的数字不完整，要说出来
            errors.append({"sid": sid, "store": store["name"], "failed": len(problems), "error": problems[0][:200]})

    campaigns: List[Dict[str, Any]] = []
    all_anomalies: List[Dict[str, Any]] = []
    for key, raw in by_campaign.items():
        sid = raw["sid"]
        tgt = targets_by_store.get(sid, {})
        derived = _derive(raw)
        target_acos = tgt.get("target_acos")
        ratio = raw["spend"] / raw["sales"] if raw["sales"] > 0 else None
        today_ok = raw["ad_type"] == "sp" and sid not in missing["today"]
        camp = {
            **{k: raw[k] for k in ("sid", "store", "marketplace", "currency",
                                   "ad_type", "campaign_id", "name", "state", "serving_status",
                                   "daily_budget", "targeting_type")},
            **derived,
            "target_acos": target_acos,
            "breakeven_acos": tgt.get("breakeven_acos"),
            "today_spend": round(today_spend.get(key, 0.0), 2) if today_ok else None,
            "budget_used_pct": (round(today_spend.get(key, 0.0) / raw["daily_budget"] * 100, 1)
                                if today_ok and raw.get("daily_budget") else None),
        }
        camp["acos_vs_target"] = (round(camp["acos"] - target_acos, 4)
                                  if camp["acos"] is not None and target_acos else None)
        camp["health"] = _health(ratio, target_acos, tgt.get("breakeven_acos"),
                                 raw["spend"], raw["sales"])
        prev = prev_by_campaign.get(key)
        prev_derived = _derive(prev) if prev else None
        camp["prev"] = prev_derived
        camp["spend_change_pct"] = _pct_change(raw["spend"], prev["spend"]) if prev else None
        camp["anomalies"] = _anomalies({**camp, "acos": ratio}, cfg, prev_derived,
                                       eligible.get(key, _bucket())) if today_ok and tgt else []
        for a in camp["anomalies"]:
            all_anomalies.append({**a, "sid": sid, "store": raw["store"],
                                  "campaign_id": raw["campaign_id"], "name": raw["name"]})
        campaigns.append(camp)

    for daily in by_day.values():
        for field in totals:
            totals[field] += daily[field]
    if fx.missing["current"]:
        campaigns.sort(key=lambda c: (c["sid"], -c["spend"]))
    else:
        campaigns.sort(key=lambda c: campaign_spend[c["sid"], c["ad_type"], c["campaign_id"]], reverse=True)
    all_anomalies.sort(key=lambda a: SEVERITY_ORDER.get(a["severity"], 9))

    stores_out = [{"sid": sid, "store": stores[sid]["name"], "marketplace": stores[sid]["code"],
                   "currency": stores[sid]["currency"],
                   "target": targets_by_store.get(sid, {}), **_derive(b)}
                  for sid, b in by_store.items()]
    if not fx.missing["current"]:
        stores_out.sort(key=lambda s: store_spend[s["sid"]], reverse=True)

    complete = bool(stores) and not missing["current"]
    comparable = complete and not missing["previous"]
    # 巡检旧契约把缺失总计解释为零曝光。未支持分店缺项前，不能向它返回这种结果。
    if caller == "automation" and missing["current"]:
        raise _gw.LingXingError("活动日报未取全，暂停本次广告巡检结论")
    totals_d = _summary(totals, bool(fx.missing["current"]))
    prev_d = _summary(prev_totals, bool(fx.missing["previous"]))
    money_comparable = comparable and not any(fx.missing.values())
    stamps.extend(fx.stamps)
    if (since is not None or warming) and any(
            _data.campaign_today(s, datetime.now(timezone.utc)) != _data.campaign_today(s, since or now)
            for s in stores.values()):
        raise _gw.LingXingError("核对期间店铺已跨日，请刷新当前日期范围")
    return {
        "generated_at": now.isoformat(),
        "data_from": min(stamps, default=None),
        "data_to": max(stamps, default=None),
        "cache_stale": bool(stale or (preview and any(
            (now - datetime.fromisoformat(ts)).total_seconds() > 3600 for ts in fx.stamps))),
        "source": "lingxing",
        "currency": currency,
        "exchange": {"months": list(fx.used.values()),
                     "missing": {k: sorted(v) for k, v in fx.missing.items()}},
        "scope": {"sids": sorted(stores.keys()), "days": days, "ad_type": ad_type,
                  "store_count": len(stores), "skipped": skipped},
        "coverage": coverage,
        "totals": totals_d if complete else None,
        "prev_totals": prev_d if comparable else None,
        "delta": {
            "spend_pct": _pct_change(totals["spend"], prev_totals["spend"]) if money_comparable else None,
            "sales_pct": _pct_change(totals["sales"], prev_totals["sales"]) if money_comparable else None,
            "orders_pct": _pct_change(totals["orders"], prev_totals["orders"]) if comparable else None,
            "acos_delta": (float(round(totals["spend"] / totals["sales"]
                                       - prev_totals["spend"] / prev_totals["sales"], 4))
                           if money_comparable and totals["sales"] and prev_totals["sales"] else None),
        },
        "by_store": stores_out,
        "by_campaign": campaigns[:max(1, int(top))],
        "campaign_count": len(campaigns),
        "configured_campaigns": sum(campaigns_by_store.values()),
        "trend": [{"date": d, **_summary(b, d in missing_fx_days)}
                  for d, b in sorted(by_day.items())] if complete else [],
        "anomalies": all_anomalies,
        "errors": errors,
    }


async def hourly(sid: int, campaign_ids: List[str], *, date: Optional[str] = None,
                 force: bool = False) -> Dict[str, Any]:
    """选中活动当天的 24 小时曲线。

    **一次调用只能取一个活动一天**，所以这里限量 ``MAX_HOURLY_CAMPAIGNS``，
    并且串行走限流器。这是"后台看不到、这里能看到"的那块，但不能因此把
    接口配额烧光。
    """
    if not _gw.is_master_enabled():
        raise _gw.LingXingError("领星集成未启用（总开关关闭）")
    day = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    is_today = day == datetime.now(timezone.utc).strftime("%Y-%m-%d")
    picked = [str(c) for c in (campaign_ids or [])][:MAX_HOURLY_CAMPAIGNS]
    series: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for cid in picked:
        try:
            res = await _data.fetch_dataset(
                "sp_campaign_hour", {"report_date": day, "campaign_id": cid},
                ttl=_TODAY_TTL_S if is_today else _PAST_TTL_S, force=force,
                caller="ads_board")
        except (_gw.LingXingError, ValueError) as exc:
            errors.append({"campaign_id": cid, "error": str(exc)})
            continue
        points = []
        for row in (res.get("rows") or []):
            points.append({
                "hour": int(_f(row.get("hour"))),
                "spend": round(_f(row.get("cost")), 2),
                "sales": round(_f(row.get("sales")), 2),
                "clicks": int(_f(row.get("clicks"))),
                "impressions": int(_f(row.get("impressions"))),
                "orders": int(_f(row.get("orders"))),
                "acos": _f(row.get("acos")) or None,
                "cpc": _f(row.get("cpc")) or None,
            })
        points.sort(key=lambda p: p["hour"])
        cumulative = 0.0
        for p in points:
            cumulative += p["spend"]
            p["spend_cumulative"] = round(cumulative, 2)
        series.append({"campaign_id": cid, "points": points,
                       "spend_total": round(cumulative, 2)})
    return {"sid": sid, "date": day, "series": series,
            "truncated": len(campaign_ids or []) > MAX_HOURLY_CAMPAIGNS,
            "max_campaigns": MAX_HOURLY_CAMPAIGNS, "errors": errors}
