"""报告类板块（市场调研 / 打法推荐）共用的数据源选择与流式合成工具。

这几段原来在 routers/market.py 和 routers/playbook.py 里各抄一份，只差一个
``_SURFACE`` 字符串（2026-12-08 解耦整改，见 docs/decisions/0062）。
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import aclosing
from typing import Any, AsyncGenerator, Callable, List

from app.core.streaming import HEARTBEAT
from app.services import sorftime_service

logger = logging.getLogger("seller_os.services.report_sources")

#: 流式事件里「这会儿没有新事件，但连接还活着」的标记（定义在 core.streaming，各服务共用）。
HEARTBEAT_INTERVAL_S = 10.0


_DATA_SOURCES = {"sorftime", "sellersprite"}


def normalize_data_source(data_source: str) -> str:
    value = (data_source or "sorftime").strip().lower()
    if value not in _DATA_SOURCES:
        from app.services import custom_source_registry
        if not custom_source_registry.is_custom(value):
            raise ValueError(f"unsupported data source: {value}")
    return value


def pipeline_for(data_source: str):
    """Data-collection service for the selected source. All expose
    keyword_pipeline / asin_pipeline(query, marketplace, on_progress) -> (data, errors).

    自定义源返回的是 CustomProvider 实例而不是模块 —— 方法名一致，调用方无感。"""
    value = normalize_data_source(data_source)
    from app.services import custom_source_provider
    custom = custom_source_provider.provider_for(value)
    if custom:
        return custom
    if value == "sellersprite":
        from app.services import sellersprite_service
        return sellersprite_service
    return sorftime_service


def source_label(data_source: str) -> str:
    """Human name of the data source for the report's 数据声明."""
    value = normalize_data_source(data_source)
    from app.services import custom_source_registry
    cfg = custom_source_registry.get(value)
    if cfg:
        # 报告的「数据声明」必须写真实来源名。挂个 "自定义" 等于把出处抹掉，
        # 事后没人能回答这份报告的数字是哪来的。
        return str(cfg.get("name") or value)
    return "卖家精灵" if value == "sellersprite" else "Sorftime"


def cross_list(primary: str, extra: List[str], mode: str = "keyword", *, surface: str) -> List[str]:
    """主数据源排第一，其余去重、只留已配置好且这个模式下能出可比数的；凑不够两家返回空。"""
    from app.services import cross_source
    ready = {s["id"] for s in cross_source.configured(surface) if mode in s.get("modes", ["keyword", "asin"])}
    out = [primary]
    for raw in extra or []:
        try:
            sid = normalize_data_source(raw)
        except ValueError:
            continue
        if sid not in out and sid in ready:
            out.append(sid)
    return out if len(out) >= 2 else []


def has_collected_data(data: object) -> bool:
    if isinstance(data, dict):
        return any(has_collected_data(value) for value in data.values())
    if isinstance(data, (list, tuple)):
        return any(has_collected_data(value) for value in data)
    return data not in (None, "")


async def stream_synthesis(
    gen_factory,
    heartbeat_interval: float = HEARTBEAT_INTERVAL_S,
) -> AsyncGenerator[tuple[str, str, str], None]:
    """Drive an async synthesis generator via a queue, interleaving SSE
    heartbeats.  Yields (kind, a, b) tuples where kind is 'chunk' or 'exc';
    the sentinel is signalled by StopAsyncIteration on the outer loop."""
    out_q: asyncio.Queue = asyncio.Queue()
    _SENTINEL = object()

    async def _producer() -> None:
        try:
            async for prov, chunk in gen_factory():
                await out_q.put(("chunk", prov, chunk))
        except Exception as exc:
            await out_q.put(("exc", exc, None))
        finally:
            await out_q.put((_SENTINEL, None, None))

    task = asyncio.create_task(_producer())
    try:
        while True:
            try:
                item = await asyncio.wait_for(out_q.get(), timeout=heartbeat_interval)
            except asyncio.TimeoutError:
                yield ("hb", None, None)
                continue
            kind, a, b = item
            if kind is _SENTINEL:
                return
            yield (kind, a, b)
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                logger.debug("task 失败（旁路，已忽略）", exc_info=True)


def _pipeline(data_source: str, mode: str):
    """由服务端读取所选来源的配置，避免依赖用户命令行环境中的 MCP 配置。"""
    service = pipeline_for(data_source)
    return service.keyword_pipeline if mode == "keyword" else service.asin_pipeline


def _empty_error(label: str, errors: List[str]) -> str:
    detail = "; ".join(errors[:3]) or "未返回任何数据"
    return f"{label} 数据采集失败：{detail}"


async def collect_report(
    mode: str, query: str, marketplace: str, data_source: str, *, synthesize: Callable,
) -> tuple[str, str, List[str]]:
    """智能体工具只需要完整正文。报告类型、额外参数和保存位置由调用方决定。"""
    async def ignore_progress(*_args) -> None:
        pass

    data, errors = await _pipeline(data_source, mode)(query, marketplace, ignore_progress)
    label = source_label(data_source)
    if not has_collected_data(data):
        raise RuntimeError(_empty_error(label, errors))

    parts = []
    provider = "unknown"
    async for prov, chunk in synthesize(data, source=label):
        if prov == "_attempt":
            continue
        if prov == "error":
            raise RuntimeError(chunk)
        provider = prov
        parts.append(chunk)
    report = "".join(parts).strip()
    if not report:
        raise RuntimeError("AI 合成返回空")
    return provider, report, errors


