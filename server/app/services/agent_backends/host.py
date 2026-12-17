"""本机文本适配器。与服务端命令行身份分开，不继承文件、工具、权限或 MCP。"""
from __future__ import annotations

import asyncio
from typing import AsyncIterator

from app.core import audit, hub_settings, security
from . import model_access
from . import host_link
from .protocol import AgentError, Capabilities, Detection, TaskResult, TaskRequest, TextRequest, VisionRequest
from .settings import agent_model

_ERRORS = {"busy": "本机正在处理其他请求，请稍后再试", "changed": "账号或模型已变化，请重新探测",
           "timeout": "本机响应超时，未重试", "failed": "本机调用失败，请核对登录、模型和可用额度",
           "offline": "本机执行服务未连接", "large": "内容过长，请缩短后再试"}


def allowed() -> bool:
    return (security.current_user.get() or {}).get("role") == "admin"


class HostBackend:
    def __init__(self, name: str, label: str):
        self.id = "local-" + name
        self.label = label + " · 本机"

    def capabilities(self) -> Capabilities:
        return Capabilities(local_text=True)

    def enabled_by_default(self, cfg: dict) -> bool:
        return self.id in ("local-codex", cfg.get("global_agent"))

    def detect(self) -> Detection:
        row = host_link.read().get(self.id) or {}
        cfg = hub_settings.load()
        enabled, hidden = model_access.rule(cfg, self.id, default=self.enabled_by_default(cfg))
        models = [m for m in row.get("models", []) if m not in hidden] if enabled else []
        override = agent_model(self.id)
        message = row.get("problem", "") if row else _ERRORS["offline"]
        if not enabled:
            message = "已关闭，请在系统配置的 AI 模型中启用"
        elif hidden and not override:
            message = "已限制部分型号，请先指定一个已启用的本机模型"
        if not message and not models:
            message = "暂无可用模型目录"
        if not message and override and override not in models:
            message = "指定模型已不在本机目录，请重新选择"
        return Detection(self.id, self.label, installed=bool(row.get("installed")), logged_in=row.get("login"),
                         model=override or "", account=row.get("account", ""), models=models,
                         capabilities=self.capabilities(), ready=not message and bool(row.get("login")),
                         problem=message, notice="仅文本 · 使用本机当前账号 · 不执行文件操作")

    async def complete(self, prompt: str, system: str, timeout: float, model: str = "") -> str:
        if not allowed():
            raise AgentError(self.id, "本机调用仅对管理员开放", kind="unavailable")
        item = host_link.read().get(self.id) or {}
        det = self.detect()
        chosen = model or det.model
        if not det.ready or (chosen and chosen not in det.models):
            raise AgentError(self.id, det.problem or _ERRORS["changed"], kind="unavailable")
        body = {"action": "text", "agent": self.id, "key": item.get("key"), "model": chosen,
                "prompt": prompt, "system": system, "timeout": min(300, max(1, int(timeout)))}
        try:
            reply = await asyncio.wait_for(host_link.request(body), body["timeout"] + 12)
        except asyncio.TimeoutError:
            reply = {"error": "timeout"}
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            reply = {"error": "offline"}
        except ValueError:
            reply = {"error": "large"}
        text = reply.get("text", "").strip()
        audit.record("agents", "local.text", target=self.id + "/" + (chosen or "default"),
                     outcome="ok" if text else "failed")
        if not text:
            raise AgentError(self.id, _ERRORS.get(reply.get("error"), _ERRORS["failed"]), kind="unavailable")
        return text

    async def generate(self, req: TextRequest) -> AsyncIterator[str]:
        yield await self.complete(req.prompt, req.system, req.timeout)

    async def see(self, req: VisionRequest, observed=None) -> AsyncIterator[str]:
        raise AgentError(self.id, "本机文本模式不支持图片", kind="unavailable")
        yield ""  # pragma: no cover

    async def run_task(self, req: TaskRequest) -> TaskResult:
        if req.write or req.skill or req.builtin_skill:
            raise AgentError(self.id, "本机仅处理文本，请换用支持工具的智能体", kind="unavailable")
        return TaskResult(text=await self.complete(req.prompt, req.system, req.timeout))


BACKENDS = {a.id: a for a in (HostBackend("codex", "Codex"), HostBackend("claude", "Claude Code"),
                               HostBackend("antigravity", "Antigravity"))}
