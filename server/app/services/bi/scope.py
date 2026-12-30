"""经营分析手动同步的本地目录核验、范围预览和确认凭据。不主动联网。"""
from __future__ import annotations

import hmac
import json
import secrets
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core import hub_settings, marketplaces
from app.core.security import workspace_id
from app.services import lingxing_data as data
from app.services import lingxing_openapi as api
from app.services import lingxing_service as gateway
from app.services import store_accounts as accounts
from app.services.bi import warehouse

_KEY = secrets.token_bytes(32)
MAX_DAYS = 300  # 沿用单轮上限，超过时要求分批，不裁剪日期


def _sign(value) -> str:
    return hmac.digest(_KEY, json.dumps(value, sort_keys=True).encode(), "sha256").hex()


def _today(tz: str) -> date:
    return datetime.now(ZoneInfo(tz)).date()


def catalog(*, complete: bool = False, fresh_for: int = 0) -> dict:
    """只读当前账号组合的本地目录。旧缓存无连接版本，配置文件更新后须重新核验。"""
    if not api.is_configured() or not gateway.is_master_enabled():
        raise ValueError("请先在领星配置中核实连接与数据开关")
    if api.connection_state().get("ok") is False:
        raise ValueError("领星连接已失效，请先核验连接")
    active = accounts.active()
    if not active or len({a.index for a in active}) != len(active):
        raise ValueError("无法确认领星连接")
    hit = data._cache_get("sellers", data._params_hash("sellers", {}), data._DEFAULT_TTL_S - fresh_for)
    if not hit:
        raise ValueError("本地店铺目录缺失或已过期，请先单独核验店铺目录")
    stamp = datetime.fromisoformat(hit["synced_at"])
    payload = hit["payload"]
    if isinstance(payload, dict) and "_seller_binding" in payload:
        binding = data.seller_binding()
        changed = binding is None or payload["_seller_binding"] != binding
    else:
        path = hub_settings._path()
        changed = path.exists() and stamp.timestamp() < path.stat().st_mtime
    if stamp.tzinfo is None or stamp > datetime.now(timezone.utc) or changed:
        raise ValueError("目录时间异常或配置已变化，请重新核验店铺目录")
    rows = data._extract_rows(payload)
    if (not isinstance(payload, dict) or not isinstance(rows, list) or not rows
            or payload.get("_account_errors") or payload.get("code", 0) not in (0, "0")):
        raise ValueError("本地店铺目录不完整，请单独核验")
    seen = Counter(str(r.get("sid")) for r in rows if isinstance(r, dict))
    history = warehouse.stores()
    stores = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw = str(row.get("sid"))
        if not raw.isascii() or not raw.isdigit() or seen[raw] != 1 or raw.startswith("0"):
            continue
        sid = int(raw)
        targets = accounts.plan({"sid": raw}, active)
        if len(targets) != 1:
            continue
        acct, params = targets[0]
        if (not int(params["sid"]) or acct.provider != "lingxing"
                or (row.get("erp_account") or ("main" if len(active) == 1 and acct.primary else "")) != acct.id
                or not row.get("seller_id") or not row.get("name") or row.get("status") in (0, "0", "disabled")):
            continue
        meta = marketplaces.store_meta(row)
        market = marketplaces.MARKETPLACES.get(str(meta["marketplace_id"]))
        if (not market or meta["country"] not in (market["name"], market["code"])
                or row.get("country_code", market["code"]) != market["code"]
                or row.get("timezone", market["tz"]) != market["tz"]):
            continue
        old = history.get(sid, {})
        if (old.get("country") not in (None, "", market["name"], market["code"])
                or old.get("group_key") not in (None, "", meta["group"])):
            continue
        try:
            last_day = _today(meta["tz"]) - timedelta(days=1)
        except ZoneInfoNotFoundError:
            continue
        stores[sid] = {**meta, "erp_account_name": acct.name, "real_sid": int(params["sid"]),
                       "last_day": last_day.isoformat()}
    if not stores:
        raise ValueError("没有可核实连接、店铺和站点的目录记录，请先核验目录")
    if complete and (len(stores) != len(rows) or stores.keys() != history.keys()):
        raise ValueError("自动同步需要完整且与历史一致的店铺目录")
    return {"stores": stores, "stamp": hit["synced_at"],
            "binding": _sign([(a.id, a.index, a.host, a.appid, a.secret) for a in active])}


