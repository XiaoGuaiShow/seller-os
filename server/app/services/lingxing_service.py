"""领星 (LingXing) ERP gateway — the single chokepoint for all LingXing MCP traffic.

Design (see project_lingxing_mcp): panels, AI analysis, and the weekly
automation ALL go through this module. Agents never talk to LingXing directly
and never see the key — the gateway:

* holds ``X-Mcp-Key`` server-side and injects it on every request;
* enforces a **global 1 request/second** token bucket (LingXing hard limit);
* classifies every tool read vs write and **gates writes** behind the master +
  operate switches (read-only until both are on);
* writes a full **audit row** for every call (read/write/probe), including
  denials and errors;
* speaks MCP **Streamable HTTP** (JSON-RPC 2.0) over httpx — no extra deps.

P0 scope: client + limiter + classification + audit + read passthrough +
``probe`` (the live ``tools/list`` that resolves whether ad-write tools exist).
The write-execution path (triple review, guardrails, rollback) lands in P3 and
will reuse :func:`is_operate_active`, :func:`classify_tool`, and the audit table.
"""
from __future__ import annotations

import asyncio
import logging
import json
import sqlite3
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

from app.core import hub_settings as _hs
from app.core.security import business_data_dir, workspace_id
from app.services import lingxing_openapi as _openapi
from app.services import store_accounts as _accts

logger = logging.getLogger("seller_os.services.lingxing_service")

# --- MCP protocol constants -------------------------------------------------
_CLIENT_INFO = {"name": "seller-os-lingxing-gateway", "version": "0.1.0"}
_REQUEST_TIMEOUT_S = 60.0
_RATE_MIN_INTERVAL_S = 1.05  # >= 1/s with a small safety margin


class LingXingError(RuntimeError):
    """Any gateway-level failure (config, transport, protocol, or policy)."""


class WriteNotSent(LingXingError):
    """请求在本地被明确拦截，尚未交给领星。"""


# --- tool read/write classification ----------------------------------------
# Known tools from the official docs (authoritative for these names). The live
# ``probe`` may surface more; unknown tools default to WRITE (gated) so a
# never-before-seen tool can never slip through as an unguarded read.
_KNOWN_READ = {
    "get_fba_stock_list", "erp_listing", "query_product_performance_asin_lists",
    "get_profit_report_msku", "query_order_profit_list_gross_profit",
    "query_erp_keyword_ranking_keyword", "query_erp_keyword_ranking_asin",
    "query_erp_competitive_monitor", "query_erp_follow_sale_monitor",
    "query_erp_new_monitor",
}
_KNOWN_WRITE = {
    "create_erp_keyword", "create_erp_competitive_monitor",
    "create_erp_follow_sale_monitor", "create_erp_new_monitor",
}
_READ_PREFIXES = ("get_", "query_", "list_", "search_", "fetch_", "describe_",
                  "read_", "export_", "show_", "find_")
_WRITE_PREFIXES = ("create_", "update_", "delete_", "set_", "modify_", "adjust_",
                   "add_", "remove_", "edit_", "put_", "post_", "sync_", "batch_",
                   "enable_", "disable_", "pause_", "start_", "stop_", "apply_",
                   "submit_", "cancel_", "archive_", "bid_", "budget_")


def classify_tool(name: str) -> str:
    """Return ``read`` | ``write`` | ``unknown`` for a tool name.

    ``unknown`` is treated as write everywhere a gate is applied — fail closed.
    """
    n = (name or "").strip().lower()
    if not n:
        return "unknown"
    if n in _KNOWN_READ:
        return "read"
    if n in _KNOWN_WRITE:
        return "write"
    if n.startswith(_WRITE_PREFIXES):
        return "write"
    if n.startswith(_READ_PREFIXES):
        return "read"
    return "unknown"


# --- audit store ------------------------------------------------------------
def _db_path() -> Path:
    return business_data_dir() / "lingxing.sqlite3"


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        if workspace_id() is not None and not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lingxing_cache'"
        ).fetchone():
            _init_tables(conn)
        return conn
    except Exception:
        conn.close()
        raise


def connect() -> sqlite3.Connection:
    """Open this workspace's audit, cache and tickets."""
    return _connect()


