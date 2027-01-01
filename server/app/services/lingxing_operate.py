"""领星广告工单。执行和回滚均按原审批依据核对，未取得明确回执时保持待核验。"""
from __future__ import annotations


import asyncio
import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional


from app.core import hub_settings as _hs
from app.services.lingxing_ai import _review_generate, resolve, send_alert
from app.services import lingxing_data as _data
from app.services import lingxing_service as _gw

logger = logging.getLogger("seller_os.services.lingxing_operate")

PUT_SP_CAMPAIGN_ROUTE = "/basicOpen/adReport/manage/putSpCampaign"
_RISK_THRESHOLD = 0.5

# Supported write operations. All SP `put*` endpoints share one shape:
# {sid, <array>:[{<id_field>, isBaseValue:0, state?, <num_field>/budget}]}. Each
# op carries its numeric field (for magnitude guardrail + snapshot/rollback) and,
# where a read exists, the dataset to snapshot the live value before executing.
_F_STATE = {"name": "new_state", "label": "状态", "type": "select", "options": ["", "enabled", "paused"]}


def _modify_fields(id_label: str, val_label: str) -> List[Dict[str, Any]]:
    return [
        {"name": "target_id", "label": id_label, "type": "text", "required": True},
        {"name": "target_name", "label": "名称(可选)", "type": "text"},
        {"name": "new_value", "label": f"目标{val_label}", "type": "number"},
        _F_STATE,
    ]


OP_TYPES: Dict[str, Dict[str, Any]] = {
    "campaign_budget": {
        "category": "modify", "label": "广告活动·预算/启停", "route": PUT_SP_CAMPAIGN_ROUTE,
        "array": "campaigns", "id_field": "campaignId", "num_field": "daily_budget", "num_label": "日预算",
        "snapshot_dataset": "sp_campaigns", "snapshot_id": "campaign_id", "snapshot_value": "daily_budget",
        "reversible": True, "fields": _modify_fields("活动ID", "日预算"),
    },
    "keyword_bid": {
        "category": "modify", "label": "关键词·竞价/启停", "route": "/basicOpen/adReport/manage/putSpKeyword",
        "array": "keywords", "id_field": "keywordId", "num_field": "bid", "num_label": "竞价bid",
        "snapshot_dataset": "sp_keywords", "snapshot_id": "keyword_id", "snapshot_value": "bid",
        "reversible": True, "fields": _modify_fields("关键词ID", "竞价"),
    },
    "target_bid": {
        "category": "modify", "label": "定向·竞价/启停", "route": "/basicOpen/adReport/manage/putSpTarget",
        "array": "targetingClauses", "id_field": "targetId", "num_field": "bid", "num_label": "竞价bid",
        "snapshot_dataset": "sp_targets", "snapshot_id": "target_id", "snapshot_value": "bid",
        "reversible": True, "fields": _modify_fields("定向ID", "竞价"),
    },
    "adgroup_bid": {
        "category": "modify", "label": "广告组·默认竞价/启停", "route": "/basicOpen/adReport/manage/putSpAdGroup",
        "array": "adGroups", "id_field": "adGroupId", "num_field": "defaultBid", "num_label": "默认竞价",
        "snapshot_dataset": "sp_adgroups", "snapshot_id": "ad_group_id", "snapshot_value": "default_bid",
        "reversible": True, "fields": _modify_fields("广告组ID", "默认竞价"),
    },
    # --- add-type ops (create entities; reversal differs) -------------------
    "add_keyword": {
        "category": "add", "label": "加词(投放关键词)", "route": "/basicOpen/adReport/spTarget/addKeywords",
        "body_key": "keywords", "has_bid": True, "reversible": False,
        "match_options": ["EXACT", "PHRASE", "BROAD"],
        "fields": [
            {"name": "campaign_id", "label": "活动ID", "type": "text", "required": True},
            {"name": "ad_group_id", "label": "广告组ID", "type": "text", "required": True},
            {"name": "keyword_text", "label": "关键词", "type": "text", "required": True},
            {"name": "match_type", "label": "匹配", "type": "select", "options": ["EXACT", "PHRASE", "BROAD"]},
            {"name": "bid", "label": "竞价", "type": "number"},
        ],
    },
    "negate_keyword": {
        "category": "add", "label": "否词(加否定关键词)", "route": "/basicOpen/adReport/spTarget/addNegativeKeywords",
        "body_key": "negativeKeywords", "has_bid": False, "reversible": True,
        "archive_route": "/basicOpen/adReport/spTarget/archiveNegatives",
        "match_options": ["negativeExact", "negativePhrase"],
        "fields": [
            {"name": "campaign_id", "label": "活动ID", "type": "text", "required": True},
            {"name": "ad_group_id", "label": "广告组ID(空=活动级)", "type": "text"},
            {"name": "keyword_text", "label": "否定词", "type": "text", "required": True},
            {"name": "match_type", "label": "匹配", "type": "select", "options": ["negativeExact", "negativePhrase"]},
        ],
    },
}


def op_types_catalog() -> List[Dict[str, Any]]:
    return [{"key": k, "label": v["label"], "category": v["category"],
             "num_label": v.get("num_label"), "reversible": v.get("reversible", False),
             "fields": v["fields"]} for k, v in OP_TYPES.items()]

_REVIEWERS = [
    ("数据严谨派", "你是只看数据、最严谨的审核员。只有当数据充分支撑该调整、且改动幅度与依据匹配时才批准。"),
    ("魔鬼代言人", "你是风险厌恶的魔鬼代言人。先假设这个调整是有害的，竭力找出它可能造成的负面后果、被数据噪声误导的可能、以及最坏情况；只有在找不到重大风险时才勉强批准。"),
    ("业务平衡派", "你是资深运营，权衡投入产出与业务目标，判断该调整是否真正划算、是否符合常识。"),
]

_op_lock = asyncio.Lock()


# --- persistence ------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _save(t: dict, expected: Optional[str] = "reviewing", *, claim: bool = False) -> None:
    """按原状态更新。认领与同一对象查重在一次短事务内完成，绝不跨网络持锁。"""
    t["updated_at"] = _now()
    cols = ("created_at", "updated_at", "source", "status", "intent_json", "reviews_json",
            "guardrail_json", "snapshot_json", "result_json", "decided_by", "error")
    values = tuple(_j(t.get(k[:-5])) if k.endswith("_json") else t.get(k, "") for k in cols)
    conn = _gw.connect()
    try:
        with conn:
            if expected is None:
                intent = t["intent"]
                if intent.get("specialist"):
                    conn.execute("BEGIN IMMEDIATE")
                    for tid, raw in conn.execute(
                        "SELECT id,intent_json FROM lingxing_op_ticket "
                        "WHERE source=? OR status IN ('reviewing','awaiting_human','pending_verification','executing')",
                        (t["source"],),
                    ):
                        other = _record(raw)
                        if (other and str(other.get("sid")) == str(intent["sid"])
                                and _object_key(other) == _object_key(intent)):
                            raise _gw.LingXingError(f"该建议已建单或有同对象工单待处理，请核对工单 {tid}")
                conn.execute(f"INSERT INTO lingxing_op_ticket (id,{','.join(cols)}) "
                             f"VALUES (?,{','.join('?' for _ in cols)})", (t["id"], *values))
                return
            if claim:
                conn.execute("BEGIN IMMEDIATE")
                intent = t["intent"]
                history = _history(conn, intent["sid"], _cool_days(), exclude=t["id"])
                if _object_key(intent) in history:
                    raise _gw.LingXingError("同一对象仍在冷却期、提交中或待核验，未重复发送")
            cur = conn.execute("UPDATE lingxing_op_ticket SET " + ",".join(k + "=?" for k in cols)
                               + " WHERE id=? AND status=?", (*values, t["id"], expected))
            if cur.rowcount != 1:
                raise _gw.LingXingError("工单已被处理，请刷新查看原结果")
    finally:
        conn.close()


