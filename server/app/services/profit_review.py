"""商品盈利试用回访。只读已完成的报告，在主机自动化状态里登记人工核验。"""
from __future__ import annotations

import json
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services import automation_steps as steps

_GROUPS = {"商品盈利", "库存与资金", "商品增长", "质量与售后", "数据复核"}
# 与 bi.sync.currency 的毛利口径一致，严禁把站点广告币种充当毛利币种。
_CURRENCIES = {"USD", "CNY"}
_LOCAL = timezone(timedelta(hours=8))


class Benefit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    kind: Literal["profit", "avoided_loss"]
    amount: str = Field(pattern=r"^[0-9]{1,10}(\.[0-9]{1,2})?$")
    evidence: str = Field(min_length=3, max_length=100)
    verified: bool


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    item_id: str = Field(min_length=1, max_length=64)
    revision: int = Field(ge=0)
    verdict: Literal["correct", "wrong", "pending"]
    net_minutes: int | None = Field(default=None, ge=-1440, le=1440)
    note: str = Field(default="", max_length=500)
    benefit: Benefit | None = None


def _report(run_id: str) -> tuple[str, dict]:
    from app.services import lingxing_automation, lingxing_profit

    run = lingxing_automation.get_run(run_id[3:]) if run_id.startswith("lx:") else None
    scope = (run or {}).get("scope") or {}
    if not run or run["status"] != "done" or scope.get("specialist") is not True:
        raise KeyError(run_id)
    finished = datetime.fromisoformat(run.get("finished_at") or "")
    if not finished.tzinfo:
        raise ValueError("这份报告缺少完成时区，不能登记反馈")
    rep = lingxing_profit.report(run, steps.muted_of("lx_advisory"))
    items = {}
    for item in rep["items"]:
        if item["group"] not in _GROUPS:
            continue
        facts = {f["label"]: f["value"] for f in item["facts"]}
        sid = facts.get("店铺 SID")
        stores = [s for s in scope["stores"] if str(s.get("sid")) == sid]
        if len(stores) != 1 or not sid or not sid.isdecimal():
            continue
        if item["id"] in items:
            raise ValueError("这份报告的事项编号重复，不能登记反馈")
        # 店铺广告币种可能与商品 BI 记账币种不同。缺少毛利币种时只允许记录判断和耗时。
        currency = facts.get("毛利币种")
        items[item["id"]] = {
            "item_id": item["id"], "title": item["title"], "group": item["group"], "sid": sid,
            "currency": currency if currency in _CURRENCIES else "",
            "parent": facts.get("父 ASIN"), "asin": facts.get("ASIN"), "period": facts.get("观察期"),
        }
    return finished.astimezone(_LOCAL).date().isoformat(), items


def _reference(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())


def _check_benefit(form: Feedback, item: dict, other_rows: list) -> None:
    benefit = form.benefit
    if not benefit:
        return
    if form.verdict != "correct" or not benefit.verified or not form.note:
        raise ValueError("请核对凭证和归因，填写核验说明。仅判断正确的事项可登记金额")
    amount = Decimal(benefit.amount)
    if not item["currency"] or amount <= 0:
        raise ValueError("请核对原报告毛利币种并填写有效正金额")
    ref = _reference(benefit.evidence)
    if len(ref) < 3:
        raise ValueError("请填写可追溯的凭证编号")
    for row in other_rows:
        if (row["sid"] == item["sid"] and row["benefit"]
                and _reference(row["benefit"]["evidence"]) == ref):
            raise ValueError("该店铺已有同一凭证的反馈，请更新原记录，避免重复计算")


def _records(state: dict) -> dict:
    # _load 遇到损坏的文件会返回空字典，登记前应阻止把既有状态覆盖为空。
    if not state and steps._state_path().exists():
        if json.loads(steps._state_path().read_text("utf-8")) != {}:
            raise ValueError("自动化状态异常，请核对原文件")
    rows = state.get("profit_reviews", {})
    if not isinstance(rows, dict):
        raise ValueError("试用记录异常，请核对原文件")
    return rows


def _public(row: dict) -> dict:
    return {k: v for k, v in row.items() if k != "actor"}


def review(run_id: str, form: Feedback | None = None, *, actor: str = "", history_page: int = 0) -> dict:
    day, items = _report(run_id)
    now = datetime.now(_LOCAL)
    start, end = (now.date() - timedelta(days=29)).isoformat(), now.date().isoformat()
    if form is not None:
        item = items[form.item_id]
        if not actor or day > end:
            raise ValueError("请核对经办人身份和报告日期")
        if form.verdict == "wrong" and not form.note:
            raise ValueError("请填写误判原因，留给后续复核")

        def save(state: dict) -> None:
            rows = _records(state)
            key = f"{run_id}/{form.item_id}"
            previous = rows.get(key, {})
            if previous.get("revision", 0) != form.revision:
                raise ValueError("反馈已更新，请重新打开报告核对")
            _check_benefit(form, item, [r for k, r in rows.items() if k != key])
            rows[key] = {
                **form.model_dump(), **item, "run_id": run_id, "day": day,
                "actor": actor, "updated_at": now.isoformat(), "revision": form.revision + 1,
            }
            state["profit_reviews"] = rows

        state = steps._update(save)
    else:
        state = steps._load()

    rows = _records(state).values()
    if history_page:
        # 历史反馈保留登记时的事项快照，不依赖近期报告列表、当前静音或今天的 BI 口径。
        offset = (history_page - 1) * 20
        ordered = sorted(rows, key=lambda r: r["updated_at"], reverse=True)
        return {"page": history_page, "has_more": offset + 20 < len(ordered),
                "history": [_public(r) for r in ordered[offset:offset + 20]]}
    recent = [r for r in rows if start <= r["day"] <= end]
    minutes = [r["net_minutes"] for r in recent if r["net_minutes"] is not None]
    benefits = {}
    for row in recent:
        if benefit := row["benefit"]:
            key = (row["sid"], row["currency"], benefit["kind"])
            benefits[key] = benefits.get(key, Decimal(0)) + Decimal(benefit["amount"])
    lessons = sorted((r for r in recent if r["verdict"] != "correct" and r["note"]),
                     key=lambda r: r["updated_at"], reverse=True)
    return {
        "start": start, "end": end, "day": day,
        **{v: sum(r["verdict"] == v for r in recent) for v in ("correct", "wrong", "pending")},
        "minutes_count": len(minutes), "net_minutes": sum(minutes),
        "benefits": [{"sid": sid, "currency": c, "kind": k, "amount": str(a)}
                     for (sid, c, k), a in sorted(benefits.items())],
        "lessons": [{k: r[k] for k in ("day", "title", "verdict", "note", "sid")} for r in lessons[:5]],
        "items": list(items.values()),
        "history_count": len(rows), "reviews": [_public(r) for r in rows if r["run_id"] == run_id],
    }