def init_db() -> None:
    conn = _connect()
    try:
        _init_tables(conn)
    finally:
        conn.close()


def _init_tables(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lingxing_audit (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                ts          TEXT NOT NULL,
                caller      TEXT,            -- panel|agent|automation|probe|service
                tool        TEXT,
                kind        TEXT,            -- read|write|unknown|meta
                args_json   TEXT,           -- redacted/truncated args
                ok          INTEGER,         -- 1/0
                status      TEXT,            -- ok|denied|blocked|error
                detail      TEXT,
                latency_ms  INTEGER
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_lingxing_audit_ts ON lingxing_audit(ts)"
        )
        # Local read cache / warehouse (regulates the rate limit, instant panels).
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lingxing_cache (
                dataset     TEXT NOT NULL,
                params_hash TEXT NOT NULL,
                params_json TEXT,
                payload_json TEXT,
                synced_at   TEXT,
                PRIMARY KEY (dataset, params_hash)
            )
            """
        )
        # Weekly advisory automation runs (P2 — analyse + recommend only).
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lingxing_auto_runs (
                id          TEXT PRIMARY KEY,
                started_at  TEXT,
                finished_at TEXT,
                status      TEXT,            -- collecting|analyzing|done|failed
                trigger     TEXT,            -- scheduled|manual
                scope_json  TEXT,
                metrics_json TEXT,
                proposals_json TEXT,
                summary     TEXT,
                error       TEXT
            )
            """
        )
        # P3 operation tickets (write ops: review → guardrails → human → execute).
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lingxing_op_ticket (
                id          TEXT PRIMARY KEY,
                created_at  TEXT,
                updated_at  TEXT,
                source      TEXT,            -- run:<id> | manual
                status      TEXT,
                intent_json TEXT,
                reviews_json TEXT,
                guardrail_json TEXT,
                snapshot_json TEXT,          -- pre-execution state for rollback
                result_json TEXT,
                decided_by  TEXT,
                error       TEXT
            )
            """
        )
        # Rule-engine optimizer runs (background jobs with progress + result).
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lingxing_optimizer_runs (
                id          TEXT PRIMARY KEY,
                sid         INTEGER,
                started_at  TEXT,
                finished_at TEXT,
                status      TEXT,            -- running|done|failed
                phase       TEXT,            -- human-readable current step
                done        INTEGER,         -- progress numerator
                total       INTEGER,         -- progress denominator
                summary     TEXT,
                result_json TEXT,
                error       TEXT
            )
            """
        )


def _audit(caller: str, tool: str, kind: str, args: Any, ok: bool,
           status: str, detail: str = "", latency_ms: int = 0) -> None:
    try:
        if isinstance(args, dict) and "next_token" in args:
            args = {**args, "next_token": "***"}
        raw = json.dumps(args, ensure_ascii=False, default=str) if args is not None else ""
        if len(raw) > 2000:
            raw = raw[:2000] + "…"
        conn = _connect()
        try:
            conn.execute(
                "INSERT INTO lingxing_audit "
                "(ts,caller,tool,kind,args_json,ok,status,detail,latency_ms) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), caller, tool, kind, raw,
                 1 if ok else 0, status, (detail or "")[:500], int(latency_ms)),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        # Audit must never break the call path; swallow.
        logger.debug("json.dumps 失败（旁路，已忽略）", exc_info=True)


def recent_audit(limit: int = 100) -> List[Dict[str, Any]]:
    try:
        conn = _connect()
        try:
            cur = conn.execute(
                "SELECT ts,caller,tool,kind,ok,status,detail,latency_ms "
                "FROM lingxing_audit ORDER BY id DESC LIMIT ?", (int(limit),))
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            conn.close()
    except Exception:
        return []