def _record(raw) -> Optional[dict]:
    try:
        obj = json.loads(raw) if raw else None
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


def _reviews_pass(rows) -> bool:
    return isinstance(rows, list) and len(rows) == 3 and all(
        isinstance(r, dict) and r.get("approve") is True
        and type(r.get("risk_score")) in (int, float) and 0 <= r["risk_score"] <= _RISK_THRESHOLD
        for r in rows)


def _present(t: dict) -> dict:
    t["fast_lane"] = (t.get("guardrail") or {}).get("fast_lane")
    if t.get("status") == "executing":
        t.update(status="pending_verification", legacy_execution=True)
        t["error"] = t.get("error") or "旧工单执行结果不明，请核对原回执，禁止重复提交"
    fast = t.get("fast_lane") or {}
    reviews = t.get("reviews") or {}
    rows = reviews.get("reviews")
    if isinstance(fast, dict) and fast.get("eligible") is True and fast.get("reason"):
        text = fast["reason"] if t["status"] == "awaiting_human" else "小幅止血动作，免 AI 复核"
    elif isinstance(rows, list) and len(rows) == 3 and all(isinstance(r, dict) for r in rows):
        text = "三重复核通过" if reviews.get("approved") is True and _reviews_pass(rows) else "三重复核未通过"
    elif t["status"] == "reviewing":
        text = "复核中"
    else:
        text = "复核记录不足"
    t["review_label"] = text
    t["status_label"] = {
        "pending_verification": "待核验", "executed": "已执行", "rolled_back": "已回滚",
        "rollback_failed": "回滚失败", "failed": "失败", "guardrail_blocked": "护栏拦截",
        "reviewing": "复核中", "review_rejected": "复核否决", "rejected": "已驳回",
        "awaiting_human": "待确认",
        "verified_applied": "人工核验已生效", "verified_not_applied": "人工核验未生效",
    }.get(t["status"], t["status"])
    op = OP_TYPES.get((t.get("intent") or {}).get("op_type"), {})
    t["can_rollback"] = bool(t["status"] == "executed" and op.get("reversible")
                             and (t.get("snapshot") or {}).get("profile_id")
                             and (t.get("result") or {}).get("completed_at"))
    return t


def _j(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str) if v is not None else ""


def list_tickets(limit: int = 50) -> List[Dict[str, Any]]:
    """最近的 limit 张加上所有待确认和未核验请求，避免旧工单锁住对象后无处处理。"""
    conn = _gw.connect()
    try:
        cur = conn.execute(
            "SELECT id,created_at,updated_at,source,status,intent_json,guardrail_json,reviews_json,decided_by,error "
            "FROM lingxing_op_ticket WHERE status IN ('pending_verification','executing','awaiting_human') "
            "OR id IN (SELECT id FROM lingxing_op_ticket ORDER BY created_at DESC LIMIT ?) "
            "ORDER BY created_at DESC", (int(limit),))
        cols = [c[0] for c in cur.description]
        out = []
        for r in cur.fetchall():
            d = dict(zip(cols, r))
            for key in ("intent", "guardrail", "reviews"):
                d[key] = _record(d.pop(key + "_json"))
            _present(d)
            del d["reviews"], d["guardrail"], d["can_rollback"]
            out.append(d)
        return out
    finally:
        conn.close()


def get_ticket(tid: str) -> Optional[Dict[str, Any]]:
    conn = _gw.connect()
    try:
        cur = conn.execute("SELECT * FROM lingxing_op_ticket WHERE id=?", (tid,))
        row = cur.fetchone()
        if not row:
            return None
        cols = [c[0] for c in cur.description]
        d = dict(zip(cols, row))
    finally:
        conn.close()
    for k in ("intent", "reviews", "guardrail", "snapshot", "result"):
        d[k] = _record(d.pop(k + "_json"))
    return _present(d)


# --- operate switch ---------------------------------------------------------
_MAX_TTL_MINUTES = 7 * 24 * 60


def enable_operate(ttl_minutes: Optional[int] = None) -> Dict[str, Any]:
    """打开写开关。ttl_minutes：None 用系统默认（2 小时）；0 = 一直开着直到手动关；其余按分钟。"""
    if ttl_minutes is None:
        ttl = int(_hs.get("lingxing_operate_ttl_minutes") or 120)
    else:
        ttl = max(0, min(int(ttl_minutes), _MAX_TTL_MINUTES))
    exp = "" if ttl == 0 else (datetime.now(timezone.utc) + timedelta(minutes=ttl)).isoformat()
    # re-enabling acknowledges + clears any tripped circuit breaker
    _hs.save({"lingxing_operate_enabled": True, "lingxing_operate_expires_at": exp,
              "lingxing_circuit_reason": ""})
    return _gw.status()


def disable_operate() -> Dict[str, Any]:
    _hs.save({"lingxing_operate_enabled": False, "lingxing_operate_expires_at": ""})
    return _gw.status()


def _cool_days() -> int:
    days = _hs.get("lingxing_cooldown_days", 7)
    return int(days if days is not None else 7)


def _object_key(intent: dict) -> tuple:
    op = intent.get("op_type")
    if op in ("add_keyword", "negate_keyword"):
        return (op, str(intent.get("campaign_id")), str(intent.get("ad_group_id") or ""),
                _text_key(intent.get("keyword_text") or ""), str(intent.get("match_type")).casefold())
    return (op, str(intent.get("target_id")))


def _history(conn, sid: Any, days: int, *, exclude: str = "") -> dict:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    out = {}
    for status, raw, result, updated in conn.execute(
        "SELECT status,intent_json,result_json,updated_at FROM lingxing_op_ticket "
        "WHERE id<>? AND status IN ('executed','rolled_back','rollback_failed','executing','pending_verification',"
        "'verified_applied','verified_not_applied')",
        (exclude,),
    ):
        intent = _record(raw)
        if not intent or not intent.get("sid"):
            raise _gw.LingXingError("有执行记录缺少店铺依据，无法核对冷却期")
        if str(intent["sid"]) != str(sid):
            continue
        receipt = _record(result) or {}
        if status == "verified_not_applied":
            if receipt.get("action") == "execute":
                continue
            # 回滚未生效时仍以原执行为准。旧单动作缺失，保守从核验开始冷却。
            status = "rollback_failed"
        if status == "verified_applied":
            status, receipt = "executed", {}  # 从人工核验时间起冷却，不构造成功回执。
        if status == "rollback_failed":
            receipt = receipt.get("prev") or {}  # 回滚被拒绝，原操作仍然有效。
        stamp = receipt.get("completed_at") or updated
        if status in ("executed", "rolled_back", "rollback_failed"):
            # 旧记录只保留最后更新时间，用它保守判断，绝不用建单时间缩短冷却。
            try:
                if days <= 0 or datetime.fromisoformat(stamp) < cutoff:
                    continue
            except (ValueError, TypeError):
                stamp = "时间待核"
        out[_object_key(intent)] = stamp or "待核验"
    return out


