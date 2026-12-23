"""板块结果 → 可视化卡片（表格 + 可选的图）。

只画**字段含义确定**的列：列名、格式都在下面这张表里，没登记的字段不画 —— 猜一个列名
或把比率当金额画出来，比不画更糟。卡片不进模型上下文，只给界面。
"""
from __future__ import annotations

import math
import re
from typing import Any, Optional

MAX_ROWS = 30
MAX_COLS = 9
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}")

#: 只有这些板块出卡片：它们的列表是"数据"，不是目录或配置
BOARDS = frozenset({"home", "lingxing", "bi", "store_insights", "cockpit", "mail", "market", "asin",
                    "deep_analysis", "inbox", "schedules", "ad_audit"})

#: 字段 → (列名, 格式)。顺序就是列的优先级。
#: 格式：text 文本 / img 图 / int 整数 / num 小数 / money 金额 / pct 比率(0~1) / day 日期 / time 时间戳
FIELDS: dict[str, tuple[str, str]] = {
    "image": ("图", "img"), "day": ("日期", "day"), "date": ("日期", "day"),
    "store": ("店铺", "text"), "name": ("名称", "text"), "label": ("备注", "text"), "item_name": ("商品", "text"),
    "title": ("标题", "text"), "subject": ("标题", "text"), "keyword": ("关键词", "text"), "query": ("查询", "text"),
    "asin": ("ASIN", "text"), "msku": ("MSKU", "text"), "marketplace": ("站点", "text"), "kind": ("类型", "text"),
    "from_name": ("来自", "text"), "category": ("分类", "text"), "urgency": ("紧急", "text"), "status": ("状态", "text"),
    "state": ("状态", "text"), "cron": ("时间", "text"),
    "fulfillable": ("可售", "int"), "inbound": ("在途", "int"), "days_of_supply": ("历史供货天数", "num"),
    "cover_days": ("预计可售天数", "num"), "daily_sales": ("日均", "num"), "restock": ("FBA 覆盖缺口", "int"),
    "amount": ("销售额", "money"), "sales": ("销售额", "money"), "order_items": ("订单", "int"), "orders": ("订单", "int"),
    "volume": ("销量", "int"), "sessions_total": ("Sessions", "int"), "cvr": ("转化率", "pct"),
    "spend": ("广告花费", "money"), "ads_cost": ("广告花费", "money"), "acos": ("ACOS", "pct"), "tacos": ("TACoS", "pct"),
    "predict_gross_profit": ("毛利", "money"), "profit": ("毛利", "money"), "margin": ("毛利率", "pct"),
    "amount_delta": ("销售额变化", "money"), "amount_change": ("销售额环比", "pct"),
    "refund_rate": ("退款率", "pct"), "impressions": ("曝光", "int"), "clicks": ("点击", "int"),
    "ctr": ("点击率", "pct"), "cpc": ("CPC", "money"), "daily_budget": ("日预算", "money"),
    "price": ("价格", "money"), "bsr": ("排名", "int"), "rating": ("评分", "num"), "review_count": ("评论数", "int"),
    "est_sales": ("月销", "int"), "monthly_search": ("月搜索", "int"),
    "received_at": ("收到", "time"), "last_run": ("上次运行", "time"), "next_run": ("下次运行", "time"),
}
#: 适合画的指标（按优先级）
METRICS = ("amount", "sales", "spend", "ads_cost", "predict_gross_profit", "profit", "order_items", "orders", "volume",
           "sessions_total", "est_sales", "monthly_search", "restock", "fulfillable", "clicks", "impressions")
_LABELS = ("name", "item_name", "label", "store", "asin", "keyword", "title")


def _rows_in(value: Any, depth: int = 0) -> list[list[dict]]:
    """结果里所有"行是字典"的列表，最多往下看三层。"""
    out: list[list[dict]] = []
    if isinstance(value, list):
        if len(value) >= 2 and all(isinstance(r, dict) for r in value[:50]):
            out.append(value)
    elif isinstance(value, dict) and depth < 3:
        for v in value.values():
            out += _rows_in(v, depth + 1)
    return out


def _flat(row: dict) -> dict:
    """把 metrics / totals 这种嵌一层的指标提上来（不覆盖已有的）。"""
    out = dict(row)
    for k in ("metrics", "totals", "current"):
        if isinstance(row.get(k), dict):
            for kk, vv in row[k].items():
                out.setdefault(kk, vv)
    return out


def _ok(v: Any, fmt: str) -> bool:
    if v is None or v == "":
        return True
    if fmt in ("int", "num", "money", "pct", "time"):
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if fmt == "img":
        return isinstance(v, str) and (v.startswith("https://") or v.startswith("/api/"))
    if fmt == "day":
        return isinstance(v, str) and bool(_DAY.match(v))
    return isinstance(v, (str, int, float)) and not isinstance(v, bool)


def _columns(rows: list[dict]) -> list[dict[str, str]]:
    cols: list[dict[str, str]] = []
    seen: set[str] = set()
    sample = rows[:200]
    for key, (label, fmt) in FIELDS.items():
        vals = [r.get(key) for r in sample]
        if not any(v not in (None, "") for v in vals) or not all(_ok(v, fmt) for v in vals):
            continue
        # 同一个意思的字段（sales / amount、profit / predict_gross_profit）只画一列
        if label in seen:
            continue
        seen.add(label)
        cols.append({"key": key, "label": label, "fmt": fmt})
    return cols[:MAX_COLS]


