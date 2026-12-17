"""打法推荐（白帽站内推广打法）：生成流程（采集 + 交叉验证 + AI 合成）、报告生成、历史库。

原来全部写在 ``routers/playbook.py`` 里，Agent 工具只能 import 路由（2026-12-08 解耦整改，
见 docs/decisions/0062）。和市场调研共用的数据源选择、流式合成在 services/report_sources。

生成流程不知道 SSE：``playbook_events`` 产出事件字典，等得久时产出 ``HEARTBEAT``。
"""
from __future__ import annotations

import time
import uuid
from functools import partial
from typing import Any, AsyncGenerator, List

from app.services import playbook_synthesis_service, report_sources
from app.services.report_history import ReportHistory
from app.services.report_sources import normalize_data_source, source_label


cross_list = partial(report_sources.cross_list, surface="playbook")


# ── History DB ────────────────────────────────────────────────────────────────

def history_db_path() -> str:
    from app.core.security import user_data_dir
    return str(user_data_dir() / "playbook_history.sqlite3")


_history = ReportHistory("playbook", lambda: history_db_path())
history_connect = _history.connect
init_history_db = _history.init
list_history = _history.list_history
delete_history = _history.delete_history
clear_history = _history.clear_history


def save_history(*, mode: str, query: str, marketplace: str, price: str = "", cost: str = "",
                 provider: str = "", data_source: str = "sorftime", elapsed_s: float = 0.0, ts: int | None = None,
                 report: str = "", entry_id: str = "") -> str:
    return _history.save(
        mode=mode, query=query, marketplace=marketplace, price=price, cost=cost,
        provider=provider, data_source=data_source, elapsed_s=elapsed_s, ts=ts, report=report, entry_id=entry_id,
    )


# ── 报告（无 SSE，给 Agent 工具 / 面板桥用）──────────────────────────────────

async def generate_report(mode: str, query: str, marketplace: str,
                          price: str = "", cost: str = "", data_source: str = "sorftime") -> dict:
    """智能体生成报告。统一报告引擎保存自己的任务，其他来源沿用本页历史库。"""
    mode = mode if mode in ("keyword", "asin") else "keyword"
    marketplace = (marketplace or "US").strip().upper()
    data_source = normalize_data_source(data_source)

    # Sorftime 走统一报告引擎：利润、ACoS、出价、预算、时间线由程序算，AI 只写打法正文
    from app.services.insight import bridge
    if data_source == "sorftime" and bridge.available():
        res = await bridge.run("playbook", {"mode": mode, "query": query, "marketplace": marketplace,
                                            "price": price, "cost": cost})
        return {"id": res["id"], "mode": mode, "query": query, "marketplace": marketplace,
                "price": price, "cost": cost, "provider": res["provider"], "elapsed_s": res["elapsed_s"],
                "data_source": data_source, "data_source_label": source_label(data_source),
                "warnings": res["warnings"], "report": res["report"],
                "saved_to": "insight_jobs", "verdict": res["job"].get("verdict")}

    start = time.time()
    provider, report, errors = await report_sources.collect_report(
        mode, query, marketplace, data_source,
        synthesize=partial(playbook_synthesis_service.synthesize, mode, query, marketplace, price, cost),
    )
    elapsed = round(time.time() - start, 1)
    entry_id = save_history(mode=mode, query=query, marketplace=marketplace, price=price, cost=cost,
                            provider=provider, data_source=data_source, elapsed_s=elapsed,
                            ts=int(time.time() * 1000),
                            report=report, entry_id=uuid.uuid4().hex)
    return {"id": entry_id, "mode": mode, "query": query, "marketplace": marketplace,
            "price": price, "cost": cost, "provider": provider, "elapsed_s": elapsed,
            "data_source": data_source, "data_source_label": source_label(data_source),
            "warnings": errors, "report": report}


# ── 生成流程（事件流）──────────────────────────────────────────────────────────

def playbook_events(
    mode: str, query: str, marketplace: str, price: str, cost: str, data_source: str,
    cross_sources: List[str] | None = None, agent: str = "",
) -> AsyncGenerator[Any, None]:
    return report_sources.report_events(
        mode, query, marketplace, data_source, cross_sources, agent,
        select_sources=cross_list, synthesize=partial(playbook_synthesis_service.synthesize, mode, query, marketplace, price, cost),
    )