def _recently_touched_sync(sid: Any, days: int) -> dict:
    conn = _gw.connect()
    try:
        return _history(conn, sid, days)
    finally:
        conn.close()


# --- deterministic guardrails ----------------------------------------------
def check_guardrails(intent: Dict[str, Any], *, rollback: bool = False) -> Dict[str, Any]:
    cfg = _hs.load()
    checks: List[Dict[str, Any]] = []

    # 说明是给人看的：英文代号（negativeExact、paused）翻成中文再写进去
    match_cn = {"EXACT": "精确", "PHRASE": "词组", "BROAD": "广泛", "negativeExact": "否定精确", "negativePhrase": "否定词组"}
    state_cn = {"enabled": "启用", "paused": "暂停", "archived": "归档"}

    def add(name: str, ok: bool, detail: str = ""):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    # store scope (empty whitelist = nothing writable — fail closed)
    scope = str(cfg.get("lingxing_scope_stores") or "").replace("，", ",")
    allowed = {s.strip() for s in scope.split(",") if s.strip()}
    sid = str(intent.get("sid"))
    add("store_scope", bool(allowed) and sid in allowed,
        "店铺在白名单" if (allowed and sid in allowed) else
        ("可写店铺白名单为空，默认禁止所有写操作" if not allowed else f"店铺 {sid} 不在白名单"))

    op = OP_TYPES.get(intent.get("op_type") or "")
    add("op_type_known", bool(op), op["label"] if op else f"未知操作类型 {intent.get('op_type')}")

    if op and op["category"] == "add":
        kw = (intent.get("keyword_text") or "").strip()
        add("keyword_present", bool(kw), f"词「{kw}」" if kw else "缺少词")
        add("campaign_present", bool(intent.get("campaign_id")),
            "有活动 ID" if intent.get("campaign_id") else "缺少活动 ID")
        if op.get("has_bid") and intent.get("bid") is not None:
            bid = _amount(intent["bid"])
            cap = float(cfg.get("lingxing_bid_ceiling") or 0)
            add("bid_bounds", bid >= Decimal(str(cfg.get("lingxing_bid_floor") or .02))
                and (not cap or bid <= Decimal(str(cap))), "核对加词竞价上下限")
        mt = intent.get("match_type")
        add("match_type_valid", mt in op["match_options"], f"匹配方式 {match_cn.get(str(mt), mt)}")
    else:
        nf = op["num_field"] if op else "daily_budget"
        nlabel = op["num_label"] if op else "数值"
        max_pct = float(cfg.get("lingxing_max_change_pct") or 20)
        change = intent.get("change") or {}
        before = intent.get("before") or {}
        pct_ok, pct_detail = True, f"无{nlabel}变更"
        if change.get(nf) is not None:
            try:
                old, new = _amount(before.get(nf)), _amount(change[nf])
                pct = abs(new - old) / old * 100 if old else 999
                pct_ok = pct <= Decimal(str(max_pct))
                pct_detail = f"{nlabel}幅度 {pct:.1f}% ≤ {max_pct}%" if pct_ok else f"{nlabel}幅度 {pct:.1f}% 超过上限 {max_pct}%"
            except (TypeError, ValueError, ZeroDivisionError, _gw.LingXingError):
                pct_ok, pct_detail = False, "无法计算幅度"
        add("change_magnitude", pct_ok, pct_detail)
        nv = change.get(nf)
        add("value_positive", nv is None or float(nv) > 0, "" if nv is None else f"新{nlabel} {nv}")
        ns = change.get("state")
        add("state_valid", ns is None or ns in ("enabled", "paused"), "" if ns is None else f"状态改为 {state_cn.get(str(ns), ns)}")
        # bid floor/ceiling (ad guardrail)
        if op and nf in ("bid", "defaultBid") and nv is not None:
            try:
                floor = float(cfg.get("lingxing_bid_floor") or 0.02)
                ceil = float(cfg.get("lingxing_bid_ceiling") or 0)
                bok = (float(nv) >= floor) and (ceil <= 0 or float(nv) <= ceil)
                add("bid_bounds", bok, f"竞价 {nv}，允许 {floor} ~ {ceil or '不设上限'}")
            except (TypeError, ValueError):
                add("bid_bounds", False, "竞价不是有效数字")

    # cooldown — don't re-touch the same entity within N days (anti-thrash)
    cool_days = _cool_days()
    tkey = str(intent.get("target_id") or intent.get("keyword_text") or "")
    if intent.get("specialist") and not rollback:
        from app.services import lingxing_advice as advice
        basis = intent["specialist"]
        try:
            ratio, source = advice.target_for(cfg, int(intent["sid"]), basis["family"]["parent"])
            same = (ratio is not None and ratio == basis["target_acos"]
                    and source == basis.get("target_source", "通用")
                    and advice.wait_days(cfg) == basis["lag"]
                    and ("days" not in basis or cfg.get("lingxing_auto_report_days") == basis["days"])
                    and cfg.get("lingxing_profit_floor", 0) == basis.get("profit_floor", 0))
        except (KeyError, ValueError, TypeError):
            same = False
        add("policy", same, "目标和等待期一致" if same else "目标或等待期已变化，请重新分析并核对毛利率下限和天数")
        add("trial", cfg.get("lingxing_profit_trial") is not True, "仅试用时禁止建单或执行专员工单")
        add("variants", bool(basis.get("variants")), "旧建议缺少投放变体依据，请重新分析")
        add("human", cfg.get("lingxing_operate_require_human") is True,
            "专员工单只允许在逐项确认档执行")
    if tkey and not rollback:
        hit = _recently_touched_sync(intent.get("sid"), cool_days).get(_object_key(intent))
        add("cooldown", hit is None,
            f"对象仍在冷却期或待核验（{hit[:10]}）" if hit else f"近{cool_days}天未重复操作")

    ok = all(c["ok"] for c in checks)
    return {"ok": ok, "checks": checks}


# --- triple independent review ---------------------------------------------
def _parse_review(text: str) -> Dict[str, Any]:
    t = text.strip()
    m = re.search(r"\{.*\}", t, re.DOTALL)
    if m:
        t = m.group(0)
    try:
        obj = json.loads(t)
        score = obj.get("risk_score")
        if type(score) not in (int, float) or not 0 <= score <= 1:
            raise ValueError("风险值无效")
        return {"approve": obj.get("approve") is True,
                "risk_score": float(score),
                "reasons": str(obj.get("reasons", ""))[:600]}
    except Exception:
        return {"approve": False, "risk_score": 1.0, "reasons": "复核响应解析失败（fail-closed 视为不通过）"}


