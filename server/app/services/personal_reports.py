"""个人看板、问答和计划共用的确定性取数。禁止传入路径、命令、凭据或任意 API。"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from app.core.security import workspace_id
from app.services import ads_board_service, promotions_service, store_accounts, store_insights_service
from app.services.bi import connection, query, sync, warehouse

LABELS = {
    "overview": "经营概览", "profit": "店铺毛利", "inventory": "库存预警",
    "ads": "广告巡检", "promotions": "促销提醒", "sync": "同步经营数据",
}


class ReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["overview", "profit", "inventory", "ads", "promotions"]
    sid: StrictInt = Field(gt=0)
    days: StrictInt = Field(default=1, ge=1, le=7)

    @model_validator(mode="after")
    def validate_window(self):
        if self.kind == "inventory" and self.days != 1:
            raise ValueError("库存按当前快照检查")
        return self


class ScheduleRequest(ReportRequest):
    kind: Literal["overview", "profit", "inventory", "ads", "promotions", "sync"]


class PlanError(ValueError):
    """错误只含本地固定文案，可以显示到个人历史。"""


def _text(value) -> str:
    # 名称可能来自上游。展示为单行纯文本，不在任务 Markdown 中插入链接。
    return re.sub(r"[\x00-\x1f\x7f<>\[\]`*_!\\|#]", " ", str(value or "")).strip()[:100]


def _binding(store=None) -> str:
    account = store_accounts.primary()
    identity = [workspace_id(), account.host, account.appid]
    if store is not None:
        identity.extend(connection.store_identity(store))
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def _currency(req, store) -> str:
    return sync.currency() if req.kind in ("sync", "overview") else store["currency"]


def _window(store, days: int) -> tuple[str, str]:
    end = date.fromisoformat(store["last_day"])
    return (end - timedelta(days=days - 1)).isoformat(), end.isoformat()


def encode(req: ScheduleRequest) -> str:
    """仅在本人明确选店后固化授权范围。签名会话决定业务账号，不接受客户端指定所有者。"""
    store = connection.personal_stores([req.sid])[req.sid]
    return json.dumps({"request": req.model_dump(), "connection": _binding(), "binding": _binding(store),
                       "name": _text(store["name"]), "market": store["code"], "currency": _currency(req, store)},
                      ensure_ascii=False, sort_keys=True)


def describe(encoded: str) -> dict:
    plan = json.loads(encoded)
    req = ScheduleRequest.model_validate(plan["request"])
    return {**req.model_dump(), "label": LABELS[req.kind], "store": plan["name"],
            "market": plan["market"], "currency": plan["currency"]}


def _metrics(source: dict, pairs) -> str:
    return " · ".join(f"{title} {source[k] if source.get(k) is not None else '待核'}" for k, title in pairs)


def _overview(req, store):
    start, end = _window(store, req.days)
    with warehouse.snapshot():
        data = query.overview(start, end, [req.sid], compare=False)
    coverage = data["coverage"]
    if coverage["complete"] != coverage["total"] or not coverage["total"]:
        raise PlanError("所选日期的经营数据尚未全部同步成功，请先同步或重试缺失日期")
    return [f"本人经营数据仓 · {start} 至 {end} · {data['currency']}",
            _metrics(data["totals"], [("amount", "销售额"), ("order_items", "订单"), ("volume", "销量"),
                                       ("spend", "广告花费"), ("return_count", "退款量")])]


async def _read_report(req: ReportRequest, store: dict) -> list[str]:
    sid = req.sid
    if req.kind == "overview":
        return _overview(req, store)
    if req.kind == "inventory":
        data = await store_insights_service.inventory([sid])
        stores = data.get("stores") or []
        if (data.get("stale") or len(stores) != 1 or stores[0].get("sid") != sid
                or stores[0].get("error") or not data.get("synced_at")):
            raise PlanError("未取得完整库存快照，请在我的店铺中核对库存")
        rows = [r for r in data["rows"] if r["sid"] == sid and not r["dormant"] and r["status"] in ("out", "low")]
        items = [f"- {_text(r['msku']) or _text(r['asin'])} · " + _metrics(
            r, [("fulfillable", "可售"), ("inbound", "在途"), ("cover_days", "覆盖天数")]) for r in rows[:8]]
        return [f"领星 FBA · 快照 {data['synced_at']} · 预警线 {data['params']['warn_days']} 天",
                _metrics(data["summary"], [("skus", "在售 SKU"), ("out", "断货"), ("low", "低库存")]),
                *items, *(["仅列前 8 项，完整明细见我的店铺。"] if len(rows) > 8 else [])]
    if req.kind == "profit":
        data = await store_insights_service.profit([sid], days=req.days)
        rows = data.get("stores") or []
        if (len(rows) != 1 or rows[0].get("sid") != sid or data.get("stale")
                or rows[0].get("error") or rows[0].get("source") != "store" or rows[0].get("profit") is None):
            raise PlanError("店铺毛利报表未核齐，未使用商品明细推算")
        row = rows[0]
        return [f"领星店铺利润表 · {row['start']} 至 {row['end']} · {row['currency']}",
                _metrics(row, [("sales", "销售额"), ("profit", "毛利"), ("ads_cost", "广告费")])]
    if req.kind == "ads":
        if not store.get("has_ads"):
            raise PlanError("所选店铺没有可核验的广告授权")
        data = await ads_board_service.board([sid], days=req.days, ad_type="all", caller="ads_board")
        if (data["scope"]["sids"] != [sid] or data.get("cache_stale") or not data.get("totals")
                or data["totals"].get("spend") is None or not data.get("data_from")):
            raise PlanError("广告报表未核齐，请到店铺广告看板检查覆盖范围")
        start, end = _window(store, req.days)
        days = [(date.fromisoformat(start) + timedelta(days=i)).isoformat() for i in range(req.days)]
        if [r["date"] for r in data["trend"]] != days or data["currency"] != store["currency"]:
            raise PlanError("广告报表日期或币种与店铺不一致，请重新核验")
        return [f"领星 SP、SB、SD · {start} 至 {end} · {data['currency']} · 最早取数 {data['data_from']}",
                _metrics(data["totals"], [("impressions", "曝光"), ("clicks", "点击"), ("spend", "花费"),
                                          ("sales", "归因销售额"), ("orders", "归因订单")]),
                *(["部分对比期或配置未核齐，仅展示本期汇总。"] if data.get("errors") else [])]
    if req.kind == "promotions":
        data = await promotions_service.board([sid], horizon_days=req.days)
        if data.get("errors") or data.get("scope", {}).get("sids") != [sid]:
            raise PlanError("促销数据不完整，请在我的店铺中核对")
        freshness = data["freshness"]
        if freshness["stale"]:
            raise PlanError("促销数据超过 24 小时未同步，请核实领星助手状态")
        current = [item for item in data["items"] if item["sid"] == sid and item["phase"] == "running"]
        details = [f"- {_text(r['name'])} · 当地结束时间 {_text(r.get('end_local')) or '待核'}" for r in current[:5]]
        return [f"领星促销 · 未来 {req.days} 天 · 查询时间 {data['generated_at']}", freshness["hint"],
                _metrics(data["summary"], [("running", "进行中"), ("upcoming", "即将开始"),
                                           ("ending_24h", "24 小时内结束")]), *details]
    raise PlanError("不支持此查询")


async def read(req: ReportRequest) -> str:
    if req.kind == "sync":
        raise PlanError("对话只允许查询报表")
    try:
        with connection.checked_stores([req.sid]) as stores:
            store = stores[req.sid]
            lines = await _read_report(req, store)
            title = f"{LABELS[req.kind]} · {_text(store['name'])} · {store['code']} · SID {req.sid}"
        return "\n\n".join([title, *lines])
    except PlanError:
        raise
    except Exception:
        raise PlanError("无法核验店铺、连接或报表，请在经营分析中检查个人设置") from None


async def run_plan(encoded: str, still_current) -> str:
    """重新核对本人连接和精确店铺，按当地最近已结束的日期取数。无创建和写回上游的能力。"""
    if workspace_id() is None:
        raise PlanError("计划归属无效")
    plan = json.loads(encoded)
    req = ScheduleRequest.model_validate(plan["request"])
    if _binding() != plan["connection"]:
        raise PlanError("连接已变化，请重新选店并保存计划")
    if sync.running():
        raise PlanError("该账号已有同步或核验在进行，请稍后重试")
    async with sync.current_state().lock:
        try:
            await connection.verify_catalog()
            store = connection.personal_stores([req.sid])[req.sid]
        except ValueError:
            raise PlanError("未能核实当前账号的店铺，请核对连接与授权") from None
        if not still_current():
            raise PlanError("核验期间计划已变更，已停止执行")
        if _binding(store) != plan["binding"] or _currency(req, store) != plan["currency"]:
            raise PlanError("店铺、站点或币种已变化，请重新选店并保存计划")
        if req.kind != "sync":
            return await read(req)
        start, end = _window(store, req.days)
        batch = sync.scope.preview([req.sid], start, end, "refresh", plan["currency"], {})
    # 重新核验和预占之间不让出事件循环。沿用手动同步的单日校验、原子写入及失败保留。
    try:
        result = await sync.scheduled_batch(batch, still_current)
    except sync.ScheduledSyncError as exc:
        raise PlanError(str(exc)) from exc
    return (f"{plan['name']} · {plan['market']} · SID {req.sid} · {plan['currency']}\n\n"
            f"已同步 {start} 至 {end} 的 {result} 个完整业务日。")