async def _progress_events(
    primary: asyncio.Task, secondary: asyncio.Task | None, progress: asyncio.Queue,
) -> AsyncGenerator[Any, None]:
    """主采集完成后只给交叉验证一段宽限时间，主采集失败则立即停止等待。"""
    from app.services import cross_source

    last_yield = time.time()
    primary_done_at = None
    while not primary.done() or (secondary is not None and not secondary.done()):
        if primary.done():
            if primary.cancelled() or primary.exception() is not None:
                break
            primary_done_at = primary_done_at or time.time()
            if time.time() - primary_done_at > cross_source.GRACE_AFTER_PRIMARY_S:
                break
        await asyncio.sleep(0.2)
        if progress.empty() and time.time() - last_yield >= HEARTBEAT_INTERVAL_S:
            yield HEARTBEAT
            last_yield = time.time()
        while not progress.empty():
            yield progress.get_nowait()
            last_yield = time.time()

    while not progress.empty():
        yield progress.get_nowait()


async def report_events(
    mode: str, query: str, marketplace: str, data_source: str, cross_sources: List[str] | None, agent: str,
    *, select_sources: Callable, synthesize: Callable,
) -> AsyncGenerator[Any, None]:
    """网页流式报告。调用方指定页面支持的来源和合成函数，路由负责 SSE 编码。"""
    from app.services import cross_source
    from app.services.ai_synthesis_service import preferred_agent

    preferred_agent.set(agent or "")
    start = time.time()
    data_source = normalize_data_source(data_source)
    label = source_label(data_source)
    requested = list(cross_sources or [])
    cross = select_sources(data_source, requested, mode)
    dropped = [s for s in requested if s not in cross and s != data_source]
    shown_label = label if not cross else (
        f"{label} · 交叉验证 " + "、".join(cross_source.label_of(s) for s in cross[1:]))
    yield {"type": "source", "requested": data_source, "actual": data_source, "label": shown_label, "cross": cross}
    if dropped:
        names = "、".join(cross_source.label_of(s) for s in dropped)
        mode_word = "ASIN" if mode == "asin" else "关键词"
        yield {"type": "warn", "detail": f"{names} 没有{mode_word}的统一指标接口（或没配好），这次不参与交叉验证"}

    progress: asyncio.Queue = asyncio.Queue()
    snapshots: dict = {}

    async def on_progress(step: str, done: int, total: int) -> None:
        await progress.put({"type": "progress", "step": step, "done": done, "total": total})

    async def on_cross(snap: dict) -> None:
        snapshots[snap["source"]] = snap
        await progress.put({"type": "crosscheck", "phase": "source", "source": snap["label"],
                            "ok": not snap.get("error"), "error": snap.get("error")})

    yield {"type": "phase", "phase": "collecting"}
    primary = asyncio.create_task(_pipeline(data_source, mode)(query, marketplace, on_progress))
    secondary = None
    comparison = None
    try:
        if cross:
            secondary = asyncio.create_task(cross_source.collect(cross, mode, query, marketplace, on_cross))
            yield {"type": "crosscheck", "phase": "start", "sources": [cross_source.label_of(s) for s in cross]}

        async for event in _progress_events(primary, secondary, progress):
            yield event
        try:
            data, errors = primary.result()
        except Exception as exc:
            failure = f"数据采集失败: {exc}"
        else:
            failure = None if has_collected_data(data) else _empty_error(label, errors)
            if not failure and secondary is not None:
                comparison = cross_source.compare(cross_source.finish(secondary, cross, snapshots), mode)
    finally:
        # 先取消采集再发送错误，避免客户端收到错误后不再消费事件，留下仍在取数的任务。
        for task in (primary, secondary):
            if task is not None and not task.done():
                task.cancel()

    if failure:
        yield {"type": "error", "detail": failure}
        return

    extra = ""
    if comparison is not None:
        # 对照表也是正文的一部分，保存历史和下载时都要带上。
        yield {"type": "token", "text": cross_source.to_markdown(comparison), "provider": "seller-os"}
        yield {"type": "crosscheck", "phase": "done", "counts": comparison["counts"], "compared": comparison["compared"]}
        extra = cross_source.prompt_block(comparison, label)
    for error in errors:
        yield {"type": "warn", "detail": error}
    yield {"type": "phase", "phase": "synthesizing"}
    provider = "unknown"
    async with aclosing(stream_synthesis(lambda: synthesize(data, source=label, extra=extra))) as stream:
        async for kind, prov, chunk in stream:
            if kind == "hb":
                yield HEARTBEAT
            elif kind == "exc":
                yield {"type": "error", "detail": f"AI 合成失败: {prov}"}
                return
            elif prov == "_attempt":
                yield {"type": "attempt", "provider": chunk}
            elif prov == "error":
                yield {"type": "error", "detail": chunk}
                return
            else:
                provider = prov
                yield {"type": "token", "text": chunk, "provider": prov}

    yield {"type": "done", "provider": provider, "elapsed_s": round(time.time() - start, 1),
           "data_source": data_source, "data_source_label": shown_label, "cross": cross}