async def _one_review(persona: str, framing: str, intent: Dict[str, Any],
                      provider: str = "global") -> Dict[str, Any]:
    prompt = f"""{framing}

待审操作（仅审核，不要执行）：
{json.dumps(intent, ensure_ascii=False, indent=1)}

请严格对照下述「优化方法论/规则」，逐条审视该操作是否成立、风险多大（数据不足 → 否决）：
────────
{_hs.get("lingxing_rules_doc") or ""}
────────
若 intent 带 opt(规则依据/指标)，核对规则是否被正确应用、阈值是否真的达到。

只输出 JSON：{{"approve": true/false, "risk_score": 0~1, "reasons": "中文理由"}}
approve=是否批准；risk_score=重大风险概率(越高越危险)；理由要具体、点名关键指标。"""
    used = resolve(provider)
    try:
        r = _parse_review(await _review_generate(provider, prompt))
    except Exception as e:  # noqa: BLE001 —— 复核人不在就是没复核过，按不通过处理，不换别的模型顶替
        r = {"approve": False, "risk_score": 1.0, "reasons": f"复核模型不可用：{e}（按不通过处理）"}
        used = "none"
    r["reviewer"] = persona
    r["provider"] = used
    return r


async def review_intent(intent: Dict[str, Any]) -> Dict[str, Any]:
    provs = str(_hs.get("lingxing_review_providers") or "global,global,global").replace("，", ",").split(",")
    # the three personas are independent by design — run them concurrently
    tasks = []
    for i, (persona, framing) in enumerate(_REVIEWERS):
        prov = (provs[i].strip() if i < len(provs) and provs[i].strip() else "global")
        tasks.append(_one_review(persona, framing, intent, prov))
    reviews = list(await asyncio.gather(*tasks))
    approved = _reviews_pass(reviews)
    return {"approved": approved, "reviews": reviews,
            "max_risk": max(r["risk_score"] for r in reviews)}


# --- ticket lifecycle -------------------------------------------------------
# --- 直调「快车道」 ----------------------------------------------------------
# 驾驶舱要能顺手改一个预算/竞价。走完整的三重 LLM 复核要十几秒，那就没人会用，
# 于是运营又回到亚马逊后台去改 —— 一个没人用的安全流程，安全性等于零。
#
# 所以给**小幅止血动作**开一条快车道：跳过 LLM 复核，直接进"等人确认"。
# 三条约束是硬的，写在代码里，任何调用方都绕不过：
#
#   ① **方向必须是止血**：数值只能调小，状态只能转 paused。
#      放量（提预算 / 加 bid / enable）永远走全复核 —— 花钱的方向上，
#      慢十几秒不算代价。
#   ② **幅度 ≤ fast_lane_max_pct**（默认 15%）。
#   ③ **只在「逐项确认」档生效**。自主执行档下没有人看着，复核就是最后一道闸，
#      那时候省掉它等于无人监督地改线上数据。
#
# 没被跳过的只有确定性护栏（check_guardrails）和人工确认 —— 这两道**一道没少**，
# 回滚快照照常在执行前抓。
_STANCH_STATE = "paused"


def fast_lane_decision(intent: Dict[str, Any]) -> Dict[str, Any]:
    """判断这个意图能不能免 LLM 复核。返回 {eligible, reason, checks}。"""
    checks: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> bool:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    if intent.get("specialist"):
        return {"eligible": False, "reason": "专员建议必须完整复核并由本人确认", "checks": []}
    cfg = _hs.load()
    ok = add("switch", bool(cfg.get("lingxing_fast_lane_enabled")),
             "快车道已开启" if cfg.get("lingxing_fast_lane_enabled") else "快车道未开启（默认关）")
    # ③ 只在「逐项确认」档生效
    ok = add("human_gate", bool(cfg.get("lingxing_operate_require_human", True)),
             "逐项确认档，人还在闸口上" if cfg.get("lingxing_operate_require_human", True)
             else "自主执行档：无人确认时不能再省掉复核") and ok

    op = OP_TYPES.get(intent.get("op_type") or "")
    ok = add("op_supported", bool(op) and op["category"] != "add",
             "改数值/状态类操作" if (op and op["category"] != "add")
             else "加词/否词不走快车道（没有幅度可度量）") and ok
    if not op or op["category"] == "add":
        return {"eligible": False, "reason": "操作类型不支持快车道", "checks": checks}

    nf = op["num_field"]
    change = intent.get("change") or {}
    before = intent.get("before") or {}
    new_state = change.get("state")

    # ① 方向必须是止血
    direction_ok, direction_detail = False, "没有可判定方向的改动"
    if new_state and new_state != _STANCH_STATE:
        direction_ok, direction_detail = False, f"状态改为 {new_state} 属于放量，走全复核"
    elif change.get(nf) is not None and before.get(nf) not in (None, ""):
        try:
            old, new = _amount(before.get(nf)), _amount(change[nf])
            direction_ok = new < old
            direction_detail = (f"{op['num_label']} {old} → {new}（调小，止血）" if direction_ok
                                else f"{op['num_label']} {old} → {new}（不是调小）")
        except (TypeError, ValueError, _gw.LingXingError):
            direction_ok, direction_detail = False, "数值无法比较"
    elif new_state == _STANCH_STATE:
        direction_ok, direction_detail = True, "暂停投放（止血）"
    elif change.get(nf) is not None:
        direction_ok, direction_detail = False, "拿不到当前值，无法确认是调小"
    ok = add("stanch_direction", direction_ok, direction_detail) and ok

    # ② 幅度封顶
    max_pct = float(cfg.get("lingxing_fast_lane_max_pct") or 15)
    pct_ok, pct_detail = True, "仅状态变更，无幅度"
    if change.get(nf) is not None and before.get(nf):
        try:
            old, new = _amount(before.get(nf)), _amount(change[nf])
            pct = abs(new - old) / old * 100 if old else 999
            pct_ok = pct <= Decimal(str(max_pct))
            pct_detail = f"幅度 {pct:.1f}% {'≤' if pct_ok else '>'} 上限 {max_pct:g}%"
        except (TypeError, ValueError, ZeroDivisionError, _gw.LingXingError):
            pct_ok, pct_detail = False, "无法计算幅度"
    ok = add("magnitude", pct_ok, pct_detail) and ok

    failed = [c["detail"] for c in checks if not c["ok"]]
    return {
        "eligible": bool(ok),
        "reason": "小幅止血动作，免 AI 复核，仍需你点确认" if ok else "；".join(failed),
        "checks": checks,
        "max_pct": max_pct,
    }


def _verdict_status(reviewed_ok: bool, guard_ok: bool) -> str:
    if not guard_ok:
        return "guardrail_blocked"
    if not reviewed_ok:
        return "review_rejected"
    return "awaiting_human"


def _id(value: Any) -> str:
    raw = str(value)
    if not raw.isascii() or not raw.isdecimal() or raw.startswith("0"):
        raise _gw.LingXingError("缺少有效的广告对象编号")
    return raw


def _amount(value: Any) -> Decimal:
    try:
        n = Decimal(str(value))
        if n.is_finite() and 0 < n < Decimal("1e24"):
            return n
    except InvalidOperation:
        pass
    raise _gw.LingXingError("金额缺失或无效，未执行")


def _text_key(text: str) -> str:
    return text.strip().casefold()


