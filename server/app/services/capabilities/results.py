"""大结果存档：对话里只放得下一部分，剩下的存起来按需读。

以前是 24000 字符一刀切、agent 再 14000 字符切一刀，第二刀经常切在 JSON 中间，
模型拿到的是一段残缺文本，还以为那就是全部。现在：放得下原样给；放不下给
**合法的**预览（列表截前几行）+ 总行数 + 一个 result_id，用 read() 翻页。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("seller_os.services.capabilities")

INLINE_CHARS = 16000
PAGE_CHARS = 16000
_TTL = 3 * 86400
_MAX_BYTES = 20 * 1024 * 1024
_ID = re.compile(r"^[0-9a-f]{24}$")


def _dump(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str)


def _dir(owner: str) -> Path:
    from app.core.config import settings
    h = hashlib.sha256((owner or "").encode("utf-8")).hexdigest()[:20]
    return Path(settings.data_dir) / "agent_results" / h


def _prune(d: Path) -> None:
    now = time.time()
    for f in d.glob("*.json"):
        try:
            if now - f.stat().st_mtime > _TTL:
                f.unlink()
        except OSError:
            continue


def save(owner: str, value: Any) -> str:
    raw = _dump(value)
    if len(raw.encode("utf-8")) > _MAX_BYTES:
        return ""
    d = _dir(owner)
    d.mkdir(parents=True, exist_ok=True)
    _prune(d)
    rid = secrets.token_hex(12)
    (d / f"{rid}.json").write_text(raw, encoding="utf-8")
    return rid


def load(owner: str, rid: str) -> Any:
    if not _ID.match(rid or ""):
        raise ValueError("result_id 不对")
    f = _dir(owner) / f"{rid}.json"
    if not f.is_file():
        raise ValueError("这份结果不存在或已过期（保留 3 天），请重新调用一次")
    return json.loads(f.read_text(encoding="utf-8"))


def _largest_list(v: Any, path: str = "") -> tuple[str, int]:
    """找最占地方的那个列表，返回 (路径, 字符数)。只往下看三层。"""
    best = ("", 0)
    if isinstance(v, list):
        return path, len(_dump(v))
    if isinstance(v, dict) and path.count(".") < 3:
        for k, x in v.items():
            cand = _largest_list(x, f"{path}.{k}" if path else str(k))
            if cand[1] > best[1]:
                best = cand
    return best


def resolve(v: Any, path: str) -> Any:
    for part in [p for p in (path or "").split(".") if p]:
        if isinstance(v, dict) and part in v:
            v = v[part]
        elif isinstance(v, list) and part.isdigit() and int(part) < len(v):
            v = v[int(part)]
        else:
            raise ValueError(f"结果里没有这个路径：{path}")
    return v


def _fit(rows: list, budget: int) -> list:
    out, used = [], 2
    for r in rows:
        n = len(_dump(r)) + 2
        if used + n > budget and out:
            break
        if n > budget:
            r = _dump(r)[: max(200, budget - 200)] + "…（单行过长，已截短）"
            n = len(r)
        out.append(r)
        used += n
    return out


def _clip(v: Any, limit: int) -> Any:
    """把超长字符串截短，结构不变。"""
    if isinstance(v, str):
        return v if len(v) <= limit else v[:limit] + f"…（共 {len(v)} 字，已截短）"
    if isinstance(v, dict):
        return {k: _clip(x, limit) for k, x in v.items()}
    if isinstance(v, list):
        return [_clip(x, limit) for x in v]
    return v


def _overview(value: dict, budget: int) -> dict | None:
    """按完整区间给经营摘要，不能让前几家店的逐日同步记录挤掉另一周的销售额。"""
    coverage = value["coverage"]
    out = {k: value[k] for k in ("start", "end", "currency", "totals", "days", "complete_days") if k in value}
    out["coverage"] = {k: v for k, v in coverage.items() if k not in ("days", "previous_gaps")}
    out["coverage"]["previous_gap_count"] = len(coverage.get("previous_gaps") or [])
    prev = value.get("prev")
    if prev:
        out["prev"] = {k: prev[k] for k in ("start", "end", "totals") if k in prev}
    if len(_dump(out)) > budget:
        return None

    def project(rows: list, keys: tuple) -> list:
        return [{k: row[k] for k in keys if k in row} for row in rows]

    # 两期日序列一起放或一起省略，长区间也不截半周。总额、比率均沿用数据仓原值。
    daily = ("day", "complete", "amount", "volume", "order_items", "sessions_total", "spend",
             "cvr", "tacos", "predict_gross_profit", "b2b_amount", "clicks", "buy_box")
    out["series"] = project(value["series"], daily)
    if prev:
        out["prev"]["series"] = project(prev["series"], daily)
    if len(_dump(out)) > budget:
        del out["series"]
        if prev:
            del out["prev"]["series"]
    metrics = ("sid", "store", "amount", "amount_prev", "amount_delta", "amount_change", "pending")
    if "stores" in value:
        out["stores"] = project(value["stores"], metrics)
        if len(_dump(out)) > budget:
            del out["stores"]
    if "movers" in value:
        out["movers"] = {k: project(rows, metrics + ("asin",)) for k, rows in value["movers"].items()}
        if len(_dump(out)) > budget:
            del out["movers"]
    return out


def shape(owner: str, value: Any, budget: int = INLINE_CHARS, *, tool: str = "") -> tuple[Any, dict[str, Any]]:
    """返回 (给模型看的值, 截断说明)。说明为空 = 完整。值永远是合法结构。"""
    if len(_dump(value)) <= budget:
        return value, {}
    rid = save(owner, value)
    more: dict[str, Any] = {"result_id": rid, "note":
                            "结果太大，只给了一部分。要看其余部分用 ivyea_ops_read_result。"
                            "**不要把这一部分当成全部来下结论。**"}
    if not rid:
        more = {"note": "结果过大且超过存档上限，只保留了开头。请缩小查询范围再调一次。"}
    if (rid and tool in ("bi_query", "bi.overview") and isinstance(value, dict)
            and "coverage" in value and "series" in value):
        summary = _overview(value, budget)
        if summary is not None:
            more["note"] = ("已列字段覆盖完整查询范围，先看 coverage，缺失不可按零计算。"
                            "只在缺少所需字段时按路径取原始明细，limit 按行，最多 5000。")
            more["paths"] = [p for p in ("series", "prev", "stores", "movers") if p in value] + ["coverage.days"]
            if "prev" in value:
                more["paths"].append("prev.series")
            if value["coverage"].get("previous_gaps"):
                more["paths"].append("coverage.previous_gaps")
            return summary, more
    if isinstance(value, str):
        more.update(total_chars=len(value), shown_chars=budget)
        return value[:budget], more
    path, _ = _largest_list(value)
    if isinstance(value, list) or path:
        rows = value if isinstance(value, list) else resolve(value, path)
        if isinstance(rows, list) and rows:
            shell = [] if isinstance(value, list) else json.loads(_dump(value))
            if isinstance(value, list):
                kept = _fit(rows, budget)
                more.update(path="", total_rows=len(rows), shown_rows=len(kept))
                return kept, more
            parts = path.split(".")
            node = shell
            for p in parts[:-1]:
                node = node[p]
            node[parts[-1]] = []
            rest = len(_dump(shell))
            if rest < budget * 0.6:
                kept = _fit(rows, budget - rest)
                node[parts[-1]] = kept
                more.update(path=path, total_rows=len(rows), shown_rows=len(kept))
                return shell, more
    # 没有一个"主列表"：逐级截短长字符串，再不行就给文本预览
    for limit in (2000, 500, 120):
        v = _clip(value, limit)
        if len(_dump(v)) <= budget:
            return v, more
    return {"preview": _dump(value)[:budget]}, more


def read(owner: str, rid: str, *, path: str = "", offset: int = 0, limit: int = 0,
         query: str = "") -> dict[str, Any]:
    """翻页读存档结果。列表按行翻，文本按字符翻；query 只留包含它的行。"""
    value = load(owner, rid)
    # 总览的上期字段名固定为 prev，不改写已有的 previous 或非经营结果。
    head, dot, tail = path.partition(".")
    if (head == "previous" and isinstance(value, dict) and "previous" not in value
            and {"coverage", "series", "prev"} <= value.keys()):
        path = "prev" + dot + tail
    node = resolve(value, path)
    offset = max(0, int(offset or 0))
    if isinstance(node, str):
        end = min(len(node), offset + PAGE_CHARS)
        return {"path": path, "text": node[offset:end], "total_chars": len(node),
                "next_offset": end if end < len(node) else None}
    if isinstance(node, list):
        rows = node
        q = (query or "").strip().lower()
        if q:
            rows = [r for r in rows if q in _dump(r).lower()]
        window = rows[offset:offset + limit] if limit and int(limit) > 0 else rows[offset:]
        kept = _fit(window, PAGE_CHARS)
        end = offset + len(kept)
        return {"path": path, "rows": kept, "total_rows": len(rows), "offset": offset,
                "next_offset": end if end < len(rows) else None}
    if len(_dump(node)) <= PAGE_CHARS:
        return {"path": path, "value": node}
    if isinstance(node, dict):
        return {"path": path, "keys": {k: f"{type(v).__name__}，{len(_dump(v))} 字符"
                                       for k, v in list(node.items())[:200]},
                "note": "这一层太大，用 path 往下取。"}
    return {"path": path, "value": _clip(node, 2000)}
