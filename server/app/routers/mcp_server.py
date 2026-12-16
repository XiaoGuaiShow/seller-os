"""对外 MCP 服务：把 SellerOS 的亚马逊能力开放给别的 Agent。

对标贝狸的 Amazon Seller MCP，**但方向是反的**：贝狸发的令牌指向贝狸的云，用户
要用就得把店铺授权交出去；我们发的令牌指向**用户自己的机器** —— Claude Desktop、
Cursor 或任何别的 Agent 连过来，数据从头到尾没离开过他那台服务器。

这也是这个产品无法被 SaaS 复制的位置：同样是"一手数据 + AI 分析"，
信任成本完全不同。

协议
----
走 JSON-RPC over HTTP（MCP 的 Streamable HTTP 形态）。**只读工具**开放，写操作
（改真实广告活动）需要 write scope，而 write 令牌默认不发 ——
一个用来做分析的令牌，不该顺带具备改人家投放的能力。
"""
from __future__ import annotations

import logging
import time
from collections import deque
from threading import Lock
from typing import Any, Deque, Dict, Optional

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

from fastapi.responses import JSONResponse, Response

from app.services import custom_source_mcp as protocol, mcp_tokens
from app.services.shared_layer import tools as shared_tools

logger = logging.getLogger("seller_os.routers.mcp_server")
router = APIRouter()

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "seller-os", "version": "1"}

# 每令牌每分钟的调用上限。挡的不是攻击（令牌泄漏了限速也救不了），是**失控的
# Agent 循环** —— 对面一个写坏的 while 循环能把这台自托管机器的 CPU 和上游
# API 配额一起烧光，而用户往往到收到账单才发现。
_RATE_PER_MIN = 60
_hits: Dict[str, Deque[float]] = {}
_hits_lock = Lock()


# 工具清单与实现在 services/shared_layer/tools.py（2026-12-09 从这里搬走：路由只收参、
# 鉴权、调服务）。所有本机 Agent 共用的知识库 / 记忆 / 技能 / 数据源都从那里来。


def _rate_ok(token_id: str) -> bool:
    now = time.time()
    with _hits_lock:
        q = _hits.setdefault(token_id, deque())
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= _RATE_PER_MIN:
            return False
        q.append(now)
        return True


def _auth(request: Request, authorization: Optional[str], need: str = "read") -> dict:
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    ip = request.client.host if request.client else ""
    row = mcp_tokens.verify(token, need=need, ip=ip)
    if not row:
        # 不区分"过期""不存在""scope 不够" —— 那个区别对攻击者有用，对正常用户没用。
        raise HTTPException(401, "无效的 MCP 令牌")
    if not _rate_ok(str(row["id"])):
        raise HTTPException(429, f"超过每分钟 {_RATE_PER_MIN} 次调用上限")
    return row


class RpcBody(BaseModel):
    jsonrpc: str = "2.0"
    id: Any = None
    method: str
    params: Optional[dict] = None


@router.post("")
@router.post("/")
async def rpc(body: RpcBody, request: Request,
              authorization: Optional[str] = Header(None)) -> dict:
    """MCP JSON-RPC 入口。"""
    method = body.method
    params = body.params or {}

    meta = params.get("_meta") or {}
    requested = meta.get(protocol.VERSION_KEY) if isinstance(meta, dict) else None
    header = request.headers.get("MCP-Protocol-Version")
    modern = method == "server/discover" or requested is not None or header == protocol.MODERN_VERSION
    versions = [protocol.MODERN_VERSION, *protocol.LEGACY_VERSIONS]

    def reply(result):
        if modern:
            result = {**result, "resultType": "complete"}
        return {"jsonrpc": "2.0", "id": body.id, "result": result}

    def invalid(code, message):
        _auth(request, authorization)
        err = {"code": code, "message": message}
        if code == -32022:
            err["data"] = {"supported": versions, "requested": requested or header}
        return JSONResponse({"jsonrpc": "2.0", "id": body.id, "error": err}, status_code=400)

    if (header and header not in versions) or (requested and requested not in versions):
        return invalid(-32022, "Unsupported protocol version")
    if modern:
        if (header != protocol.MODERN_VERSION or header != requested
                or request.headers.get("Mcp-Method") != method
                or (method == "tools/call" and request.headers.get("Mcp-Name") != params.get("name"))):
            return invalid(-32020, "Missing or inconsistent MCP headers")
        if not isinstance(meta.get(protocol.CAPS_KEY), dict):
            return invalid(-32602, "Missing client capabilities")
    if method == "server/discover":
        _auth(request, authorization)
        return reply({"supportedVersions": versions, "capabilities": {"tools": {}},
                      "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO}})
    if method in ("initialize", "ping"):
        _auth(request, authorization)
        if method == "ping":
            return reply({})
        version = params.get("protocolVersion")
        return reply({"protocolVersion": version if version in protocol.LEGACY_VERSIONS else PROTOCOL_VERSION,
                      "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO})
    if method.startswith("notifications/"):
        _auth(request, authorization)
        return Response(status_code=202)

    if method == "tools/list":
        row = _auth(request, authorization)
        scopes = set((row.get("scopes") or "").split(","))
        # **只列这个令牌调得动的工具**。列出一个调用必然 401 的工具，
        # 对面的 Agent 只会反复重试然后给用户一个说不清的失败。
        return reply({"tools": shared_tools.listed(scopes)})

    if method == "tools/call":
        name = str(params.get("name") or "")
        spec = shared_tools.TOOLS.get(name)
        if not spec:
            raise HTTPException(404, f"未知工具：{name}")
        # 按工具**各自声明的 scope** 校验，而不是入口处一刀切。
        row = _auth(request, authorization, need=spec.scope)
        from app.core import audit
        audit.record("mcp", "tools/call", target=name, actor_name=str(row.get("name") or ""))
        return reply(await shared_tools.call(name, params.get("arguments") or {}))

    raise HTTPException(400, f"不支持的方法：{method}")