async def _current_value(intent: Dict[str, Any], *, rollback: bool = False) -> Dict[str, Any]:
    """只接受完整新批次。找不到对象或不能唯一确认归属时不得使用建单旧值。"""
    sid = int(_id(intent["sid"]))
    stores, _ = await _data.campaign_stores([sid], caller="ticket", force=True)
    store = stores.get(sid)
    if not store or not all(store.get(k) for k in ("seller_id", "marketplace_id", "currency", "erp_account")):
        raise _gw.LingXingError("无法核实当前店铺和站点")
    op = OP_TYPES[intent["op_type"]]
    live = {k: str(store[k]) for k in ("sid", "erp_account", "marketplace_id", "currency")}
    live["seller"] = hashlib.sha256(str(store["seller_id"]).encode()).hexdigest()

    async def read(dataset):
        return await _data.ad_config(store, dataset, "ticket", force=True)

    def bind(row, *fields):
        if not row or row.get("state") not in ("enabled", "paused"):
            raise _gw.LingXingError("对象不存在或状态无法核实")
        for key in ("profile_id", "campaign_id", *fields):
            value = _id(row.get(key))
            if live.setdefault(key, value) != value or (
                    intent.get(key) is not None and str(intent[key]) != value):
                raise _gw.LingXingError("广告账号、活动或广告组归属不符，需重新复核")

    if op["category"] == "modify":
        tid = _id(intent["target_id"])
        row = (await read(op["snapshot_dataset"])).get(tid)
        bind(row, *(() if op["snapshot_dataset"] == "sp_campaigns" else ("ad_group_id",)))
        if _id(row[op["snapshot_id"]]) != tid:
            raise _gw.LingXingError("目标编号不符")
        nf = op["num_field"]
        value = row.get(op["snapshot_value"])
        _amount(value)
        live.update(target_id=tid, state=row["state"])
        live[nf] = value
        if intent.get("specialist"):
            from app.services import lingxing_profit
            await lingxing_profit.verify_products(store, intent)
            if not rollback:
                lingxing_profit.check_family(store, intent["specialist"])
        return live

    cid = _id(intent["campaign_id"])
    campaign = (await read("sp_campaigns")).get(cid)
    bind(campaign)
    live["campaign_state"] = campaign["state"]
    negative = intent["op_type"] == "negate_keyword"
    gid = intent.get("ad_group_id")
    if gid:
        group = (await read("sp_adgroups")).get(_id(gid))
        bind(group, "ad_group_id")
        live["group_state"] = group["state"]
    elif not negative or not intent.get("campaign_level"):
        raise _gw.LingXingError("缺少广告组，不能扩大到整个活动")
    dataset = "sp_negative_keywords" if negative else "sp_keywords"
    text, match = ("negative_text", "negative_match_type") if negative else ("keyword_text", "match_type")
    for target_id, row in (await read(dataset)).items():
        if str(row["profile_id"]) != live["profile_id"]:
            raise _gw.LingXingError("广告账号不一致")
        if str(row["campaign_id"]) != cid or str(row.get("ad_group_id") or "0") != str(gid or "0"):
            continue
        if not all(isinstance(row.get(k), str) and row[k].strip() for k in (text, match, "state")):
            raise _gw.LingXingError("无法核实同范围已有投放")
        if (row["state"] != "archived" and _text_key(row[text]) == _text_key(intent["keyword_text"])
                and row[match].casefold() == intent["match_type"].casefold()):
            if "existing_id" in live:
                raise _gw.LingXingError("存在多个相同投放，无法唯一核实")
            live.update(existing_id=target_id, state=row["state"])
    return live


async def _refresh_live_before(intent: Dict[str, Any]) -> None:
    live = await _current_value(intent)
    if live.get("existing_id"):
        raise _gw.LingXingError("相同范围已有该词和匹配方式，无需重复提交")
    old = intent.get("before") or {}
    change = intent.get("change") or {}
    nf = OP_TYPES[intent["op_type"]].get("num_field")
    if nf:
        if (old.get(nf) is not None and _amount(old[nf]) != _amount(live[nf])) or (
                old.get("state") and old["state"] != live["state"]):
            raise _gw.LingXingError(f"建单依据变化，原值 {old.get(nf)}，现值 {live[nf]}，请按现值重新建单")
        if nf in change:
            intent["change_pct"] = round(float((_amount(change[nf]) / _amount(live[nf]) - 1) * 100), 1)
    intent["before"] = live


async def _process_ticket(tid: str) -> None:
    """Background pipeline for a fresh ticket: live-before refresh → guardrails
    → triple review → verdict. Runs after create_ticket() has already returned,
    so the HTTP caller never blocks on LLM latency."""
    t = get_ticket(tid)
    if not t or t.get("status") != "reviewing":
        return
    intent = t["intent"] or {}
    try:
        await _refresh_live_before(intent)
        t["intent"] = intent
        guard = check_guardrails(intent)
        t["guardrail"] = guard
        if not guard["ok"]:
            # hard-blocked by code — no point spending LLM reviews
            t["status"] = "guardrail_blocked"
            _save(t)
            return
        fast = fast_lane_decision(intent)
        guard["fast_lane"] = fast
        _save(t)
        if fast["eligible"]:
            # 护栏已过 + 方向是止血 + 幅度小 + 还得人点确认 → 不再花十几秒过 LLM。
            t["reviews"] = None
            t["status"] = "awaiting_human"
            _save(t)
            return
        rev = await review_intent(intent)
        t["reviews"] = rev
        t["status"] = _verdict_status(rev["approved"], guard["ok"])
        _save(t)
    except _gw.LingXingError as exc:
        t.update(status="guardrail_blocked", error=str(exc))
        _save(t)
    except Exception as e:  # noqa: BLE001 — never leave a ticket stuck in reviewing
        t["status"] = "failed"
        t["error"] = f"复核流程异常：{e}"
        _save(t)


_reviews_in_progress: Dict[str, asyncio.Task] = {}
_REVIEW_WAIT_SECONDS = 90


def automatic_execution_enabled() -> bool:
    return _hs.get("lingxing_operate_require_human", True) is False and _gw.is_operate_active()


async def wait_for_review(tid: str) -> Optional[dict]:
    """只等本次建单启动的复核。超时后复核可继续，不能后台补执行。"""
    task = _reviews_in_progress.get(tid)
    if task:
        done, _ = await asyncio.wait([task], timeout=_REVIEW_WAIT_SECONDS)
        if not done or task.cancelled() or task.exception():
            return None
    return get_ticket(tid)


async def create_ticket(intent: Dict[str, Any], source: str = "manual") -> Dict[str, Any]:
    """Create a ticket and kick its review pipeline in the background.
    Returns immediately with status ``reviewing``; guardrails + triple review
    update it to awaiting_human / guardrail_blocked / review_rejected. Nothing
    executes here."""
    if intent.get("specialist"):
        # 配置未齐时保留原建议。建单后的复核和发送前检查仍独立执行。
        failed = [c["detail"] for c in check_guardrails(intent)["checks"] if not c["ok"]]
        if failed:
            raise _gw.LingXingError("尚未建单，请先核对目标与审批设置。" + "，".join(failed))
    t: Dict[str, Any] = {
        "id": uuid.uuid4().hex[:12], "created_at": _now(), "source": source,
        "status": "reviewing", "intent": intent, "reviews": None, "guardrail": None,
        "snapshot": None, "result": None, "decided_by": "", "error": "",
        "fast_lane": None,
    }
    _save(t, expected=None)
    tid = t["id"]
    task = asyncio.create_task(_process_ticket(tid), name=f"lingxing-ticket-{tid}")
    _reviews_in_progress[tid] = task
    task.add_done_callback(lambda _: _reviews_in_progress.pop(tid, None))
    return t


