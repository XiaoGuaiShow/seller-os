"""系统配置 → 智能体（管理员）。业务都在 services/global_agent。

GET  /api/global-agent                    本机有哪些智能体、谁是全局、看图走哪
POST /api/global-agent/select             {agent} 换全局智能体
GET  /api/global-agent/{id}/shared        这家接没接共享层（要跑它的命令行，单独查）
POST /api/global-agent/{id}/connect       把 ops 共享层写进它的配置
POST /api/global-agent/{id}/disconnect
POST /api/global-agent/{id}/model         {model} 这家用哪个模型（空 = 它自己的默认）
POST /api/global-agent/{id}/probe         {vision} 真让它答一句 / 看一张图
"""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Dict

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.core.errors import ServiceError
from app.services import global_agent as svc
from ._sse import SSE_HEARTBEAT, sse, streaming_response

router = APIRouter()


_HEARTBEAT_SECONDS = 15


def _waiting(call: Callable[[], Awaitable[dict]]):
    """同一个 POST 持续发送心跳。只启动一次，断开时取消，不保存正文。"""
    async def events():
        yield SSE_HEARTBEAT
        task = asyncio.create_task(call())
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=_HEARTBEAT_SECONDS)
                if not done:
                    yield SSE_HEARTBEAT
            yield sse({"result": task.result()})
        except ServiceError as exc:
            yield sse({"detail": exc.detail})
        except Exception:
            yield sse({"detail": "未能获取回答，结果未确认，未自动重发。"})
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    return streaming_response(events())


class SelectBody(BaseModel):
    agent: str


class ModelBody(BaseModel):
    model: str = ""


class LocalTextBody(BaseModel):
    prompt: str = Field(min_length=1, max_length=50000)
    model: str = Field(default="", max_length=120)


@router.post("/global-agent/{agent_id}/text")
async def text(agent_id: str, body: LocalTextBody, stream: bool = False):
    if stream:
        return _waiting(lambda: svc.local_text(agent_id, body.prompt, body.model))
    return await svc.local_text(agent_id, body.prompt, body.model)


class ProbeBody(BaseModel):
    vision: bool = False


@router.get("/global-agent")
async def overview(fresh: bool = False) -> Dict[str, Any]:
    return await svc.overview_async(fresh=fresh)


@router.post("/global-agent/select")
async def select(body: SelectBody) -> Dict[str, Any]:
    return await asyncio.to_thread(svc.select, body.agent)


@router.get("/global-agent/{agent_id}/shared")
async def shared(agent_id: str) -> Dict[str, Any]:
    return await asyncio.to_thread(svc.shared_status, agent_id)


@router.post("/global-agent/{agent_id}/connect")
async def connect(agent_id: str) -> Dict[str, Any]:
    return await asyncio.to_thread(svc.connect_shared, agent_id)


@router.post("/global-agent/{agent_id}/disconnect")
async def disconnect(agent_id: str) -> Dict[str, Any]:
    return await asyncio.to_thread(svc.disconnect_shared, agent_id)


@router.post("/global-agent/{agent_id}/model")
async def set_model(agent_id: str, body: ModelBody) -> Dict[str, Any]:
    return await asyncio.to_thread(svc.set_model, agent_id, body.model)


@router.post("/global-agent/{agent_id}/probe")
async def probe(agent_id: str, body: ProbeBody, stream: bool = False):
    if stream:
        return _waiting(lambda: svc.probe(agent_id, vision=body.vision))
    return await svc.probe(agent_id, vision=body.vision)
