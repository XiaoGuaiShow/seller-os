"""Client bridge from SellerOS to the local IvyeaAgent HTTP API."""
from __future__ import annotations

import json
import logging
import hashlib
import hmac
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import httpx

from app.core.config import settings as ops_settings
from app.core import hub_settings
from app.core.errors import ServiceError
from app.services.agent_backends import host, host_link, model_access
from app.services.agent_backends.settings import agent_model
from app.services.model_endpoints import PROVIDER_BASE
from app.core.proc import no_window_kwargs
from app.core import secret_env as _secret_env
from app.services import company_knowledge_source as company

logger = logging.getLogger("seller_os.services.ivyea_agent")


DEFAULT_BASE_URL = "http://127.0.0.1:8765"
DEFAULT_TIMEOUT_SECONDS = 5.0
AUTOSTART_COOLDOWN_SECONDS = 20.0
_LAST_START_ATTEMPT = 0.0
_LAST_MODEL_SYNC_SIGNATURE = ""
# 本进程是否往 agent 推过一个**非空**视觉槽。用来区分"用户在界面上把槽位删了"
# （该推清除）和"ops 本来就没配过视觉槽"（不该碰 agent 那边，见 sync_model_settings）。
_VISION_SLOT_PUSHED = False


class IvyeaAgentError(RuntimeError):
    """Base error for IvyeaAgent bridge failures."""

    payload: dict[str, Any] = {}


class IvyeaAgentUnavailable(IvyeaAgentError):
    """The local IvyeaAgent service is not reachable."""


class IvyeaAgentNotFound(IvyeaAgentError):
    """The agent answered, but the requested resource does not exist (HTTP 404).

    和"服务挂了"必须分开：调用方常写成「agent 出错就回退旧后端」，而 404 是
    **正常答复**——"这张卡不存在"。混在一起会让一次普通的找不到，变成一次
    对已被摘除的旧依赖（GBrain）的调用。
    """


def is_loopback() -> bool:
    """agent 是不是就在本机。只有这样才能让它走回环地址回调 ops。"""
    host = urllib.parse.urlsplit(base_url()).hostname or ""
    return host in {"127.0.0.1", "localhost", "::1"}


def base_url() -> str:
    """Return the configured local IvyeaAgent base URL."""
    from app.core import hub_settings
    raw = (os.getenv("IVYEA_AGENT_URL") or str(hub_settings.get("ivyea_agent_url") or "") or DEFAULT_BASE_URL).strip()
    if not raw:
        raw = DEFAULT_BASE_URL
    if "://" not in raw:
        raw = f"http://{raw}"
    return raw.rstrip("/")


def token_configured() -> bool:
    return bool(_token())