async def create_tickets_from_run(run_id: str) -> Dict[str, Any]:
    from app.services import lingxing_automation as _auto
    run = _auto.get_run(run_id)
    if not run:
        raise _gw.LingXingError("未找到该分析运行")
    if (run.get("scope") or {}).get("specialist"):
        raise _gw.LingXingError("请在商品盈利管理专员的报告中逐条选择建议并建单复核")
    max_ops = int(_hs.get("lingxing_max_ops_per_run") or 10)
    created = []
    for p in (run.get("proposals") or [])[:max_ops]:
        action = p.get("action")
        if action in (None, "keep"):
            continue
        change: Dict[str, Any] = {}
        prop = p.get("proposed") or {}
        if action in ("increase_budget", "decrease_budget") and prop.get("daily_budget") is not None:
            change["daily_budget"] = prop["daily_budget"]
        if action in ("pause", "enable"):
            change["state"] = "paused" if action == "pause" else "enabled"
        if not change:
            continue
        intent = {
            "op_type": "campaign_budget", "op_label": OP_TYPES["campaign_budget"]["label"],
            "sid": p.get("sid"), "target_id": str(p.get("campaign_id")),
            "target_name": p.get("campaign_name"),
            "change": change, "before": p.get("current") or {},
            "change_pct": p.get("change_pct"), "rationale": p.get("rationale"),
            "source_proposal": p,
        }
        created.append(await create_ticket(intent, source=f"run:{run_id}"))
    return {"created": len(created), "tickets": [t["id"] for t in created]}


def build_body(intent: Dict[str, Any]) -> Dict[str, Any]:
    """Construct the request body for any supported op type."""
    op = OP_TYPES.get(intent.get("op_type") or "")
    if not op:
        raise _gw.LingXingError(f"未知操作类型: {intent.get('op_type')}")
    if op["category"] == "add":
        item: Dict[str, Any] = {
            "campaignId": str(intent["campaign_id"]),
            "keyword": intent["keyword_text"],
            "matchType": intent["match_type"], "state": "ENABLED",
        }
        if intent.get("ad_group_id"):
            item["adGroupId"] = str(intent["ad_group_id"])
        if op.get("has_bid") and intent.get("bid") is not None:
            item["bid"] = float(intent["bid"])
        return {"sid": int(intent["sid"]), op["body_key"]: [item]}
    ch = intent.get("change") or {}
    nf = op["num_field"]
    item: Dict[str, Any] = {op["id_field"]: int(intent["target_id"]), "isBaseValue": 0}
    if ch.get("state"):
        item["state"] = ch["state"]
    if ch.get(nf) is not None:
        if nf == "daily_budget":  # campaign budget is a nested object
            item["budget"] = {"budgetType": "DAILY", "budget": float(ch[nf])}
        else:                      # keyword/target bid, adgroup defaultBid
            item[nf] = float(ch[nf])
    return {"sid": int(intent["sid"]), op["array"]: [item]}


async def create_manual_ticket(payload: Dict[str, Any], source: str = "manual") -> Dict[str, Any]:
    """Build a ticket from a hand-entered operation (any supported op type).

    ``source`` 标明工单从哪来（自动化页的环节按它数「待人工」，例如 ``auto:neg_cleanup``）。"""
    op_type = payload.get("op_type")
    op = OP_TYPES.get(op_type or "")
    if not op:
        raise _gw.LingXingError(f"不支持的操作类型: {op_type}")
    if not payload.get("sid"):
        raise _gw.LingXingError("缺少 sid")

    if op["category"] == "add":
        kw = (payload.get("keyword_text") or "").strip()
        if not payload.get("campaign_id") or not kw:
            raise _gw.LingXingError("加词/否词需 活动ID + 词")
        intent: Dict[str, Any] = {
            "op_type": op_type, "op_label": op["label"], "sid": payload["sid"],
            "campaign_id": str(payload["campaign_id"]),
            "ad_group_id": str(payload["ad_group_id"]) if payload.get("ad_group_id") else None,
            "keyword_text": kw, "match_type": payload.get("match_type") or op["match_options"][0],
            "target_name": kw, "rationale": payload.get("rationale") or "(人工新建)",
        }
        if payload.get("profile_id") is not None:
            intent["profile_id"] = str(payload["profile_id"])
        if op_type == "negate_keyword" and not intent["ad_group_id"]:
            intent["campaign_level"] = source == "manual" and not payload.get("opt")
        if op.get("has_bid") and payload.get("bid") not in (None, ""):
            intent["bid"] = float(payload["bid"])
        if payload.get("opt"):
            intent["opt"] = payload["opt"]
        return await create_ticket(intent, source=source)

    nf = op["num_field"]
    if not payload.get("target_id"):
        raise _gw.LingXingError("缺少 目标ID")
    change: Dict[str, Any] = {}
    before: Dict[str, Any] = {}
    if payload.get("new_value") not in (None, ""):
        change[nf] = float(payload["new_value"])
    if payload.get("new_state"):
        change["state"] = payload["new_state"]
    if payload.get("cur_value") not in (None, ""):
        before[nf] = float(payload["cur_value"])
    if payload.get("cur_state"):
        before["state"] = payload["cur_state"]
    if not change:
        raise _gw.LingXingError("未指定任何改动（数值或状态）")
    # NOTE: the LIVE current value is fetched in the background pipeline
    # (_refresh_live_before) so ticket creation stays instant; the hand-typed
    # value below is only the provisional display until then.
    change_pct = None
    if change.get(nf) is not None and before.get(nf):
        try:
            change_pct = round((float(change[nf]) - float(before[nf])) / float(before[nf]) * 100, 1)
        except (TypeError, ValueError, ZeroDivisionError, _gw.LingXingError):
            change_pct = None
    intent = {
        "op_type": op_type, "op_label": op["label"], "sid": payload["sid"],
        "target_id": str(payload["target_id"]), "target_name": payload.get("target_name") or str(payload["target_id"]),
        "change": change, "before": before, "change_pct": change_pct,
        "rationale": payload.get("rationale") or "(人工新建)",
    }
    for field in ("campaign_id", "ad_group_id", "profile_id"):
        if payload.get(field) not in (None, ""):
            intent[field] = str(payload[field])
    if payload.get("opt"):
        intent["opt"] = payload["opt"]
    return await create_ticket(intent, source=source)


async def create_tickets_batch(payloads: List[Dict[str, Any]],
                               source: str = "manual") -> Dict[str, Any]:
    """Create many tickets at once (e.g. selected optimizer candidates). Each
    ticket's review pipeline runs in the background; invalid payloads are
    collected instead of failing the whole batch."""
    created: List[str] = []
    errors: List[Dict[str, Any]] = []
    if len(payloads or []) > 50:
        raise _gw.LingXingError("一次最多创建 50 张工单，本批未创建")
    for i, p in enumerate(payloads or []):
        try:
            t = await create_manual_ticket(dict(p), source=source)
            created.append(t["id"])
        except _gw.LingXingError as e:
            errors.append({"index": i, "error": str(e),
                           "target": p.get("target_name") or p.get("keyword_text") or p.get("target_id")})
    return {"created": len(created), "tickets": created, "errors": errors}