def report_stores() -> tuple[dict, str]:
    """网页与 AI 只读报表共用。历史站点只用于日期，不授予同步资格。"""
    stores = warehouse.stores()
    problem = ""
    try:
        for sid, s in catalog()["stores"].items():
            stores[sid] = {**s, "group_key": s["group"], "group_name": s["account_name"],
                           "erp_name": s["erp_account_name"], "verified": True}
    except ValueError as exc:
        problem = str(exc)
    for store in stores.values():
        if store.get("last_day"):
            continue
        country = store.get("country") or ""
        market = marketplaces.lookup(country=country, code=country)
        if market["code"]:
            try:
                store["last_day"] = (_today(market["tz"]) - timedelta(days=1)).isoformat()
            except ZoneInfoNotFoundError:
                continue
    return stores, problem


def selected(sids: list, end: str) -> tuple:
    current = catalog()
    if not sids or len(sids) != len(set(sids)) or any(s not in current["stores"] for s in sids):
        raise ValueError("请明确选择已核验的店铺，不能使用全部、重复或失效编号")
    stores = [current["stores"][sid] for sid in sorted(sids)]
    if len({(s["erp_account"], s["marketplace_id"]) for s in stores}) != 1:
        raise ValueError("请按同一连接、同一站点分批同步")
    if any(end > s["last_day"] for s in stores):
        raise ValueError(f"只能同步已结束的业务日，最晚为 {stores[0]['last_day']}（{stores[0]['tz']}）")
    return stores, _sign([workspace_id(), current["binding"], current["stamp"], stores])


def daily(sids: list, days: list, currency: str) -> list:
    states = warehouse.sync_states(sids, days)
    result = []
    for sid in sids:
        for day in days:
            row = states.get((sid, day), {})
            ok = row.get("status") == "ok"
            error = row.get("error", "")
            if ok and row["currency"] != currency:
                state = "other_currency"
            elif ok:
                state = "retained" if error else "complete"
            else:
                state = "failed" if error else "missing"
            result.append({"sid": sid, "day": day, "state": state, "error": error,
                           "currency": row.get("currency", ""), "last_success": row["synced_at"] if ok else None})
    return result


def preview(sids: list, start: str, end: str, mode: str, currency: str, previous: dict) -> dict:
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if first.isoformat() != start or last.isoformat() != end or first > last:
            raise ValueError
    except ValueError:
        raise ValueError("请核对起止日期，格式为 YYYY-MM-DD") from None
    n = (last - first).days + 1
    if mode not in ("missing", "refresh", "retry"):
        raise ValueError("同步模式无效")
    if not sids or n * len(sids) > MAX_DAYS:
        raise ValueError(f"请选择店铺，每批最多 {MAX_DAYS} 个店铺日")
    stores, binding = selected(sids, end)
    days = [(last - timedelta(days=i)).isoformat() for i in range(n)]
    bounds = {"sids": sorted(sids), "start": start, "end": end, "currency": currency}
    entries = daily(bounds["sids"], days, currency)
    if mode == "retry" and (previous.get("scope") != bounds or previous.get("running")):
        raise ValueError("请恢复上一轮手动同步的店铺、日期和币种后重试")
    for item in entries:
        item["read"] = (mode == "refresh"
                        or (mode == "missing" and item["state"] in ("missing", "failed", "other_currency"))
                        or (mode == "retry" and bool(item["error"])
                            and [item["sid"], item["day"]] in previous.get("failed", [])))
    return {"scope": bounds, "mode": mode, "stores": stores, "days": entries,
            "total": sum(r["read"] for r in entries), "binding": binding,
            "preview_id": _sign([bounds, mode, entries, binding, previous.get("started_at")])}
