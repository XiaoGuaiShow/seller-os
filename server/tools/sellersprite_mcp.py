"""旧部署的 stdio 入口。新配置直接使用卖家精灵 MCP V2 HTTP。

用 SellerOS 的 Python 环境启动，保留两种旧客户端消息分帧。目录和参数以 V2 为准。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import custom_source_mcp as mcp, sellersprite_service as sprite  # noqa: E402


_ndjson_mode = False


def _read_msg() -> dict | None:
    """Read one JSON-RPC message from stdin, auto-detecting the framing."""
    global _ndjson_mode
    headers: dict[str, str] = {}
    while True:
        raw = sys.stdin.buffer.readline()
        if not raw:
            return None
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            if headers:
                break        # 空行 = Content-Length 头部结束
            continue         # NDJSON 流里的空行，跳过
        if line.startswith("{"):
            # NDJSON：整行就是一条消息。
            _ndjson_mode = True
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue     # 半截/脏行不至于打死整个 server
        if ":" in line:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
    length = int(headers.get("content-length", 0))
    if not length:
        return None
    _ndjson_mode = False
    return json.loads(sys.stdin.buffer.read(length))


def _write_msg(msg: dict) -> None:
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    if _ndjson_mode:
        sys.stdout.buffer.write(body + b"\n")
    else:
        sys.stdout.buffer.write(
            f"Content-Length: {len(body)}\r\n\r\n".encode() + body
        )
    sys.stdout.buffer.flush()


def _respond(msg_id: Any, result: Any) -> None:
    _write_msg({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _error(msg_id: Any, code: int, message: str) -> None:
    _write_msg({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


# ── Main loop ─────────────────────────────────────────────────────────────────

async def serve() -> None:
    async with mcp.session(sprite.config(os.environ.get("SELLERSPRITE_KEY", "").strip())) as state:
        while (msg := _read_msg()) is not None:
            method, mid = msg.get("method"), msg.get("id")
            if mid is None:
                continue
            params = msg.get("params") or {}
            modern = method == "server/discover" or (params.get("_meta") or {}).get(mcp.VERSION_KEY) == mcp.MODERN_VERSION
            if method == "initialize":
                version = params.get("protocolVersion")
                result = {"protocolVersion": version if version in mcp.LEGACY_VERSIONS else mcp.LEGACY_VERSIONS[0],
                          "capabilities": {"tools": {}}, "serverInfo": {"name": "sellersprite", "version": "2"}}
            elif method == "server/discover":
                result = {"supportedVersions": [mcp.MODERN_VERSION, *mcp.LEGACY_VERSIONS],
                          "capabilities": {"tools": {}}}
            elif method == "ping":
                result = {}
            elif method in ("tools/list", "tools/call"):
                try:
                    # 转发一页目录或一次业务请求。上游连接独立协商协议。
                    args = {k: v for k, v in params.items() if k != "_meta"}
                    if method == "tools/call" and not args.get("name"):
                        _error(mid, -32602, "缺少工具名")
                        continue
                    if method == "tools/call" and isinstance(args.get("arguments"), dict):
                        fields = args["arguments"]
                        if isinstance(fields.get("marketplace"), str):
                            fields["marketplace"] = sprite.site(fields["marketplace"])
                    result = await mcp._rpc(state, method, args)
                except mcp.CustomSourceError:
                    _error(mid, -32603, "卖家精灵 V2 调用失败，请核对连接、工具名和参数")
                    continue
            else:
                _error(mid, -32601, "Method not found")
                continue
            if modern:
                result["resultType"] = "complete"
            else:
                result.pop("resultType", None)
            _respond(mid, result)


if __name__ == "__main__":
    asyncio.run(serve())