def _actor(who: str) -> str:
    if who not in ("human", "human-batch"):
        return who
    from app.core.security import current_user

    user = current_user.get() or {}
    uid = user.get("id")
    if not uid or user.get("role") != "admin":
        raise _gw.LingXingError("未核实当前登录用户，不能确认工单")
    return f"{who}:{uid}"


def _gate(who: str) -> None:
    if not _gw.is_operate_active():
        raise _gw.LingXingError("操作开关未开启（或已超时失效）")
    if who not in ("human", "human-batch") and _hs.get("lingxing_operate_require_human", True):
        raise _gw.LingXingError("当前是「逐项确认」档，必须由人确认。系统配置中的「自主执行」档才允许自动确认。")


def _check_approval(t: dict, live: dict) -> None:
    intent = t["intent"]
    before = intent.get("before") or {}
    if not before.get("profile_id") or (t.get("guardrail") or {}).get("ok") is not True:
        raise _gw.LingXingError("缺少原复核依据，请重新建单复核")
    if (t.get("fast_lane") or {}).get("eligible") is True:
        if not fast_lane_decision(intent)["eligible"]:
            raise _gw.LingXingError("免复核条件已变化，请重新复核")
    else:
        reviews = t.get("reviews") or {}
        rows = reviews.get("reviews") or []
        if reviews.get("approved") is not True or not _reviews_pass(rows):
            raise _gw.LingXingError("缺少完整复核结果，请重新复核")
    nf = OP_TYPES[intent["op_type"]].get("num_field")
    if not nf:
        if live != before:
            raise _gw.LingXingError("投放范围、已有词或状态变化，请重新核实")
        return
    if before.keys() != live.keys() or any(
            live.get(key) != value for key, value in before.items() if key not in (nf, "state")):
        raise _gw.LingXingError("账号、店铺或广告归属变化，请重新建单复核")
    old, now = _amount(before.get(nf)), _amount(live.get(nf))
    change = intent["change"]
    if all((now == _amount(val) if key == nf else live.get(key) == val) for key, val in change.items()):
        raise _gw.LingXingError("当前已是拟改值，无需执行，不能据此确认本单成功")
    if old != now or before["state"] != live["state"]:
        msg = f"原值 {old} → 现值 {now}，状态 {before['state']} → {live['state']}"
        if nf in change:
            goal = _amount(change[nf])
            msg += f"，拟改 {goal}，原计划 {(goal/old-1):+.2%}，现为 {(goal/now-1):+.2%}"
        raise _gw.LingXingError(msg + "。已停止，请按现值重新建单并复核")


def _receipt(intent: dict, response: Any, archive_id: str = "") -> tuple:
    """一张工单只发一个对象。总码、HTTP 状态或仅有请求编号均不能证明成功。"""
    pending = ("pending_verification", "回执未能证明该对象的执行结果，待核验，请勿重提")
    failed = ("failed", "领星明确拒绝了本次操作")
    if (not isinstance(response, dict) or not isinstance(response.get("request_id"), str)
            or not response["request_id"].strip()):
        return pending
    data = response.get("data")
    if not isinstance(data, dict) or response.get("_account_errors"):
        return pending
    op = OP_TYPES[intent["op_type"]]
    if op["category"] == "modify":
        items = data.get("apiResult")
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            return pending
        item = items[0]
        if str(item.get(op["id_field"])) != str(intent["target_id"]):
            return pending
        before = intent.get("before") or {}
        for key, local in (("profileId", "profile_id"), ("campaignId", "campaign_id"),
                           ("adGroupId", "ad_group_id"), ("sid", "sid")):
            if key in item and str(item[key]) != str(before.get(local)):
                return pending
        if item.get("code") in ("entityStateError", "INVALID_ARGUMENT", "INVALID_VALUE", "REJECTED"):
            return failed
        if (str(response.get("code")) != "1" or response.get("success") is not True
                or item.get("code") != "SUCCESS" or response.get("error_details")
                or data.get("errors") or data.get("error") or item.get("errors") or item.get("error")
                or item.get("success") is False or response.get("errors") or response.get("error")):
            return pending
        return "executed", ""

    if str(response.get("code")) != "0" or response.get("error_details") or response.get("success") is False:
        return pending
    successes = data.get("successTargets" if archive_id else "success")
    errors = data.get("errors" if archive_id else "error")
    if not isinstance(successes, list) or not isinstance(errors, list):
        return pending
    if archive_id and not isinstance(data.get("notExistTargetIds"), list):
        return pending
    if errors or data.get("notExistTargetIds"):
        if not successes and len(errors) == 1 and isinstance(errors[0], dict) and (
                (not archive_id and errors[0].get("index") == 0 and errors[0].get("errors"))
                or (archive_id and str(errors[0].get("targetId")) == archive_id)):
            return failed
        return pending
    if len(successes) != 1 or not isinstance(successes[0], dict):
        return pending
    item = successes[0]
    if not archive_id and item.get("index") != 0:
        return pending
    target = item if archive_id else item.get("target")
    group = str(intent.get("ad_group_id") or "")
    if (not isinstance(target, dict) or str(target.get("campaignId")) != str(intent["campaign_id"])
            or str(target.get("adGroupId") or "") != group
            or target.get("targetType") != "KEYWORD"
            or target.get("targetLevel") != ("AD_GROUP" if group else "CAMPAIGN")
            or target.get("state") != ("ARCHIVED" if archive_id else "ENABLED")
            or not re.fullmatch("[1-9][0-9]*", str(target.get("targetId")))
            or (archive_id and str(target["targetId"]) != archive_id)):
        return pending
    return "executed", ""


def _require_specialist_approver(t: dict, who: str) -> None:
    if not t["intent"].get("specialist"):
        return
    from app.core.security import current_user
    user = current_user.get() or {}
    if (who != "human" or user.get("role") != "admin"
            or not user.get("host_actor") or _hs.get("lingxing_operate_require_human") is not True):
        raise _gw.LingXingError("专员工单必须由已登录的主机管理员在逐项确认档审批")


async def _submit(t: dict, who: str, route: str, body: dict, live: dict, *, rollback: bool = False) -> dict:
    previous = "executed" if rollback else "awaiting_human"
    if not rollback and t["intent"].get("specialist") and _hs.get("lingxing_profit_trial") is True:
        raise _gw.LingXingError("仅试用时禁止执行专员工单")
    _require_specialist_approver(t, who)
    _gate(who)
    actor = _actor(who)
    result = {"action": "rollback" if rollback else "execute", "route": route, "body": body,
              "started_at": _now(), "actor": actor}
    if rollback:
        result.update(prev=t["result"], before=live, previous_actor=t.get("decided_by"))
    else:
        t["snapshot"] = live
    # 发送前落库。即使进程在请求途中退出，也只能核验，不能自动重放。
    t.update(status="pending_verification", decided_by=actor, result=result,
             error="已登记请求，尚未取得明确回执，禁止重复提交")
    _save(t, previous, claim=True)
    try:
        response = await _gw.call_openapi(route, body, method="POST", allow_write=True,
                                          caller="operate-rollback" if rollback else "operate")
        result["response"] = response
        archive = str(body.get("targetIds", [""])[0])
        status, error = _receipt(t["intent"], response, archive)
        if status == "executed":
            result["completed_at"] = _now()
            if rollback:
                status = "rolled_back"
            elif OP_TYPES[t["intent"]["op_type"]]["category"] == "add":
                result["created_id"] = str(response["data"]["success"][0]["target"]["targetId"])
        elif rollback and status == "failed":
            status = "rollback_failed"
    except _gw.WriteNotSent as exc:
        result["sent"] = False
        status, error = ("rollback_failed" if rollback else "guardrail_blocked"), str(exc)
    except Exception as exc:
        # 网关的异常可能发生在对方已经收件后。保留请求，禁止据此重发。
        status, error = "pending_verification", "未取得明确回执，待核验，请勿重提"
        result["exception"] = type(exc).__name__
    t.update(status=status, error=error)
    _save(t, "pending_verification")
    if error and result.get("sent") is not False:
        disable_operate()
    try:
        await send_alert(f"工单 {t['id']} " + (error or ("已回滚" if rollback else "已执行")))
    except Exception:
        logger.warning("工单结果已保存，通知未送达")
    if error:
        raise _gw.LingXingError(error)
    return _present(t)


