"""市场调研：数据源选择、调研流程（采集 + 交叉验证 + AI 合成）、报告生成、历史库。

原来全部写在 ``routers/market.py`` 里，于是统一报告引擎（services/insight）和 Agent 工具
都得 import 路由，还和 insight 包绕成一个 7 模块的循环（2026-12-08 解耦整改，见
docs/decisions/0062）。

**调研流程不知道 SSE 的存在**：``research_events`` 产出的是事件字典，等得久时产出
``HEARTBEAT`` 标记；编码成 ``data: ...`` / ``:hb`` 是路由的事。
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
import uuid
from functools import partial
from typing import Any, AsyncGenerator, List

from app.services import ai_synthesis_service, report_sources
from app.services.report_sources import normalize_data_source, source_label
from app.services.report_sources import pipeline_for as pipeline_for  # seller_os_tools 的选源入口


cross_list = partial(report_sources.cross_list, surface="market")


# ── History DB ────────────────────────────────────────────────────────────────

HISTORY_MAX = 60
_INITED: set = set()   # db paths whose schema has been ensured


def history_db_path() -> str:
    from app.core.security import user_data_dir
    return str(user_data_dir() / "market_history.sqlite3")


def history_connect() -> sqlite3.Connection:
    path = history_db_path()
    conn = sqlite3.connect(path, isolation_level=None, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    if path not in _INITED:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS market_history (
                id          TEXT PRIMARY KEY,
                mode        TEXT NOT NULL,
                query       TEXT NOT NULL,
                marketplace TEXT NOT NULL,
                provider    TEXT NOT NULL DEFAULT '',
                data_source TEXT NOT NULL DEFAULT 'sorftime',
                elapsed_s   REAL NOT NULL DEFAULT 0,
                ts          INTEGER NOT NULL,
                report      TEXT NOT NULL DEFAULT ''
            )
        """)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(market_history)").fetchall()}
        if "data_source" not in columns:
            conn.execute("ALTER TABLE market_history ADD COLUMN data_source TEXT NOT NULL DEFAULT 'sorftime'")
        _INITED.add(path)
    return conn


def init_history_db() -> None:
    # Initialize the admin (shared) DB at startup; per-user DBs are created
    # lazily on first access via history_connect().
    history_connect().close()


def list_history() -> List[dict]:
    with history_connect() as conn:
        rows = conn.execute(
            "SELECT id,mode,query,marketplace,provider,data_source,elapsed_s,ts,report "
            "FROM market_history ORDER BY ts DESC LIMIT ?",
            (HISTORY_MAX,),
        ).fetchall()
    return [dict(r) for r in rows]



def save_history(*, mode: str, query: str, marketplace: str, provider: str = "",
                 data_source: str = "sorftime",
                 elapsed_s: float = 0.0, ts: int | None = None, report: str = "",
                 entry_id: str = "") -> str:
    """Persist one market report row; returns its id.
    Shared by POST /history (frontend) and the IvyeaAgent panel bridge."""
    ts = int(ts if ts is not None else time.time())
    entry_id = entry_id or str(ts) or uuid.uuid4().hex
    with history_connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO market_history "
            "(id,mode,query,marketplace,provider,data_source,elapsed_s,ts,report) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (entry_id, mode, query, marketplace, provider, normalize_data_source(data_source), elapsed_s, ts, report),
        )
        conn.execute(   # keep most recent only
            "DELETE FROM market_history WHERE id NOT IN "
            "(SELECT id FROM market_history ORDER BY ts DESC LIMIT ?)",
            (HISTORY_MAX,),
        )
    return entry_id



def delete_history(entry_id: str) -> dict:
    with history_connect() as conn:
        conn.execute("DELETE FROM market_history WHERE id=?", (entry_id,))
    return {"ok": True}


def clear_history() -> dict:
    with history_connect() as conn:
        conn.execute("DELETE FROM market_history")
    return {"ok": True}


# ── 报告（无 SSE，给 Agent 工具 / 面板桥用）──────────────────────────────────

async def generate_report(mode: str, query: str, marketplace: str,
                          data_source: str = "sorftime") -> dict:
    """智能体生成报告。统一报告引擎保存自己的任务，其他来源沿用本页历史库。"""
    mode = mode if mode in ("keyword", "asin") else "keyword"
    marketplace = (marketplace or "US").strip().upper()
    data_source = normalize_data_source(data_source)

    # Sorftime 走统一报告引擎：程序算数、AI 只解读，报告进「市场调研」的新历史（同时有 HTML/Excel 下载）
    from app.services.insight import bridge
    if data_source == "sorftime" and bridge.available():
        key = "market_asin" if mode == "asin" else "market_keyword"
        res = await bridge.run(key, {"query": query, "marketplace": marketplace})
        return {"id": res["id"], "mode": mode, "query": query, "marketplace": marketplace,
                "provider": res["provider"], "data_source": data_source, "data_source_label": source_label(data_source),
                "elapsed_s": res["elapsed_s"], "warnings": res["warnings"], "report": res["report"],
                "saved_to": "insight_jobs", "verdict": res["job"].get("verdict")}

    start = time.time()
    provider, report, errors = await report_sources.collect_report(
        mode, query, marketplace, data_source,
        synthesize=partial(ai_synthesis_service.synthesize, mode, query, marketplace),
    )
    elapsed = round(time.time() - start, 1)
    entry_id = save_history(mode=mode, query=query, marketplace=marketplace, provider=provider,
                            data_source=data_source,
                            elapsed_s=elapsed, ts=int(time.time() * 1000), report=report,
                            entry_id=uuid.uuid4().hex)
    return {"id": entry_id, "mode": mode, "query": query, "marketplace": marketplace,
            "provider": provider, "data_source": data_source, "data_source_label": source_label(data_source),
            "elapsed_s": elapsed, "warnings": errors, "report": report}


# ── 调研流程（事件流）──────────────────────────────────────────────────────────

def research_events(
    mode: str, query: str, marketplace: str, data_source: str,
    cross_sources: List[str] | None = None, agent: str = "",
) -> AsyncGenerator[Any, None]:
    return report_sources.report_events(
        mode, query, marketplace, data_source, cross_sources, agent,
        select_sources=cross_list, synthesize=partial(ai_synthesis_service.synthesize, mode, query, marketplace),
    )


# ── 单词快查（keyword_detail + keyword_trend，两次并发调用）──────────────────────

async def keyword_pulse(keyword: str, marketplace: str = "US") -> dict:
    """Fetch keyword_detail + keyword_trend for a single keyword (~2-4s)."""
    from app.services.sorftime_service import _make_client, _safe_call

    async with _make_client() as client:
        detail_task = _safe_call(
            client, "keyword_detail",
            {"keyword": keyword, "keyword_support_site": marketplace}, 1,
        )
        trend_task = _safe_call(
            client, "keyword_trend",
            {"keyword": keyword, "keyword_support_site": marketplace}, 2,
        )
        (_, detail, detail_err), (_, trend, trend_err) = await asyncio.gather(
            detail_task, trend_task
        )

    return {
        "keyword": keyword,
        "marketplace": marketplace,
        "detail": detail,
        "detail_error": detail_err,
        "trend": trend,
        "trend_error": trend_err,
    }