def _find_ivyea_cli() -> str:
    from app.services.agent_backends import locate

    found = locate.bundled_cli() or shutil.which("ivyea")
    if found:
        return found
    candidates = [
        Path(sys.executable).resolve().parent / "ivyea",
        Path(sys.executable).resolve().parent / "ivyea.exe",
        ops_settings.root_dir / "server" / ".venv" / "bin" / "ivyea",
        ops_settings.root_dir / "server" / ".venv" / "Scripts" / "ivyea.exe",
        Path.home() / ".local" / "bin" / "ivyea",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return ""


def _service_bind() -> tuple[str, int] | None:
    parsed = urllib.parse.urlparse(base_url())
    host = parsed.hostname or "127.0.0.1"
    if host not in {"127.0.0.1", "localhost", "::1"}:
        return None
    port = int(parsed.port or (443 if parsed.scheme == "https" else 80))
    return host, port


def _timeout() -> float:
    raw = (os.getenv("IVYEA_AGENT_TIMEOUT") or "").strip()
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        return max(1.0, min(float(raw), 60.0))
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS


def _token() -> str:
    from app.core import hub_settings
    return (
        str(hub_settings.get("ivyea_agent_token") or "")
        or _secret_env.get("IVYEA_AGENT_TOKEN")
        or _secret_env.get("IVYEA_API_TOKEN")
        or ""
    ).strip()


def _url(path: str) -> str:
    if not path.startswith("/") or path.startswith("//") or "://" in path:
        raise ValueError("SellerAgent path must be an absolute local API path")
    return urllib.parse.urljoin(base_url() + "/", path.lstrip("/"))


def _decode_json(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
    except json.JSONDecodeError as exc:
        raise IvyeaAgentError(f"SellerAgent returned non-JSON response: {exc}") from exc
    if not isinstance(data, dict):
        raise IvyeaAgentError("SellerAgent returned a JSON value that is not an object")
    return data


def request_json(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Call IvyeaAgent and return a JSON object.

    This wrapper intentionally uses stdlib urllib so SellerOS does not need a
    new runtime dependency just to talk to the local agent.
    """
    from app.core.security import workspace_id
    if workspace_id() is not None and path.startswith(("/v1/knowledge", "/v1/retrieval", "/v1/memory")):
        raise IvyeaAgentError("个人账号不能访问共享知识和记忆")
    method = method.upper().strip()
    data = None
    headers = {
        "Accept": "application/json",
        "User-Agent": "SellerOS-IvyeaAgent-Bridge/1",
    }
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    auth = _token()
    if auth:
        headers["Authorization"] = f"Bearer {auth}"
    req = urllib.request.Request(_url(path), data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout or _timeout()) as resp:
            return _decode_json(resp.read())
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        detail = ""
        body: dict[str, Any] = {}
        if raw:
            try:
                body = _decode_json(raw)
                detail = str(body.get("detail") or body.get("error") or body)
            except IvyeaAgentError:
                detail = raw.decode("utf-8", errors="replace")[:500]
        msg = f"SellerAgent HTTP {exc.code}: {detail or exc.reason}"
        # 404 单独成类：它是**正常答复**（"这东西不存在"），不是故障。调用方普遍
        # 写成「agent 出错就回退旧后端」，混在一起会让一次普通的找不到，变成一次
        # 对已摘除依赖的调用。
        if exc.code == 404:
            raise IvyeaAgentNotFound(msg) from exc
        err = IvyeaAgentError(msg)
        # 4xx 的正文往往就是答复（"有冲突""正在跑"），留给调用方按正常结果处理
        err.payload = body if 400 <= exc.code < 500 else {}
        raise err from exc
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        raise IvyeaAgentUnavailable(str(exc)) from exc


def request_stream(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> Any:
    """Yield raw bytes from an IvyeaAgent streaming endpoint."""
    from app.core.security import workspace_id
    if workspace_id() is not None and path.startswith(("/v1/knowledge", "/v1/retrieval", "/v1/memory")):
        raise IvyeaAgentError("个人账号不能访问共享知识和记忆")
    method = method.upper().strip()
    data = None
    headers = {
        "Accept": "text/event-stream",
        "User-Agent": "SellerOS-IvyeaAgent-Bridge/1",
    }
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    auth = _token()
    if auth:
        headers["Authorization"] = f"Bearer {auth}"
    req = urllib.request.Request(_url(path), data=data, headers=headers, method=method)

    def _chunks() -> Any:
        try:
            with urllib.request.urlopen(req, timeout=timeout or _timeout()) as resp:
                # read1 = "把现在已经到的字节给我"，read = "凑够 4096 或等到流结束"。
                # 必须用 read1：SSE 是低速率长连接，事件一到就得往下游转。
                # 用 read 时，agent 发完几百字节就停下来等（等人工审批、等一个几分钟
                # 的慢工具），这几百字节会一直卡在这里凑不满 4096——前端因此收不到
                # 审批卡，也看不到中途的步骤事件，看起来就像"卡死了"。
                # 顺带也修掉了正常轮次里 token 按 4KB 一坨才吐出来的顿挫感。
                reader = getattr(resp, "read1", None)
                while True:
                    chunk = reader(65536) if reader is not None else resp.read(4096)
                    if not chunk:
                        break
                    yield chunk
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            detail = raw.decode("utf-8", errors="replace")[:500] if raw else str(exc.reason)
            yield _sse_error(f"SellerAgent HTTP {exc.code}: {detail}")
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            yield _sse_error(f"SellerAgent 不可用：{exc}")

    return _chunks()


def _sse_error(detail: str) -> bytes:
    return (
        "event: error\n"
        f"data: {json.dumps({'ok': False, 'error': 'bridge_error', 'detail': detail}, ensure_ascii=False)}\n\n"
    ).encode("utf-8")


def availability() -> dict[str, Any]:
    """Best-effort health payload for UI status cards."""
    result: dict[str, Any] = {
        "ok": True,
        "available": False,
        "base_url": base_url(),
        "token_configured": token_configured(),
        "health": None,
        "error": "",
    }
    try:
        result["health"] = request_json("GET", "/health", timeout=2.0)
        result["available"] = bool(isinstance(result["health"], dict) and result["health"].get("ok"))
    except IvyeaAgentError as exc:
        result["ok"] = False
        result["error"] = str(exc)
    return result


def start_local_service() -> dict[str, Any]:
    bind = _service_bind()
    if not bind:
        return {"ok": False, "error": "auto_start_only_supports_localhost", "base_url": base_url()}
    host, port = bind

    cli = _find_ivyea_cli()
    if not cli:
        return {"ok": False, "error": "ivyea_cli_not_found"}
    cmd = [cli, "self", "service-start", "--host", host, "--port", str(port)]
    token = _token()
    from app.core.proc import child_env as _scrubbed_env
    env = _scrubbed_env()   # 其余凭据不往下传
    if token:
        env["IVYEA_API_TOKEN"] = token
        cmd.extend(["--api-token", token])
    # 输出**落临时文件而不是管道**。这条命令要起一个守护进程，而在 Windows 上
    # 守护进程会继承管道的写端 —— 于是 subprocess.run 的 reader 线程永远等不到
    # EOF，连它自己 18 秒的 timeout 都会越过去，调用方就永久卡死。
    # （实测：Windows CI 上整个测试作业挂了 25 分钟，堆栈停在 `_readerthread`。）
    # 文件句柄没有这个问题：守护进程照样可以持有它，但这边不需要等任何人。
    try:
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc = subprocess.run(
                cmd,
                cwd=str(ops_settings.root_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                timeout=18,
                **no_window_kwargs(),
            )
            out.seek(0)
            err.seek(0)
            stdout = out.read().decode("utf-8", "replace")
            stderr = err.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "command": " ".join(cmd)}
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "command": " ".join(cmd[:6]),
        "stdout": stdout[-2000:],
        "stderr": stderr[-2000:],
    }


def adopt_legacy_brain(status: dict[str, Any]) -> bool:
    """主脑没配、只配过老的「全局兜底」的用户：把那套账号补给主脑（只会发生一次）。补了返回 True。"""
    if not status.get("available"):
        return False
    from app.core import settings_migrate
    model = (status.get("health") or {}).get("model") if isinstance(status.get("health"), dict) else {}
    model = model if isinstance(model, dict) else {}
    ready = bool(model.get("model")) and not str(model.get("key_status") or "missing").startswith("missing")
    try:
        if not settings_migrate.adopt_brain(ready):
            return False
        sync_model_settings()
        return True
    except Exception:  # noqa: BLE001
        logger.warning("主脑补配失败（旁路）", exc_info=True)
        return False


def ensure_available() -> dict[str, Any]:
    global _LAST_START_ATTEMPT
    current = availability()
    if current.get("available"):
        try:
            adopt_legacy_brain(current)
            sync_model_settings()
        except IvyeaAgentError:
            logger.debug("sync_model_settings 失败（旁路，已忽略）", exc_info=True)
        current["auto_start"] = {"attempted": False, "reason": "already_available"}
        return current
    from app.core import hub_settings
    configured_auto = hub_settings.get("ivyea_agent_auto_start")
    auto_start = configured_auto if isinstance(configured_auto, bool) else os.getenv("IVYEA_AGENT_AUTO_START", "1").lower() not in {"0", "false", "no"}
    if not auto_start:
        current["auto_start"] = {"attempted": False, "reason": "disabled"}
        return current
    now = time.time()
    if now - _LAST_START_ATTEMPT < AUTOSTART_COOLDOWN_SECONDS:
        current["auto_start"] = {"attempted": False, "reason": "cooldown"}
        return current
    _LAST_START_ATTEMPT = now
    started = start_local_service()
    refreshed = availability()
    if refreshed.get("available"):
        try:
            adopt_legacy_brain(refreshed)
            sync_model_settings()
        except IvyeaAgentError:
            logger.debug("sync_model_settings 失败（旁路，已忽略）", exc_info=True)
    refreshed["auto_start"] = {"attempted": True, "result": started}
    return refreshed


def bootstrap() -> dict[str, Any]:
    return request_json("GET", "/v1/system/bootstrap")


def manifest() -> dict[str, Any]:
    return request_json("GET", "/v1/manifest")


def _check_turn(payload: dict) -> None:
    raw = str(payload.get("model") or "").strip()
    if raw.startswith(host.TEXT_PREFIX):
        raise ServiceError(400, "文本模型不能通过主脑接口调用。")
    if not raw:
        # 只跟随主脑时也要防止外部变更使已停用的服务重新接管请求。
        cfg = hub_settings.load()
        if cfg.get("model_access"):
            active = request_json("GET", "/health", timeout=2.0).get("model") or {}
            provider = str(active.get("provider") or "")
            model_access.require(provider, str(active.get("model") or ""), cfg, current=provider)
        return
    provider, sep, name = raw.partition(":")
    if not sep or not name or name != name.strip():
        raise ServiceError(400, "请选择包含服务商的有效模型。")
    require_model(provider, name)


def chat(payload: dict[str, Any]) -> dict[str, Any]:
    _check_turn(payload)
    # 复杂运营任务一轮可跑 10 分钟以上（多次模型往返 + 慢 MCP 工具），180s 会把
    # 仍在健康执行的轮次掐断——serve 端独立跑完落盘，用户却看到"超时"。
    return request_json("POST", "/v1/chat", payload, timeout=max(_timeout(), 900.0))


def chat_stream(payload: dict[str, Any]) -> Any:
    _check_turn(payload)
    # 这是"单次 read 无字节"的静默超时：单个慢工具（如市场调研 MCP）可能几分钟
    # 不产出任何 SSE 字节。serve 端已加 15s 心跳；900s 是老版本 serve 的兜底。
    return request_stream("POST", "/v1/chat/stream", payload, timeout=max(_timeout(), 900.0))


def chat_rewind(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/chat/rewind", payload, timeout=max(_timeout(), 60.0))


def search_status() -> dict[str, Any]:
    return request_json("GET", "/v1/config/search")


def search_configure(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/config/search", payload, timeout=max(_timeout(), 40.0))


def chat_available() -> bool:
    """True when the local IvyeaAgent service answers /v1/health.

    Used by the knowledge-base chat to decide whether to route a turn through
    the governed IvyeaAgent brain (its built-in Amazon knowledge base) instead
    of the legacy Hermes/global fallback.
    """
    try:
        return bool(availability().get("available"))
    except Exception:  # noqa: BLE001 — availability must never raise into chat
        return False


def chat_stream_events(payload: dict[str, Any]) -> Any:
    """Yield (event_name, data_dict) parsed from the /v1/chat/stream SSE bytes.

    The IvyeaAgent service writes frames as ``event: <name>\\n data: <json>\\n\\n``
    (see ivyea_agent/service.py:_sse_send). Heartbeat/comment lines (``:`` …) and
    blank frames are skipped. This is a blocking generator (stdlib urllib); call
    it from a worker thread when driving an async SSE response.
    """
    buffer = b""
    for chunk in chat_stream(payload):
        if not chunk:
            continue
        buffer += chunk
        while b"\n\n" in buffer:
            frame, buffer = buffer.split(b"\n\n", 1)
            event = "message"
            data_lines: list[str] = []
            for line in frame.split(b"\n"):
                if line.startswith(b"event:"):
                    event = line[6:].strip().decode("utf-8", "replace")
                elif line.startswith(b"data:"):
                    data_lines.append(line[5:].strip().decode("utf-8", "replace"))
            if not data_lines:
                continue
            raw = "\n".join(data_lines)
            try:
                data = json.loads(raw)
            except Exception:  # noqa: BLE001 — tolerate non-JSON payloads
                data = {"text": raw}
            yield event, data


def chat_sessions(limit: int = 20) -> dict[str, Any]:
    # 上限 100 曾把左栏的分页顶死：ops 明明传 200，拿回来永远只有 100 条，
    # 而磁盘上的会话早超过这个数 —— 第 101 条往后的历史等于不存在。
    # agent 那边是本地文件扫描，实测 162 个会话热态 55ms，放到 500 不成问题。
    safe_limit = max(1, min(int(limit or 20), 500))
    return request_json("GET", f"/v1/chat/sessions?limit={safe_limit}")


def _paging_int(value: Any, default: int) -> int:
    """转不成整数就回默认值。

    不是过度防御：这个函数既被 HTTP 路由调用（那条路 FastAPI 已经校验过），也被
    ops 内部直接调用 —— 直接调用时拿到的是路由签名里的 `Query(...)` 默认对象，
    int() 它会直接抛 TypeError，表现为"打开会话 500"。
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def chat_session(session_id: str, turns: Any = 8, before: Any = None) -> dict[str, Any]:
    """历史会话详情，按**轮**分页（agent ≥ v1.10.3；老 agent 忽略这两个参数）。"""
    safe_id = urllib.parse.quote(session_id.strip(), safe="")
    query = f"?turns={max(1, min(_paging_int(turns, 8), 100))}"
    if before is not None:
        query += f"&before={max(0, _paging_int(before, 0))}"
    return request_json("GET", f"/v1/chat/sessions/{safe_id}{query}")


def chat_session_live(session_id: str, from_seq: int = 0) -> Any:
    """接进这条会话**正在跑的那一轮**：先回放已发生的事件，再实时跟随。

    这是"切走再回来 / 刷新 / 换台机器还能看到进度"的那条路。轮次本身跟这条连接
    没有关系（agent 侧独立跑），所以随便接随便断。

    超时必须给足：这条连接要挂到轮次结束，而一轮可以跑几十分钟。agent 每 15 秒
    发一次 SSE 注释保活，所以"静默超时"不会误伤。
    """
    safe_id = urllib.parse.quote(session_id.strip(), safe="")
    return request_stream("GET", f"/v1/chat/sessions/{safe_id}/live?from={max(0, int(from_seq or 0))}",
                          timeout=max(_timeout(), 3600.0))


def chat_session_delete(session_id: str) -> dict[str, Any]:
    safe_id = urllib.parse.quote(session_id.strip(), safe="")
    return request_json("DELETE", f"/v1/chat/sessions/{safe_id}")


def chat_create(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/chat/sessions", payload)


def chat_import(payload: dict[str, Any]) -> dict[str, Any]:
    """Seed an agent session with pre-existing messages (migration, no LLM turn)."""
    return request_json("POST", "/v1/chat/sessions/import", payload)


def chat_permission(payload: dict[str, Any]) -> dict[str, Any]:
    """把一次审批决策回送给 daemon，解开阻塞在该步的轮次。"""
    return request_json("POST", "/v1/chat/permission", payload, timeout=20.0)


def chat_inject(payload: dict[str, Any]) -> dict[str, Any]:
    """把一条追加指令投进**正在跑的那一轮**（agent ≥ v1.16.0）。

    回包里的 `accepted` 才是答案：没有活轮时 agent 明确不收（accepted=false），
    调用方据此把这句话当成下一轮发出去 —— "这句话到底进没进去"必须有个准信。
    """
    return request_json("POST", "/v1/chat/inject", payload, timeout=20.0)


def chat_question(payload: dict[str, Any]) -> dict[str, Any]:
    """回送一次选项卡的选择，解开阻塞在 ask_user_question 上的那一步。"""
    return request_json("POST", "/v1/chat/question", payload, timeout=20.0)


def chat_cancel(payload: dict[str, Any]) -> dict[str, Any]:
    """真的停掉这条会话正在跑的那一轮（agent ≥ v1.16.0）。

    回包里的 `cancelled` 才是答案：False = 这条会话本来就没有在跑的轮次。
    老 agent 没有这个端点 —— 调用方拿到 404/502 时要照实说"停不掉"，
    绝不能显示"已停止"却其实什么都没停。
    """
    return request_json("POST", "/v1/chat/cancel", payload, timeout=20.0)


def chat_live_sessions() -> dict[str, Any]:
    """此刻真的有一轮在跑的会话（agent ≥ v1.16.0）。左栏的闪烁标记读它。

    读的是 agent 的内存态，不扫会话文件 —— 这个接口会被几秒问一次。
    老 agent 没有这个端点：调用方拿到 None 时**不要**当成"一条都没在跑"，
    那会让正在执行的会话看着像已经停了；应该退回"不显示这个标记"。
    """
    return request_json("GET", "/v1/chat/live-sessions", timeout=5.0)


def pending_permissions() -> list[str] | None:
    """agent 此刻**真的还卡在等人点**的审批 id（agent ≥ v1.16.1）。

    用来给「待审批」页对账：我们自己那张表是流水账，只有决策/超时帧回到 ops 才销账，
    所以页面关掉、断网、agent 重启之后，早就作废的那一步会永远挂在待审批里。

    拿不到就返回 None（老 agent 没这个端点、或者 agent 没起）—— 调用方据此退回按
    时间兜底，绝不能把"问不到"当成"一条都不在等"，那会把真正等着的审批一把清掉。
    """
    try:
        data = request_json("GET", "/v1/chat/permissions/pending", timeout=5.0)
    except (IvyeaAgentUnavailable, IvyeaAgentNotFound, IvyeaAgentError):
        return None            # 问不到 ≠ 没有
    rows = data.get("pending")
    return [str(x) for x in rows] if isinstance(rows, list) else None


def skills() -> dict[str, Any]:
    """agent 侧技能库（内置 skills_builtin + ~/.ivyea/skills）。

    与 SellerOS 自己的 Skill 中心（~/.hermes/skills，走 services/skill_repo.py）是
    两个库：这个是 agent 跑一轮时真正能加载进 system prompt 的那套，任务台的
    「技能」选择器要的就是它。
    """
    return request_json("GET", "/v1/skills")


def skills_search(query: str, limit: int = 8) -> dict[str, Any]:
    safe_q = urllib.parse.quote(query.strip(), safe="")
    safe_limit = max(1, min(int(limit or 8), 50))
    return request_json("GET", f"/v1/skills/search?q={safe_q}&limit={safe_limit}")


_CODEX_ID = "openai-codex"
_CATALOG_TTL = 15 * 60
_CATALOG_LOCK = threading.Lock()


class _CatalogLoginError(IvyeaAgentError):
    """授权不可确认时不能沿用上次清单。"""


def _catalog_scope() -> str:
    """登录文件版本只取文件元数据，不读登录内容。换号、续期或更改服务地址都会失效。"""
    if not is_loopback():
        return ""
    try:
        from ivyea_agent import config, oauth_auth
        data_dir = request_json("GET", "/health", timeout=2.0).get("data_dir")
        if not data_dir or Path(data_dir).resolve() != Path(config.IVYEA_DIR).resolve():
            return ""
        st = oauth_auth.auth_path().stat()
        generation = (base_url(), data_dir, st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
        return hashlib.sha256(repr(generation).encode()).hexdigest()
    except (ImportError, AttributeError, OSError, IvyeaAgentError):
        return ""


def _catalog_path() -> Path:
    return Path(ops_settings.data_dir) / "cache" / "seller-agent-codex-models.json"


def _last_catalog(scope: str) -> tuple[list[str], float]:
    if scope:
        try:
            data = json.loads(_catalog_path().read_bytes())
            models = data["models"]
            age = time.time() - float(data["at"])
            if (data["scope"] == scope and 0 <= age and isinstance(models, list)
                    and all(isinstance(m, str) and m for m in models)):
                return models, age
        except (OSError, KeyError, TypeError, ValueError):
            pass
    return [], 0


def _save_catalog(scope: str, models: list[str]) -> None:
    dest = _catalog_path()
    dest.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, mode="w", delete=False) as f:
        json.dump({"scope": scope, "at": time.time(), "models": models}, f)
    try:
        os.replace(f.name, dest)
    finally:
        Path(f.name).unlink(missing_ok=True)


def _subscription_models(force: bool) -> tuple[list[str], str, str]:
    # 三个入口共用，避免并发打开时重复查询。响应里的内置候选绝不写入缓存。
    with _CATALOG_LOCK:
        scope = _catalog_scope()
        previous, age = _last_catalog(scope)
        if previous and age < _CATALOG_TTL and not force and _catalog_scope() == scope:
            return previous, "cache", ""
        try:
            result = provider_models(_CODEX_ID, refresh=True)
            catalog = result.get("catalog") or {}
            models = catalog.get("models")
            if (not result.get("ok") or not catalog.get("ok") or catalog.get("source") != "live"
                    or not isinstance(models, list) or not models
                    or not all(isinstance(m, str) and m for m in models)):
                raise IvyeaAgentError("没有取得实时目录")
        except _CatalogLoginError:
            try:
                _catalog_path().unlink(missing_ok=True)
            except OSError:
                pass
            return [], "unavailable", "无法确认订阅授权，请检查服务端登录。"
        except IvyeaAgentError:
            if previous and _catalog_scope() == scope:
                return previous, "stale", "刷新失败，正在显示当前登录上次获取的模型。"
            return [], "unavailable", "暂时无法获取订阅模型，请检查连接后刷新。"
        if scope != _catalog_scope():
            return [], "unavailable", "登录状态已变化，请刷新模型列表。"
        models = list(dict.fromkeys(models))
        if scope:
            try:
                _save_catalog(scope, models)
            except OSError:
                return models, "live", "已获取实时模型，但未能保存缓存。"
        return models, "live", ""


def require_model(provider: str, name: str) -> None:
    cfg = hub_settings.load()
    current = model_access.saved_primary(cfg)[0]
    if not current and provider not in (cfg.get("model_access") or {}):
        current = str((request_json("GET", "/health", timeout=2.0).get("model") or {}).get("provider") or "")
    model_access.require(provider, name, cfg, current=current)


def _access_rows(rows: list[dict], active: dict, cfg: dict) -> list[dict]:
    saved, saved_model = model_access.saved_primary(cfg)
    current = active.get("provider")
    result = []
    for row in rows:
        key = row["id"]
        locked = key in (current, saved)
        protected = [name for p, name in ((current, active.get("model")), (saved, saved_model)) if p == key and name]
        enabled, disabled = model_access.rule(cfg, key, default=locked)
        result.append({**row, "enabled": enabled, "disabled_models": disabled,
                       "protected": locked, "protected_models": list(dict.fromkeys(protected))})
    return result


def _management_rows(rows: list[dict], active: dict, cfg: dict) -> list[dict]:
    # 设置页还支持少量仅通过兼容接口接入的服务商。
    known = {p["id"] for p in rows}
    extra = set(PROVIDER_BASE) | {active.get("provider"), model_access.saved_primary(cfg)[0]}
    extras = [{"id": k, "label": k, "models": [], "key_status": "missing"}
              for k in sorted(filter(None, extra)) if k not in known]
    result = [*rows, *_access_rows(extras, active, cfg)]
    if host_link.snapshot().is_file():
        local = host_link.read()
        for key, backend in host.BACKENDS.items():
            item = local.get(key) or {}
            enabled, hidden = model_access.rule(cfg, key, default=backend.enabled_by_default(cfg))
            chosen = agent_model(key)
            locked = key == cfg.get("global_agent")
            result.append({"id": key, "label": backend.label, "models": item.get("models", []),
                           "local": True, "key_status": "valid" if item.get("login") else "missing",
                           "enabled": enabled, "disabled_models": hidden, "protected": locked,
                           "protected_models": [chosen] if locked and chosen else []})
    return result


def model_providers(refresh: str = "", *, manage: bool = False) -> dict[str, Any]:
    try:
        result = request_json("GET", "/v1/model/providers")
    except IvyeaAgentError:
        # 文本通道独立运行。管理页仍须完整核对主脑，避免在未知状态下修改开关。
        text = host.text_directory()
        if manage or refresh or not text:
            raise
        return {"ok": True, "providers": [], "text_agents": text,
                "directory_warning": "暂时无法连接 SellerAgent，仅列出可用的文本智能体。"}
    try:
        active = request_json("GET", "/health", timeout=2.0).get("model") or {}
    except IvyeaAgentError:
        active = {}
    cfg = hub_settings.load()
    current = str(active.get("model") or "")
    if current and active.get("provider"):
        result["active"] = {"provider": active["provider"], "model": current}
    rows = _access_rows(result.get("providers") or [], active, cfg)
    for row in rows:
        managed = row.get("id") == _CODEX_ID
        if managed and not row["enabled"]:
            row.update(models=[], model_count=0, default_model="")
        elif managed:
            if row.get("key_status") in {"authenticated", "authenticated+refresh", "expired+refresh", "valid"}:
                names, source, warning = _subscription_models(force=refresh == _CODEX_ID)
            else:
                names, source, warning = [], "unavailable", "请先登录服务端订阅。"
            row.update(models=names, model_count=len(names), catalog_source=source, catalog_warning=warning)
            if row.get("default_model") not in names:
                row["default_model"] = ""
        if current and row.get("id") == active.get("provider"):
            result["active"] = {"provider": row["id"], "label": row.get("label"), "model": current}
            row["current_model"] = current
            if not managed:
                row["models"] = list(dict.fromkeys([current, *(row.get("models") or [])]))
                row["model_count"] = len(row["models"])
    result["providers"] = [model_access.visible(row) for row in rows if row["enabled"]]
    if host.allowed():
        result["text_agents"] = host.text_directory()
    if manage:
        result["management"] = _management_rows(rows, active, cfg)
        result["config_aliases"] = model_access.CONFIG_ALIASES
    return result


def _codex_models(payload: Any) -> list[str]:
    """只返回 Codex 选择器公开的 slug。隐藏的内部模型不能当作可选项。"""
    rows = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    visible = [
        row for row in rows if isinstance(row, dict) and row.get("visibility") == "list"
        and isinstance(row.get("slug"), str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", row["slug"])
    ]
    visible.sort(key=lambda row: row["priority"] if isinstance(row.get("priority"), int) else float("inf"))
    return list(dict.fromkeys(row["slug"] for row in visible))


def _live_codex_models() -> list[str]:
    # IvyeaAgent 1.16.12 已在 provider_models 请求中处理 OAuth 续期，但只返回内置型号。
    # 只复用同一实例的 SDK 登录，不从环境变量、CLI 或其他工作台借用账号。
    if not is_loopback():
        raise IvyeaAgentError("远程 IvyeaAgent 暂不支持刷新 Codex 清单")
    try:
        from ivyea_agent import config, oauth_auth
        from ivyea_agent.providers.codex_provider import CodexProvider

        data_dir = request_json("GET", "/health", timeout=2.0).get("data_dir")
        if not data_dir or Path(data_dir).resolve() != Path(config.IVYEA_DIR).resolve():
            raise _CatalogLoginError("无法确认工作台的 Codex 登录目录")
        token = oauth_auth.get_token("openai-codex")
        if not token:
            raise _CatalogLoginError("请先在工作台登录 OpenAI Codex OAuth")
        provider = CodexProvider(token, "", "https://chatgpt.com/backend-api/codex")
        # Codex 的 models 端点按客户端协议版本返回清单。固定官方地址，不跟随重定向。
        response = httpx.get(
            "https://chatgpt.com/backend-api/codex/models",
            headers=provider._headers(), params={"client_version": "0.177.3"},
            follow_redirects=False, timeout=8.0,
        )
        if response.status_code in (401, 403):
            raise _CatalogLoginError("Codex 拒绝访问，请检查工作台登录状态和账号权限")
        if response.status_code != 200:
            raise IvyeaAgentError(f"Codex 清单请求失败（HTTP {response.status_code}）")
        models = _codex_models(response.json())
        if not models:
            raise IvyeaAgentError("Codex 没有返回可选模型")
        return models
    except IvyeaAgentError:
        raise
    except httpx.HTTPError:
        raise IvyeaAgentError("连接 Codex 失败，请稍后再试") from None
    except Exception:
        # SDK 异常和上游响应可能含有账号信息，不转发给页面或日志。
        raise IvyeaAgentError("无法读取 Codex 清单，请检查 IvyeaAgent 版本和登录状态") from None


def provider_models(provider_id: str, refresh: bool = False) -> dict[str, Any]:
    suffix = "?refresh=1" if refresh else ""
    safe_id = urllib.parse.quote(provider_id.strip(), safe="")
    result = request_json("GET", f"/v1/model/providers/{safe_id}/models{suffix}")
    catalog = result.get("catalog") or {}
    if (refresh and safe_id == "openai-codex" and result.get("ok")
            and catalog.get("source") == "builtin"
            and catalog.get("error") == "provider has no supported live model catalog endpoint"):
        models = _live_codex_models()
        catalog.update(models=models, ok=True, source="live", error="")
    return result


# ── 订阅制 provider 的登录（agent ≥ v1.15.5）────────────────────────────────
# Claude 订阅 / Codex / Gemini / Qwen / Copilot 不是填 key 而是走 OAuth，此前只有
# agent 的 CLI 能做。这里只做透传：凭据全程留在 agent 那边，ops 不落盘、不回显。

def auth_status() -> dict[str, Any]:
    return request_json("GET", "/v1/auth")


def auth_start(provider_id: str) -> dict[str, Any]:
    safe = urllib.parse.quote(provider_id.strip(), safe="")
    # 要真发一次外网请求去要设备码/授权链接，默认 8 秒常常不够。
    return request_json("POST", f"/v1/auth/{safe}/start", {}, timeout=max(_timeout(), 40.0))


def auth_poll(provider_id: str, session: str) -> dict[str, Any]:
    safe = urllib.parse.quote(provider_id.strip(), safe="")
    return request_json("POST", f"/v1/auth/{safe}/poll", {"session": session},
                        timeout=max(_timeout(), 40.0))


def auth_complete(provider_id: str, session: str, value: str) -> dict[str, Any]:
    safe = urllib.parse.quote(provider_id.strip(), safe="")
    return request_json("POST", f"/v1/auth/{safe}/complete",
                        {"session": session, "value": value}, timeout=max(_timeout(), 60.0))


def auth_logout(provider_id: str) -> dict[str, Any]:
    safe = urllib.parse.quote(provider_id.strip(), safe="")
    return request_json("POST", f"/v1/auth/{safe}/logout", {}, timeout=max(_timeout(), 30.0))


def model_catalog(payload: dict[str, Any]) -> dict[str, Any]:
    """任意 OpenAI 兼容端点的模型清单（agent ≥ v1.15.4）。

    provider_models() 只认 agent 内置 provider 表里那几家、密钥也只从 agent 自己的
    .env 取；ops 的视觉槽/生图槽常指向内置表里没有的中转商，密钥又存在 ops 这边。
    """
    # 取清单要真发一次外网请求，默认 8 秒常常不够（中转商动辄 3~5 秒）。
    return request_json("POST", "/v1/model/catalog", payload, timeout=max(_timeout(), 20.0))


def provider_probe(provider_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    require_model(provider_id.strip(), str(payload.get("model") or "").strip())
    safe_id = urllib.parse.quote(provider_id.strip(), safe="")
    return request_json("POST", f"/v1/model/providers/{safe_id}/probe", payload)


def configure_model(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/model/configure", payload, timeout=max(_timeout(), 60.0))


def _agent_provider_payload(settings: dict[str, Any]) -> dict[str, Any] | None:
    provider = str(settings.get("ivyea_agent_provider") or "").strip()
    model = str(settings.get("ivyea_agent_model") or "").strip()
    api_key = str(settings.get("ivyea_agent_api_key") or "").strip()
    base_url = str(settings.get("ivyea_agent_base_url") or "").strip()
    if not any((provider, model, api_key, base_url)):
        return None
    if not provider:
        provider = "custom" if base_url else "deepseek"
    payload = {
        "provider": provider,
        "model": model,
        "base_url": base_url,
        "api_key": api_key,
    }
    return {k: v for k, v in payload.items() if v not in ("", None)}


def configure_vision(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/config/vision", payload, timeout=max(_timeout(), 30.0))


def _agent_vision_payload(settings: dict[str, Any]) -> dict[str, Any]:
    """把 Hub Settings 的独立视觉槽组成 agent 的 /v1/config/vision 入参。

    这是 agent 视觉三档里 T2（旁路代读）的模型来源。下推而不是让 agent 自己配，
    是为了让用户在 SellerOS 界面配一次就同时对网页和 CLI 生效——两边各配一份
    必然长期不一致。

    槽位为空时返回 {"model": ""}，agent 端把空 model 当作**清除**。但要不要真把这个
    清除推出去，由 sync_model_settings 判断——见那里的"绝不主动清除"。

    这里按**传入的 settings** 解析而不是直接调那个函数：sync_model_settings 允许
    调用方显式传一份 settings（同步前预演、测试都用这条路），复用那个函数会让它
    绕过入参去读全局配置，同步的就不是调用方给的那一份了。
    """
    def _pick(provider_key: str, key_key: str, base_key: str, model_key: str) -> dict[str, Any] | None:
        provider = str(settings.get(provider_key) or "").strip().lower()
        api_key = str(settings.get(key_key) or "").strip()
        base_url = str(settings.get(base_key) or "").strip()
        model = str(settings.get(model_key) or "").strip()
        if not api_key or not model:
            return None
        return {
            "provider": provider or ("custom" if base_url else ""),
            "model": model,
            "base_url": base_url,
            "api_key": api_key,
        }

    return _pick("vision_provider", "vision_api_key", "vision_base_url", "vision_model") or {"model": ""}


def sync_model_settings(settings: dict[str, Any] | None = None, force: bool = False) -> dict[str, Any]:
    """Best-effort push of the IvyeaAgent model slot from Hub Settings.

    连同**视觉槽**一起推：主脑和视觉模型是同一次配置动作的两半，分两条路同步
    必然出现"主脑换了、视觉槽还是旧的"。
    """
    global _LAST_MODEL_SYNC_SIGNATURE
    if settings is None:
        from app.core import hub_settings
        settings = hub_settings.load()
    payload = _agent_provider_payload(settings)
    vision_payload = _agent_vision_payload(settings)
    if not payload and not vision_payload:
        return {"ok": True, "skipped": True, "reason": "ivyea_agent_model_unconfigured"}

    signature = json.dumps({"model": payload, "vision": vision_payload},
                           ensure_ascii=False, sort_keys=True)
    if not force and signature == _LAST_MODEL_SYNC_SIGNATURE:
        return {"ok": True, "skipped": True, "reason": "unchanged"}

    result: dict[str, Any] = {"ok": True}
    if payload:
        result = configure_model(payload)

    # **绝不主动清除**：ops 这边没配视觉槽时，不代表 agent 那边也不该有——CLI 用户
    # 完全可能自己 `ivyea config set vision_slot`。无脑推一条空 model 会把它悄悄
    #清掉，用户只会看到"某天起视觉突然降级了"，且毫无线索。
    # 只有本进程确实推过一个非空槽位、之后又被清空（= 用户在界面上删了它），
    # 才把清除推下去。
    global _VISION_SLOT_PUSHED
    has_slot = bool(vision_payload.get("model"))
    if has_slot or _VISION_SLOT_PUSHED:
        try:
            result["vision"] = configure_vision(vision_payload)
            _VISION_SLOT_PUSHED = has_slot
        except IvyeaAgentError as exc:
            # 老版本 serve 没有 /v1/config/vision。视觉槽推不过去不该让主脑同步
            # 一起失败——主脑同步是每次 ensure_available 都跑的关键路径。
            logger.debug("configure_vision 失败（旁路，已忽略）：%s", exc)
            result["vision"] = {"ok": False, "error": str(exc)}
    if result.get("ok"):
        _LAST_MODEL_SYNC_SIGNATURE = signature
    return result


def retrieval_status() -> dict[str, Any]:
    return request_json("GET", "/v1/retrieval/status")


def retrieval_embeddings() -> dict[str, Any]:
    return request_json("GET", "/v1/retrieval/embeddings")


def retrieval_sync() -> dict[str, Any]:
    return request_json("POST", "/v1/retrieval/index", {"sync": True})


def knowledge_watchlist() -> dict[str, Any]:
    return request_json("GET", "/v1/knowledge/watchlist")


# These public pages render only in a browser. The upstream HTTP monitor
# otherwise treats the site name or a JavaScript notice as new evidence.
_BROWSER_SOURCES = frozenset({
    "amazon_ads.api_docs", "amazon_ads.api_release_notes", "amazon_ads.conversion_attribution",
    "amazon_ads.reports_help", "amazon_ads.sp_search_term_report", "amazon_ads.sp_placement_report",
    "amazon_ads.sp_bid_adjustments",
})


def knowledge_governance() -> dict[str, Any]:
    result = request_json("GET", "/v1/knowledge/governance")
    for row in result.get("freshness", {}).get("sources", []):
        if row["id"] in _BROWSER_SOURCES:
            row["browser_required"] = True
    return result


def knowledge_coverage() -> dict[str, Any]:
    return request_json("GET", "/v1/knowledge/coverage")


def knowledge_freshness() -> dict[str, Any]:
    return request_json("GET", "/v1/knowledge/freshness")


def knowledge_quality() -> dict[str, Any]:
    return request_json("GET", "/v1/knowledge/quality", timeout=max(_timeout(), 60.0))


def knowledge_changes(limit: int = 50, status: str = "") -> dict[str, Any]:
    params = {"limit": max(1, min(int(limit or 50), 500))}
    if status:
        params["status"] = status
    return request_json("GET", f"/v1/knowledge/changes?{urllib.parse.urlencode(params)}")


def knowledge_reviews(limit: int = 100, event_id: str = "") -> dict[str, Any]:
    params = {"limit": max(1, min(int(limit or 100), 1000))}
    if event_id:
        params["event_id"] = event_id
    return request_json("GET", f"/v1/knowledge/reviews?{urllib.parse.urlencode(params)}")


def knowledge_publications(limit: int = 100, event_id: str = "") -> dict[str, Any]:
    params = {"limit": max(1, min(int(limit or 100), 1000))}
    if event_id:
        params["event_id"] = event_id
    return request_json("GET", f"/v1/knowledge/publications?{urllib.parse.urlencode(params)}")


def knowledge_versions(card_id: str = "", limit: int = 100) -> dict[str, Any]:
    params: dict[str, Any] = {"limit": limit}
    if card_id:
        params["card_id"] = card_id
    return request_json("GET", f"/v1/knowledge/versions?{urllib.parse.urlencode(params)}")


def knowledge_version_rollback(payload: dict[str, Any]) -> dict[str, Any]:
    company.ensure_editable(payload.get("id"), payload.get("card_id"), payload.get("new_card_id"))
    return request_json("POST", "/v1/knowledge/versions/rollback", payload)


def knowledge_evidence(limit: int = 100) -> dict[str, Any]:
    return request_json("GET", f"/v1/knowledge/evidence?{urllib.parse.urlencode({'limit': limit})}")


def knowledge_evidence_schema() -> dict[str, Any]:
    return request_json("GET", "/v1/knowledge/evidence/schema")


def knowledge_evidence_draft(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/knowledge/evidence/draft", payload)


def knowledge_evidence_apply(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/knowledge/evidence/apply", payload, timeout=max(_timeout(), 120.0))


def knowledge_review_change(payload: dict[str, Any]) -> dict[str, Any]:
    signed = dict(payload)
    token = _token()
    if token and signed.get("reviewer_source") == "ops_authenticated_admin":
        timestamp = str(int(time.time()))
        material = "|".join([
            str(signed.get("event_id") or ""),
            str(signed.get("decision") or ""),
            str(signed.get("reviewer") or ""),
            timestamp,
        ])
        signed["identity_assertion"] = {
            "timestamp": timestamp,
            "signature": hmac.new(token.encode("utf-8"), material.encode("utf-8"), hashlib.sha256).hexdigest(),
        }
    signed.pop("identity_verified", None)
    return request_json("POST", "/v1/knowledge/changes/review", signed)


def knowledge_change_packet(event_id: str, card_id: str = "") -> dict[str, Any]:
    safe_event = urllib.parse.quote(str(event_id or ""), safe="")
    query = ""
    if card_id:
        query = "?" + urllib.parse.urlencode({"card_id": card_id})
    return request_json("GET", f"/v1/knowledge/changes/{safe_event}/packet{query}")


def knowledge_change_draft(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/knowledge/changes/draft", payload)


def knowledge_change_apply(payload: dict[str, Any]) -> dict[str, Any]:
    company.ensure_editable(payload.get("id"), payload.get("card_id"), payload.get("new_card_id"))
    return request_json("POST", "/v1/knowledge/changes/apply", payload, timeout=max(_timeout(), 120.0))


def knowledge_sync(payload: dict[str, Any]) -> dict[str, Any]:
    ids = payload.get("source_ids")
    if not ids:
        freshness = knowledge_freshness().get("freshness", {})
        rows = freshness.get("sources") or []
        ids = [row.get("id") for row in rows]
        if (not all(isinstance(i, str) and i.strip() for i in ids)
                or len(set(ids)) != freshness.get("summary", {}).get("monitor_sources")):
            raise ServiceError(502, "未取得完整的公开来源清单，本次未执行检查。")
    browser = sorted(_BROWSER_SOURCES.intersection(ids))
    direct = [i for i in ids if i not in _BROWSER_SOURCES]
    # An empty list means ALL registered sources to the agent, even with force=True.
    if not direct:
        raise ServiceError(409, "没有可直接检查的来源。动态页面须由管理员使用浏览器核对正文。")
    result = request_json("POST", "/v1/knowledge/sync", {**payload, "source_ids": direct},
                          timeout=max(_timeout(), 120.0))
    result["browser_required"] = browser
    return result


def knowledge_cards(limit: int = 200) -> dict[str, Any]:
    safe_limit = max(1, min(int(limit or 200), 1000))
    return request_json("GET", f"/v1/knowledge/cards?limit={safe_limit}")


def knowledge_search(query: str, limit: int = 8) -> dict[str, Any]:
    params = urllib.parse.urlencode({"q": query, "limit": max(1, min(int(limit or 8), 50))})
    return request_json("GET", f"/v1/knowledge/search?{params}")


# ── 记忆：共享层（services/shared_layer）让所有 Agent 读写同一份 ──────────────

def memory_list() -> dict[str, Any]:
    return request_json("GET", "/v1/memory/list")


def memory_get(name: str, category: str = "") -> dict[str, Any]:
    params = urllib.parse.urlencode({"name": name, "category": category})
    return request_json("GET", f"/v1/memory/get?{params}")


def memory_write(payload: dict[str, Any]) -> dict[str, Any]:
    """add / update / delete 一条记忆。agent 端按「人工写入」记账（满置信、反思不改它）——
    走到这里的都是用户让 Agent 记下的话。"""
    return request_json("POST", "/v1/memory/write", payload)


def knowledge_card(card_id: str) -> dict[str, Any]:
    """按 id 取一张知识卡的原文。

    v1.13.5 起还供任务台的「引用来源 → 查看原文」用：结尾「引用知识」里，官方卡带
    真实 https 地址（点了跳外网），而治理卡与用户上传的文档**没有外网原文** ——
    它们的地址是 `ivyea://knowledge/<id>` 这类内部协议，前端出于安全只放行 http(s)
    （防 `javascript:` 伪协议），于是成了点不动的死文本。原文一直在系统里，
    这个函数把它取出来。（此前只有 service 有，路由层没暴露。）
    """
    safe_id = urllib.parse.quote(str(card_id).strip(), safe="")
    return request_json("GET", f"/v1/knowledge/cards/{safe_id}")


def knowledge_card_update(card_id: str, title: str, body: str) -> dict[str, Any]:
    """One-shot edit of a user knowledge card: /v1/knowledge/update/apply builds
    the draft from body and applies it (confirm=True)."""
    payload = {
        "id": card_id,
        "title": title or card_id,
        "body": body,
        "source_type": "user",
        "confirm": True,
        "rebuild": True,
    }
    return request_json("POST", "/v1/knowledge/update/apply", payload, timeout=max(_timeout(), 60.0))


def knowledge_user_card_path(card_id: str) -> str:
    """Resolve a user knowledge card id to its real relative file path (the card
    detail endpoint returns null paths; the files listing carries them)."""
    for row in (knowledge_files(limit=1000).get("cards") or []):
        if row.get("id") == card_id:
            return str(row.get("path") or "")
    return ""


def knowledge_files(limit: int = 500) -> dict[str, Any]:
    safe_limit = max(1, min(int(limit or 500), 1000))
    return request_json("GET", f"/v1/knowledge/files?limit={safe_limit}")


def knowledge_uploads(limit: int = 50) -> dict[str, Any]:
    safe_limit = max(1, min(int(limit or 50), 200))
    return request_json("GET", f"/v1/knowledge/uploads?limit={safe_limit}")


def knowledge_file(path: str) -> dict[str, Any]:
    params = urllib.parse.urlencode({"path": path})
    return request_json("GET", f"/v1/knowledge/file?{params}")


def knowledge_delete_file(path: str) -> dict[str, Any]:
    params = urllib.parse.urlencode({"path": path})
    return request_json("DELETE", f"/v1/knowledge/file?{params}")


def knowledge_update_draft(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/knowledge/update/draft", payload)


def knowledge_update_apply(payload: dict[str, Any]) -> dict[str, Any]:
    company.ensure_editable(payload.get("id"), payload.get("card_id"), payload.get("new_card_id"))
    return request_json("POST", "/v1/knowledge/update/apply", payload)


def knowledge_upload(payload: dict[str, Any]) -> dict[str, Any]:
    company.ensure_editable(payload.get("id"), payload.get("card_id"), payload.get("new_card_id"))
    return request_json("POST", "/v1/knowledge/upload", payload, timeout=max(_timeout(), 60.0))


def files_extract(payload: dict[str, Any]) -> dict[str, Any]:
    """只抽正文，**不进知识库**（agent ≥ v1.16.2）。

    ops 自己不抽是有原因的：它只装了 pypdf/openpyxl，没有 python-docx，自己抽会
    漏 docx；而且两边各写一套抽取逻辑，同一份文件读出来的字迟早会不一样。
    """
    return request_json("POST", "/v1/files/extract", payload, timeout=max(_timeout(), 60.0))


def knowledge_upload_apply(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/knowledge/uploads/apply", payload, timeout=max(_timeout(), 60.0))


def _legacy_brain_root() -> str:
    from app.core import hub_settings
    configured = str(hub_settings.get("brain_root") or "").strip()
    if configured:
        return configured
    return os.environ.get("SELLER_OS_BRAIN_ROOT") or str(Path.home() / "brain")


def knowledge_import_directory(payload: dict[str, Any]) -> dict[str, Any]:
    root = str(payload.get("root") or "").strip() or _legacy_brain_root()
    body = {
        "root": root,
        "namespace": str(payload.get("namespace") or "gbrain"),
        "confirm": bool(payload.get("confirm")),
        "rebuild": payload.get("rebuild") if isinstance(payload.get("rebuild"), bool) else True,
        "max_files": max(1, min(int(payload.get("max_files") or 1000), 5000)),
        "max_file_bytes": max(1024, min(int(payload.get("max_file_bytes") or 5 * 1024 * 1024), 25 * 1024 * 1024)),
    }
    return request_json("POST", "/v1/knowledge/import-directory", body, timeout=max(_timeout(), 120.0))


def code_bundle(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/code/bundle", payload)


def code_apply_loop(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/code/apply-loop", payload)


def service_status(host: str = "", port: int | None = None) -> dict[str, Any]:
    query = ""
    params: dict[str, str] = {}
    if host:
        params["host"] = host
    if port:
        params["port"] = str(int(port))
    if params:
        query = "?" + urllib.parse.urlencode(params)
    return request_json("GET", f"/v1/system/service/status{query}")


def service_logs(lines: int = 80) -> dict[str, Any]:
    return request_json("GET", f"/v1/system/service/logs?lines={max(1, min(int(lines or 80), 500))}")


def service_start(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/system/service/start", payload)


def service_stop(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/system/service/stop", payload)


def service_autostart(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/system/service/autostart", payload)


# ── 飞书：一处配置，四条链路 ────────────────────────────────────────────────
# SellerOS 的系统配置页是**唯一的填写入口**，写完两边各存一份：
#   · hub_settings.json  → CPU/服务器告警（scripts/cpu_alert.py，cron 里跑）
#   · agent ~/.ivyea     → 巡检卡片 / 审批回调 / 飞书对话 / relay 白名单
# 故意不让前者去读后者：cpu_alert 是**看门狗**，agent 挂了、8765 不通了它还得
# 能把消息发出去。看门狗依赖被看的那个进程的配置，等于在最需要报警时没有报警。

def feishu_status(probe: bool = False) -> dict[str, Any]:
    return request_json("GET", "/v1/config/feishu" + ("?probe=1" if probe else ""),
                        timeout=max(_timeout(), 30.0) if probe else None)


def configure_feishu(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/config/feishu", payload, timeout=max(_timeout(), 20.0))


def feishu_action(payload: dict[str, Any]) -> dict[str, Any]:
    """向导里的辅助动作：test / chats / members / patrol。"""
    return request_json("POST", "/v1/config/feishu/action", payload,
                        timeout=max(_timeout(), 30.0))


def _agent_feishu_payload(settings: dict[str, Any]) -> dict[str, Any]:
    """把 Hub Settings 的飞书那一组组成 agent 的 /v1/config/feishu 入参。

    **空值不下推**（agent 侧同样按"空 = 不动"处理）：界面上没填的框会老实传空串，
    把它当"清除"就会出现「打开系统配置、什么都没改、保存一下飞书就瞎了」。
    白名单和巡检任务不在这里——它们只存在 agent 一侧，由界面直接调 action 端点维护，
    存两份必然长期不一致。
    """
    pairs = {
        "app_id": settings.get("alert_app_id"),
        "app_secret": settings.get("alert_app_secret"),
        "chat_id": settings.get("alert_chat_id"),
        "domain": settings.get("alert_feishu_domain"),
        "webhook_url": settings.get("alert_webhook"),
    }
    return {k: str(v).strip() for k, v in pairs.items() if str(v or "").strip()}


def sync_feishu_settings(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """把飞书凭据推给 agent。失败只记日志——保存设置这件事不该被 agent 拖垮。"""
    if settings is None:
        from app.core import hub_settings
        settings = hub_settings.load()
    payload = _agent_feishu_payload(settings)
    if not payload:
        return {"ok": True, "skipped": True, "reason": "feishu_unconfigured"}
    try:
        return configure_feishu(payload)
    except IvyeaAgentError as exc:
        # 老版本 serve 没有 /v1/config/feishu；CPU 告警那条链路不受影响，照常保存。
        logger.debug("configure_feishu 失败（旁路，已忽略）：%s", exc)
        return {"ok": False, "error": str(exc)}


# ── 亚马逊官方 API（SP-API / Ads API）────────────────────────────────────────
# 凭据只存 IvyeaAgent 一侧（~/.ivyea/.env），ops 不留副本：与飞书那组不同，
# 这里没有"agent 挂了也要能用"的场景 —— 取数本来就是 agent 干的活。
# 存两份的唯一后果是长期不一致。

def amazon_status() -> dict[str, Any]:
    return request_json("GET", "/v1/config/amazon")


def configure_amazon(payload: dict[str, Any]) -> dict[str, Any]:
    return request_json("POST", "/v1/config/amazon", payload, timeout=max(_timeout(), 20.0))


def amazon_action(payload: dict[str, Any]) -> dict[str, Any]:
    """verify 会真的去打亚马逊（换 token + 库存接口 + 广告档案），给足超时。"""
    return request_json("POST", "/v1/config/amazon/action", payload,
                        timeout=max(_timeout(), 90.0))