async def confirm_ticket(tid: str, decided_by: str = "human", dry_run: bool = False) -> dict:
    async with _op_lock:
        t = get_ticket(tid)
        if not t or t["status"] != "awaiting_human":
            raise _gw.LingXingError("工单不存在或已处理，请刷新查看原结果")
        _require_specialist_approver(t, decided_by)
        if dry_run and decided_by in ("human", "human-batch"):
            _actor(decided_by)
        else:
            _gate(decided_by)
        intent = t["intent"] or {}
        if not dry_run and intent.get("specialist") and _hs.get("lingxing_profit_trial") is True:
            raise _gw.LingXingError("仅试用时禁止执行专员工单")
        try:
            if intent.get("op_type") not in OP_TYPES or not intent.get("sid"):
                raise _gw.LingXingError("原单缺少操作类型或店铺，请重新建单复核")
            live = await _current_value(intent)
            _check_approval(t, live)
            guard = check_guardrails(intent)
            failed = [c["detail"] for c in guard["checks"]
                      if not c["ok"] and not (dry_run and c["name"] == "trial")]
            if failed:
                raise _gw.LingXingError("执行前复检未通过：" + "，".join(failed))
        except _gw.LingXingError as exc:
            if not dry_run:
                t.update(status="guardrail_blocked", error=str(exc), decided_by=_actor(decided_by))
                _save(t, "awaiting_human")
            raise
        route = OP_TYPES[intent["op_type"]]["route"]
        body = build_body(intent)
        if dry_run:
            return {**t, "result": {"dry_run": True, "route": route, "body": body}}
        return await _submit(t, decided_by, route, body, live)


async def verify_ticket(tid: str, body: dict) -> dict:
    """只登记管理员的外部核验。没有重发、回滚或将人工结论当作网关回执的路径。"""
    actor = _actor("human")
    outcome = body.get("outcome")
    evidence = body.get("evidence")
    if (outcome not in ("applied", "not_applied") or not isinstance(evidence, str)
            or not 1 <= len(evidence.strip()) <= 500):
        raise _gw.LingXingError("请明确核验结果，并填写外部核验依据（最多 500 字）")
    if _op_lock.locked():
        raise _gw.LingXingError("仍有工单正在处理，请稍后刷新再核验")
    async with _op_lock:
        t = get_ticket(tid)
        if not t or t["status"] != "pending_verification":
            raise _gw.LingXingError("工单不在待核验状态，请刷新查看原结果")
        if not t.get("updated_at") or t["updated_at"] != body.get("updated_at"):
            raise _gw.LingXingError("工单回执已更新，请刷新并重新核对")
        result = t.get("result") or {}
        if "verification" in result:
            raise _gw.LingXingError("已有核验记录，不能覆盖")
        result["verification"] = {"actor": actor, "verified_at": _now(), "outcome": outcome,
                                  "evidence": evidence.strip(), "original_error": t.get("error")}
        previous = "executing" if t.pop("legacy_execution", False) else "pending_verification"
        t.update(result=result, error="", status="verified_" + outcome)
        _save(t, previous)
        return _present(t)


async def reject_ticket(tid: str, decided_by: str = "human") -> dict:
    t = get_ticket(tid)
    if not t or t["status"] != "awaiting_human":
        raise _gw.LingXingError("只有待确认工单可以驳回")
    t.update(status="rejected", decided_by=_actor(decided_by))
    _save(t, "awaiting_human")
    return _present(t)


async def rollback_ticket(tid: str, decided_by: str = "human") -> dict:
    async with _op_lock:
        t = get_ticket(tid)
        if not t or not t.get("can_rollback"):
            raise _gw.LingXingError("当前工单不支持回滚或缺少可靠执行依据")
        _require_specialist_approver(t, decided_by)
        _gate(decided_by)
        intent = t["intent"]
        op = OP_TYPES[intent["op_type"]]
        live = await _current_value(intent, rollback=True)
        snap = t["snapshot"]
        if op["category"] == "add":
            created = t["result"].get("created_id")
            if not created or live != {**snap, "existing_id": created, "state": "enabled"}:
                raise _gw.LingXingError("否词编号、归属或状态不符，停止回滚")
            route = op["archive_route"]
            body = {"sid": int(intent["sid"]), "targetIds": [created]}
        else:
            nf = op["num_field"]
            if live.keys() != snap.keys() or any(
                    live.get(k) != v for k, v in snap.items() if k not in ("state", nf)):
                raise _gw.LingXingError("对象或归属已变化，停止回滚")
            restore = {}
            for key, value in intent["change"].items():
                if (_amount(live[key]) != _amount(value) if key == nf else live[key] != value):
                    raise _gw.LingXingError("执行后该字段已有变化，停止回滚")
                restore[key] = snap[key]
            route = op["route"]
            body = build_body({**intent, "change": restore})
        guard = check_guardrails({**intent, "before": live, "change": restore if op["category"] == "modify" else {}},
                                 rollback=True)
        if not guard["ok"]:
            raise _gw.LingXingError("回滚前复检未通过")
        return await _submit(t, decided_by, route, body, live, rollback=True)


async def batch_tickets_action(action: str, ids: List[str], *, dry_run: bool = False) -> dict:
    if action not in ("confirm", "reject") or (dry_run and action != "confirm"):
        raise _gw.LingXingError("无效的批量动作")
    ids = list(dict.fromkeys(ids or []))
    if not ids or len(ids) > 50:
        raise _gw.LingXingError("每次请选择 1 至 50 张不同的工单，整批未执行")
    _actor("human-batch")
    results = []
    stopped = False
    for tid in ids:
        if stopped:
            results.append(dict(id=tid, ok=False, status="not_executed", error="前一单未完成，本单未执行"))
            continue
        try:
            t = (await confirm_ticket(tid, "human-batch", dry_run) if action == "confirm"
                 else await reject_ticket(tid, "human-batch"))
            results.append(dict(id=tid, ok=True, status="preview" if dry_run else t["status"]))
        except _gw.LingXingError as exc:
            current = get_ticket(tid) or {}
            status = current.get("status")
            results.append(dict(id=tid, ok=False, error=str(exc),
                                status=status if status in ("failed", "pending_verification") else "not_executed"))
            stopped = action == "confirm" and not dry_run
    return {"results": results, "done": sum(r["ok"] for r in results if not dry_run), "total": len(ids)}
