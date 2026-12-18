"""Single-order read from Suite. This credential is never a shared data source."""

from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core import secret_env
from app.services import custom_source_mcp as mcp
from app.services import inventory_supply, lingxing_data, store_accounts

_TOOL = "procurement_shipping_query"
_ENDPOINT = re.compile(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/api/enterprise-assistant/mcp")


class TraceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sid: int = Field(gt=0, lt=store_accounts.SID_SPAN, description="领星主连接的店铺 SID")
    procurement_order_no: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{1,99}$", description="完整采购单号")


class _Section(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    title: str = Field(min_length=1, max_length=400)
    lines: list[str] = Field(min_length=1, max_length=16)


class _Reply(BaseModel):
    status: Literal["succeeded", "review_required"]
    source: Literal["persisted_system_data"]
    request_id: UUID
    queried_at: datetime
    summary: str = Field(min_length=1, max_length=500)
    facts: list[dict[str, str]] = Field(min_length=4, max_length=4)
    sections: list[_Section] = Field(max_length=30)
    warnings: list[str] = Field(max_length=10)


class StoreChanged(Exception):
    pass


class TraceUnavailable(Exception):
    pass


async def _identity(body: TraceRequest) -> tuple[str, dict]:
    # Use only a fresh local directory. Re-check the connection on delivery.
    connection = inventory_supply._connection()
    snapshot = await lingxing_data.fetch_dataset(
        "sellers", {}, caller="procurement_trace", cache_only=True, ttl=300,
    )
    rows = snapshot["rows"]
    catalog = {}
    selected = None
    for row in rows:
        sid = str(row["sid"])
        if not sid.isdecimal() or str(int(sid)) != sid or int(sid) <= 0 or sid in catalog:
            raise StoreChanged
        catalog[sid] = f"{row.get('name') or '店铺'} #{sid}"
        if int(sid) == body.sid:
            selected = row
    # The single-connection seller list can omit erp_account. _connection()
    # already rejects multiple accounts and disabled or incomplete primaries.
    if not selected or ("erp_account" in selected and selected["erp_account"] != store_accounts.PRIMARY_ID):
        raise StoreChanged
    scope = inventory_supply.scope_key(connection, catalog)
    args = {"sid": body.sid, "procurement_order_no": body.procurement_order_no}
    for key, limit in (("seller_id", 100), ("marketplace_id", 50)):
        value = selected.get(key)
        if not isinstance(value, str) or len(value) > limit or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise StoreChanged
        args[key] = value
    if inventory_supply._connection() != connection:
        raise StoreChanged
    return scope, args


async def _current_store(body: TraceRequest) -> tuple[str, dict]:
    from app.services.auto_reports import EngineError
    from app.services.lingxing_service import LingXingError

    try:
        return await _identity(body)
    except (ValueError, KeyError, TypeError, AttributeError, EngineError, LingXingError, lingxing_data.CacheMiss):
        raise StoreChanged from None


def has_settings() -> bool:
    """Show partial configuration to admins so it can be diagnosed."""
    return bool(os.getenv("SELLER_OS_SUITE_MCP_URL") or secret_env.get("SELLER_OS_SUITE_MCP_TOKEN"))


def _config() -> dict:
    url = os.getenv("SELLER_OS_SUITE_MCP_URL", "")
    token = secret_env.get("SELLER_OS_SUITE_MCP_TOKEN")
    if not _ENDPOINT.fullmatch(url) or not re.fullmatch(r"ats_mcp_[a-f0-9]{32}\.[A-Za-z0-9_-]{43}", token):
        raise TraceUnavailable("请管理员检查 Suite 专用 MCP 地址与凭据")
    return {
        "url": url, "auth": {"mode": "bearer", "value": token},
        "strict_handshake": True, "timeout": 15,
    }


async def _verify_tools(state: dict) -> None:
    tools = await mcp.list_tools(state)
    if len(tools) != 1 or tools[0].get("name") != _TOOL or (
        tools[0].get("annotations", {}).get("readOnlyHint") is not True
    ):
        raise TraceUnavailable("请核对 Suite 专用凭据、工具范围及店铺授权")


async def connection_status() -> Literal["connected", "invalid", "unavailable"]:
    """Check only the authenticated tool list. Never fetch orders or expose upstream errors."""
    try:
        async with asyncio.timeout(10):
            async with mcp.session(_config()) as state:
                await _verify_tools(state)
        return "connected"
    except TraceUnavailable:
        return "invalid"
    except Exception:
        return "unavailable"


async def lookup(body: TraceRequest) -> dict:
    config = _config()
    scope, args = await _current_store(body)

    async def read():
        async with mcp.session(config) as state:
            await _verify_tools(state)
            return await mcp.call_tool(state, _TOOL, args)

    try:
        result = _Reply.model_validate(await asyncio.wait_for(read(), timeout=35))
        if (
            {item["label"]: item["value"] for item in result.facts} != {k: str(v) for k, v in args.items()}
            or result.queried_at.tzinfo is None
            or (not result.sections and result.status == "succeeded")
            or any(len(text) > 2000 for text in result.warnings + [x for s in result.sections for x in s.lines])
        ):
            raise ValueError
    except TraceUnavailable:
        raise
    except Exception:
        # MCP exceptions may carry raw provider response fragments.
        raise TraceUnavailable("Suite 查询失败或回执不匹配，请核对连接、凭据与店铺授权") from None
    if (scope, args) != await _current_store(body):
        raise StoreChanged
    return {
        **result.model_dump(mode="json", exclude={"facts"}),
        "sid": body.sid, "procurement_order_no": body.procurement_order_no,
    }