# --- global rate limiter (1 req/s) ------------------------------------------
class _RateLimiter:
    """Process-wide async limiter: serialises queries and spaces them >= 1s."""

    def __init__(self, min_interval: float) -> None:
        self._min = min_interval
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._min - (now - self._last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = time.monotonic()


_limiter = _RateLimiter(_RATE_MIN_INTERVAL_S)          # MCP backend (1/s hard limit)
_openapi_limiter = _RateLimiter(0.34)                 # OpenAPI backend (configurable)


# --- config helpers ---------------------------------------------------------
def _cfg() -> Dict[str, Any]:
    return _hs.load()


def _key() -> str:
    return (_hs.get("lingxing_mcp_key") or "").strip()


def _url() -> str:
    """领星 MCP 地址。**http 会被升到 https。**

    实测（2026-08-23）：``http://openmcp.lingxing.com/...`` 返回 302 跳到 https，
    而 httpx 默认**不跟随重定向**、POST 更不会 —— 表现是"地址填得对、key 也对，
    就是连不上"。历史默认值写的正是 http，存量安装库里存的也是 http，
    所以这里在读的时候纠正：只改默认值救不了已经存了 http 的那些机器。
    """
    url = (_hs.get("lingxing_mcp_url") or "").strip()
    if url.lower().startswith("http://") and "lingxing.com" in url.lower():
        return "https://" + url[len("http://"):]
    return url


def is_master_enabled() -> bool:
    return bool(_hs.get("lingxing_enabled"))


def is_operate_active() -> bool:
    """Write switch is active only if master+operate are on and not expired."""
    if not is_master_enabled():
        return False
    if not bool(_hs.get("lingxing_operate_enabled")):
        return False
    exp = (_hs.get("lingxing_operate_expires_at") or "").strip()
    if exp:
        try:
            expired = datetime.now(timezone.utc) >= datetime.fromisoformat(exp)
        except ValueError:
            expired = True  # unparseable expiry => treat as expired (fail closed)
        if expired:
            # 到期了就把配置也改回关：以前只在判断时当成关，配置里一直写着「开」，看着像开着却被拦
            try:
                _hs.save({"lingxing_operate_enabled": False, "lingxing_operate_expires_at": ""})
            except Exception:  # noqa: BLE001
                logger.debug("写开关到期回写失败（判断仍按关闭）", exc_info=True)
            return False
    return True


def _ticket_counts() -> Dict[str, int]:
    """Ticket status counts for the UI badge (awaiting_human / reviewing)."""
    out = {"awaiting_human": 0, "reviewing": 0, "executing": 0}
    try:
        conn = _connect()
        try:
            cur = conn.execute(
                "SELECT status, COUNT(*) FROM lingxing_op_ticket "
                "WHERE status IN ('awaiting_human','reviewing','executing') GROUP BY status")
            for status_, n in cur.fetchall():
                out[str(status_)] = int(n)
        finally:
            conn.close()
    except Exception:
        logger.debug("_connect 失败（旁路，已忽略）", exc_info=True)
    return out


def status() -> Dict[str, Any]:
    """Config/health snapshot for the UI (no secrets)."""
    cfg = _cfg()
    exp = (cfg.get("lingxing_operate_expires_at") or "").strip()
    remaining = 0
    if exp:
        try:
            remaining = max(0, int(
                (datetime.fromisoformat(exp) - datetime.now(timezone.utc)).total_seconds()))
        except ValueError:
            remaining = 0
    return {
        "key_present": bool(_key()),
        "url": _url(),
        "openapi_configured": _openapi.is_configured(),
        "openapi_host": (cfg.get("lingxing_openapi_host") or ""),
        # 最近一次真实换令牌的结果：ok=None 表示这次启动后还没试过。
        "connection": _openapi.connection_state(),
        "master_enabled": is_master_enabled(),
        "operate_enabled": bool(cfg.get("lingxing_operate_enabled")),
        "operate_active": is_operate_active(),
        "operate_expires_at": exp,
        "operate_remaining_seconds": remaining,
        # 开着而且没有到期时间 = 选了「一直开着，直到手动关」
        "operate_no_expiry": bool(cfg.get("lingxing_operate_enabled")) and not exp,
        "require_human": bool(cfg.get("lingxing_operate_require_human")),
        "circuit_reason": cfg.get("lingxing_circuit_reason") or "",
        "scope_stores": cfg.get("lingxing_scope_stores") or "",
        "scope_asins": cfg.get("lingxing_scope_asins") or "",
        "max_ops_per_run": cfg.get("lingxing_max_ops_per_run"),
        "max_change_pct": cfg.get("lingxing_max_change_pct"),
        "ticket_counts": _ticket_counts(),
    }


# --- MCP Streamable HTTP client ---------------------------------------------
class _McpSession:
    """One MCP session: initialize once, then call tools. Async context manager.

    Handshake (``initialize`` + ``notifications/initialized``) is NOT rate
    limited; only actual ``tools/*`` queries pass through the limiter.
    """

    def __init__(self, *, rate_limited: bool = True) -> None:
        url, key = _url(), _key()
        if not url:
            raise LingXingError("未配置领星 MCP 地址 (lingxing_mcp_url)")
        if not key:
            raise LingXingError("未配置领星 MCP 密钥 (lingxing_mcp_key)")
        self._url = url
        self._headers = {
            "X-Mcp-Key": key,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        self._rate_limited = rate_limited
        self._client: Optional[httpx.AsyncClient] = None
        self._state: dict = {"cfg": {"url": url, "headers": self._headers, "strict_handshake": True,
                                     "client_info": _CLIENT_INFO}, "seq": 0}

    async def __aenter__(self) -> "_McpSession":
        from app.services import custom_source_mcp as mcp

        self._client = httpx.AsyncClient(timeout=_REQUEST_TIMEOUT_S)
        self._state["client"] = self._client
        try:
            await mcp._initialize(self._state)
        except mcp.CustomSourceError as exc:
            await self._client.aclose()
            raise LingXingError(f"领星 MCP 初始化失败：{exc}") from exc
        return self

    async def __aexit__(self, *exc) -> None:
        from app.services import custom_source_mcp as mcp

        try:
            if self._client and self._state.get("session_id"):
                await self._client.delete(self._url, headers=mcp._session_headers(self._state))
        except httpx.HTTPError:
            logger.debug("领星会话已断开", exc_info=True)
        finally:
            if self._client:
                await self._client.aclose()
                self._client = None

    async def _rpc(self, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        from app.services import custom_source_mcp as mcp

        try:
            # 写请求也经此入口，保留唯一发送和原有速率限制，不使用重试包装。
            return await mcp._rpc(self._state, method, params or {})
        except mcp.CustomSourceError as exc:
            raise LingXingError(f"领星 MCP：{exc}") from exc

    async def list_tools(self) -> List[Dict[str, Any]]:
        from app.services.custom_source_mcp import CustomSourceError, collect_pages

        async def page(params):
            if self._rate_limited:
                await _limiter.acquire()
            return await self._rpc("tools/list", params or None)

        try:
            return await collect_pages(page)
        except CustomSourceError as exc:
            raise LingXingError(str(exc)) from exc

    async def call_tool(self, name: str, arguments: Dict[str, Any]) -> Any:
        if self._rate_limited:
            await _limiter.acquire()
        return await self._rpc("tools/call", {"name": name, "arguments": arguments or {}})


# --- public gateway API -----------------------------------------------------
async def probe(caller: str = "probe") -> Dict[str, Any]:
    """Connect with the configured key, run ``tools/list``, classify each tool.

    This is the P0 headline: it tells us the **real** tool inventory (and thus
    whether ad-write tools exist). Allowed whenever a key is present, even if
    the master switch is off — it is a read-only setup diagnostic.
    """
    t0 = time.monotonic()
    if not _key():
        _audit(caller, "tools/list", "meta", None, False, "denied", "no key")
        raise LingXingError("未配置领星 MCP 密钥，无法实测")
    try:
        async with _McpSession() as s:
            tools = await s.list_tools()
    except LingXingError as e:
        _audit(caller, "tools/list", "meta", None, False, "error", str(e),
               int((time.monotonic() - t0) * 1000))
        raise
    classified = {"read": [], "write": [], "unknown": []}
    for t in tools:
        name = t.get("name", "")
        kind = classify_tool(name)
        classified[kind].append({
            "name": name,
            "description": (t.get("description") or "")[:300],
        })
    out = {
        "tool_count": len(tools),
        "read": classified["read"],
        "write": classified["write"],
        "unknown": classified["unknown"],
        "has_write_tools": bool(classified["write"] or classified["unknown"]),
    }
    _audit(caller, "tools/list", "meta", {"count": len(tools)}, True, "ok",
           f"read={len(classified['read'])} write={len(classified['write'])} "
           f"unknown={len(classified['unknown'])}", int((time.monotonic() - t0) * 1000))
    return out


async def call_tool(tool: str, arguments: Optional[Dict[str, Any]] = None, *,
                    caller: str = "service", allow_write: bool = False) -> Any:
    """Policy-enforced tool call. P0 supports reads; writes require both the
    operate switch active AND ``allow_write`` (the P3 execution path passes it
    only after triple-review + human confirmation)."""
    arguments = arguments or {}
    if not is_master_enabled():
        _audit(caller, tool, "meta", arguments, False, "denied", "master disabled")
        raise LingXingError("领星集成未启用（总开关关闭）")
    kind = classify_tool(tool)
    if kind != "read":
        if not (allow_write and is_operate_active()):
            _audit(caller, tool, kind, arguments, False, "blocked",
                   "write blocked (operate switch off / not authorised)")
            raise LingXingError(f"写操作被拦截：{tool}（操作开关未开启或未授权）")
    t0 = time.monotonic()
    try:
        async with _McpSession() as s:
            result = await s.call_tool(tool, arguments)
    except LingXingError as e:
        _audit(caller, tool, kind, arguments, False, "error", str(e),
               int((time.monotonic() - t0) * 1000))
        raise
    _audit(caller, tool, kind, arguments, True, "ok", "",
           int((time.monotonic() - t0) * 1000))
    return result


async def call_read(tool: str, arguments: Optional[Dict[str, Any]] = None, *,
                    caller: str = "panel") -> Any:
    """Convenience for the read-only data plane (panels / AI analysis) — MCP."""
    if classify_tool(tool) != "read":
        raise LingXingError(f"{tool} 非只读工具，请走受控写通道")
    return await call_tool(tool, arguments, caller=caller, allow_write=False)


# --- OpenAPI backend (data + write operations) ------------------------------
def _openapi_limiter_for(acct_id: str) -> "_RateLimiter":
    """每个领星账号一个节流器：领星的令牌桶按账号算，两家公司的账号互不占额度。
    主账号沿用模块级的 _openapi_limiter（老代码、测试直接读它）。"""
    if acct_id == _accts.PRIMARY_ID:
        return _openapi_limiter
    lim = _openapi_limiters.get(acct_id)
    if lim is None:
        lim = _openapi_limiters[acct_id] = _RateLimiter(_openapi_limiter._min)
    return lim


_openapi_limiters: Dict[str, "_RateLimiter"] = {}

# 仅接管内置任务的上下文设置。排队、分页或请求返回时连接都可能已经改变。
scheduled_read_check: ContextVar[Optional[Callable[[], Awaitable[None]]]] = ContextVar(
    "scheduled_read_check", default=None,
)


async def _call_one(route: str, params: Dict[str, Any], method: str, caller: str, kind: str,
                    acct: "_accts.Account", *, cursor_v2: bool = False) -> Any:
    try:
        interval = max(0.05, float(_hs.get("lingxing_openapi_min_interval_ms")) / 1000.0)
    except (TypeError, ValueError):
        interval = _openapi_limiter._min
        logger.debug("读 lingxing_openapi_min_interval_ms 失败，沿用当前节流间隔", exc_info=True)
    owner = workspace_id()
    lim = _openapi_limiter_for(acct.id if owner is None else f"tradeos:{owner}:{acct.id}")
    lim._min = interval
    await lim.acquire()
    check = scheduled_read_check.get()
    if check is not None:
        if kind != "read":
            raise WriteNotSent("后台同步只允许读取")
        await check()
    if kind != "read" and not is_operate_active():
        _audit(caller, route, kind, params, False, "blocked", "write switch expired while waiting")
        raise WriteNotSent("等待接口期间操作开关已关闭，本单未发送")
    who = caller if acct.primary else f"{caller}@{acct.id}"
    t0 = time.monotonic()
    try:
        options = {"cursor_v2": True} if cursor_v2 else {}
        result = await _openapi.call(route, params, method=method, acct=acct, **options)
    except _openapi.LingXingOpenAPIError as e:
        if check is not None:
            await check()
        _audit(who, route, kind, params, False, "error", str(e),
               int((time.monotonic() - t0) * 1000))
        raise LingXingError(str(e) if acct.primary or not _accts.is_multi() else f"[{acct.name}] {e}") from e
    if check is not None:
        await check()
    _audit(who, route, kind, params, True, "ok", "",
           int((time.monotonic() - t0) * 1000))
    return result


async def call_openapi(route: str, params: Optional[Dict[str, Any]] = None, *,
                       method: str = "POST", caller: str = "service",
                       allow_write: bool = False, cursor_v2: bool = False,
                       read_account: Optional[str] = None) -> Any:
    """Policy-enforced LingXing OpenAPI call (same gating model as the MCP path).

    Reads pass when the master switch is on; writes additionally require the
    operate switch active AND ``allow_write`` (set only by the P3 execution path
    after triple-review + human confirmation).

    多账号（services/store_accounts）：参数里的 sid / sids 决定发给哪个账号；不带 sid 的
    查询发给每个启用账号再合并。只有主账号时走原来的单账号路径，一个字节都不变。"""
    params = params or {}
    if not is_master_enabled():
        _audit(caller, route, "meta", params, False, "denied", "master disabled")
        raise LingXingError("领星集成未启用（总开关关闭）")
    kind = _openapi.classify_route(route)
    if kind != "read":
        if not (allow_write and is_operate_active()):
            _audit(caller, route, kind, params, False, "blocked",
                   "write blocked (operate switch off / not authorised)")
            raise LingXingError(f"写操作被拦截：{route}（操作开关未开启或未授权）")
    # 汇率表只有月份参数。直接合并各账号的同月汇率会丢失「我的汇率」归属。
    if read_account is not None:
        if kind != "read" or "sid" in params or "sids" in params:
            raise LingXingError("指定领星账号仅限无店铺参数的只读查询")
        account = _accts.by_id(read_account)
        if not account or not account.enabled or not account.configured:
            raise LingXingError("指定的领星账号未启用或未配置")
        return await _call_one(route, params, method, caller, kind, account, cursor_v2=cursor_v2)
    if not _accts.is_multi():
        return await _call_one(route, params, method, caller, kind, _accts.primary(), cursor_v2=cursor_v2)

    targets = _accts.plan(params, _accts.active())
    if not targets:
        raise LingXingError("这些店铺所属的领星账号已停用或删除")
    if kind != "read" and len(targets) > 1:
        # 写操作一次只许落一个账号：跨账号的批量写拆不出原子性，宁可拒绝
        raise LingXingError("一次写操作不能同时改两个领星账号的店铺，请分开提交")
    is_sellers = route.strip("/").endswith("seller/lists")
    results: List[tuple] = []
    errors: List[str] = []
    for acct, p in targets:
        try:
            res = await _call_one(route, p, method, caller, kind, acct, cursor_v2=cursor_v2)
        except LingXingError as e:
            if len(targets) == 1:
                raise
            errors.append(str(e))
            logger.warning("领星多账号调用 %s 在账号 %s 失败：%s", route, acct.id, e)
            continue
        if isinstance(res, dict):
            _accts.rewrite_sids(res, acct)
            if is_sellers:
                _accts.tag_sellers(res, acct)
        results.append((acct, res))
    if not results:
        raise LingXingError("；".join(errors) or "所有领星账号都调用失败")
    merged = _accts.merge(results)
    if errors and isinstance(merged, dict):
        merged = {**merged, "_account_errors": errors}
    return merged


async def call_openapi_read(route: str, params: Optional[Dict[str, Any]] = None, *,
                            method: str = "POST", caller: str = "panel", cursor_v2: bool = False,
                            read_account: Optional[str] = None) -> Any:
    if _openapi.classify_route(route) != "read":
        raise LingXingError(f"{route} 命中写标记，请走受控写通道")
    return await call_openapi(route, params, method=method, caller=caller, allow_write=False,
                              cursor_v2=cursor_v2, read_account=read_account)


async def openapi_verify(caller: str = "probe") -> Dict[str, Any]:
    """End-to-end credential + signature check (token + one signed read)."""
    t0 = time.monotonic()
    try:
        res = await _openapi.verify()
    except _openapi.LingXingOpenAPIError as e:
        _audit(caller, "openapi/verify", "meta", None, False, "error", str(e),
               int((time.monotonic() - t0) * 1000))
        raise LingXingError(str(e)) from e
    _audit(caller, "openapi/verify", "meta", None, True, "ok",
           f"sellers={res.get('probe_seller_count')}", int((time.monotonic() - t0) * 1000))
    return res