def _score(rows: list[dict], cols: list[dict]) -> float:
    nums = sum(c["fmt"] in ("int", "num", "money", "pct") for c in cols)
    return nums * 3 + len(cols) + min(len(rows), 30) / 30 + (4 if any(c["fmt"] == "day" for c in cols) else 0)


def _cell(v: Any, fmt: str) -> Any:
    if isinstance(v, str):
        v = v[:10] if fmt == "day" else v[:160]
    if isinstance(v, float):
        v = round(v, 6)
    return v


def _performance_rows(rows: list[dict], dim: str) -> list[dict]:
    """领星产品表现的金额和数量可能是十进制字符串。只规范已知字段，不推断币种或标识。"""
    out = []
    for row in rows:
        item = {k: row.get(k) for k in ("item_name", "amount", "volume", "order_items")}
        ids = row.get(dim + "s")
        if isinstance(ids, list) and len(ids) == 1 and isinstance(ids[0], dict):
            item["asin"] = ids[0].get(dim)
        for key in ("amount", "volume", "order_items"):
            val = item[key]
            if isinstance(val, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", val) and math.isfinite(float(val)):
                item[key] = float(val)
        out.append(item)
    return out


def build(name: str, title: str, board: str, page: str, value: Any) -> Optional[dict[str, Any]]:
    """画得出就返回卡片，画不出返回 None。"""
    if board not in BOARDS:
        return None
    best: tuple[float, list[dict], list[dict]] | None = None
    bi = name in {"bi_query", "bi.overview", "bi.table"} and isinstance(value, dict)
    performance = (name == "lingxing_read" and isinstance(value, dict)
                   and value.get("dataset") == "product_performance")
    if performance:
        params = value.get("params") or {}
        dim = params.get("summary_field")
        if not value.get("rows") or dim not in ("asin", "parent_asin"):
            return None
        # 原始领星报表与本地经营仓覆盖可能不同。就地展示已取回的数据和范围，不自动重查。
        title = "领星产品表现 · " + ("父 ASIN" if dim == "parent_asin" else "ASIN")
        if params.get("sid"):
            title += f' · 店铺 #{params["sid"]}'
        if params.get("start_date") and params.get("end_date"):
            title += f' · {params["start_date"]} 至 {params["end_date"]}'
        candidates = [_performance_rows(value["rows"], dim)]
        page = ""
    elif bi:
        # 总览只画本期。上期、覆盖明细、店铺榜均不能替代空的本期序列。
        current = value.get("series", value.get("rows"))
        if not isinstance(current, list) or not current:
            return None
        candidates = [current]
        if value.get("start") and value.get("end"):
            title += f' · {value["start"]} 至 {value["end"]}'
        if (value.get("coverage") or {}).get("reason"):
            title += "（数据不完整）"
    else:
        candidates = _rows_in(value)
    for raw in candidates:
        rows = [_flat(r) for r in raw]
        cols = _columns(rows)
        if len(cols) < 2:
            continue
        sc = _score(rows, cols)
        if best is None or sc > best[0]:
            best = (sc, rows, cols)
    if best is None:
        return None
    _, rows, cols = best
    currency = {str(r["currency"]) for r in rows[:500] if r.get("currency")}
    if bi and not currency and value.get("currency"):
        currency.add(str(value["currency"]))
    if performance and params.get("currency_code"):
        currency.add(str(params["currency_code"]))
    if performance and dim == "parent_asin":
        for col in cols:
            if col["key"] == "asin":
                col["label"] = "父 ASIN"
    keys = {c["key"] for c in cols}
    chart: Optional[dict[str, Any]] = None
    day = next((c["key"] for c in cols if c["fmt"] == "day"), "")
    metrics = [m for m in METRICS if m in keys
               and sum(isinstance(r.get(m), (int, float)) for r in rows) >= 2
               and any(r.get(m) for r in rows)]
    shown = rows[:MAX_ROWS]
    if day and metrics and 3 <= len({r.get(day) for r in rows}) == len(rows) <= 400:
        # 日期不重复才是一条时间序列；同一天多行（多店铺）画成一条线会来回跳
        shown = sorted(rows, key=lambda r: str(r.get(day)))[-400:]
        chart = {"type": "line", "x": day, "y": metrics[:5]}
    elif metrics:
        # 每条都不一样的那一列才能当标签：一家店的利润表里，"店铺"列全是同一个值
        label = next((k for k in _LABELS if k in keys
                      and len({str(r.get(k) or "") for r in rows[:MAX_ROWS]}) == len(rows[:MAX_ROWS])), "")
        # 条形图比的是同一种量：金额跨币种不能放在一根轴上
        usable = [m for m in metrics if FIELDS[m][1] != "money" or len(currency) <= 1]
        if label and usable:
            chart = {"type": "bar", "x": label, "y": usable[:5]}
    need = [c["key"] for c in cols] + (["currency"] if currency else [])
    return {
        "kind": "table", "name": name, "title": title, "page": page,
        "columns": cols,
        "rows": [{k: _cell(r.get(k), FIELDS.get(k, ("", "text"))[1]) for k in need if r.get(k) not in (None, "")}
                 for r in shown],
        "total": len(rows), "chart": chart,
        "currency": next(iter(currency)) if len(currency) == 1 else "",
    }
