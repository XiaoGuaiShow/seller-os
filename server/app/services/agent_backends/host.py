"""本机文本适配器与独立生图入口。与服务端命令行身份分开。"""
from __future__ import annotations

import asyncio
import base64
from copy import copy
from io import BytesIO
from typing import AsyncIterator

from PIL import Image

from app.core import audit, hub_settings, security
from app.core.errors import ServiceError
from . import model_access
from . import host_link
from .protocol import AgentError, Capabilities, Detection, TaskResult, TaskRequest, TextRequest, VisionRequest
from .settings import agent_model

_ERRORS = {"busy": "智能体正在处理其他请求，请稍后再试", "changed": "账号或模型已变化，请重新探测",
           "timeout": "智能体响应超时，未重试", "failed": "调用失败，请核对登录、模型和可用额度",
           "account_check": "发送前无法确认账号，尚未提交请求。请检查桌面端连接",
           "catalog_check": "发送前读取模型目录失败，尚未提交请求。请刷新模型列表",
           "catalog_timeout": "发送前读取模型目录超时，尚未提交请求。请稍后刷新模型列表",
           "generation": "生图工具没有返回成功结果，请先检查该来源的生成记录",
           "unsupported": "当前来源没有可用的生图工具，请重新检查该来源",
           "chat": "未能确认独立会话的回复，请检查桌面端会话和授权。未自动重发",
           "chat_timeout": "等待超时，桌面端会话可能仍在运行，请先核对再决定是否重发",
           "offline": "文本服务未连接", "large": "内容过长，请缩短后再试"}


# 仅展示和记录固定分类，不能把 CLI 错误原文、图片或账号信息传给网页及审计。
_IMAGE_ERRORS = {
    **{key: _ERRORS[key] for key in ("busy", "changed", "timeout", "account_check",
                                    "catalog_check", "catalog_timeout", "generation", "unsupported")},
    "offline": "本机生图连接中断，请核对结果，未自动重试",
    "network": "Codex 与服务端的连接中断，未自动重试",
    "login": "Codex 登录校验失败，请检查 Mac 上当前账号的登录状态",
    "model": "当前账号无法使用所选型号，请检查已启用的型号",
    "limit": "Codex 返回用量或频率限制，请查看当前账号的额度提示",
    "tool": "本机 Codex 不支持所需的命令或生图工具，请检查 CLI 版本",
    "rejected": "Codex 拒绝了本次请求，请检查图片和提示词",
    "large": "图片或请求过大，请压缩后再提交",
    "missing": "会话已结束，但未找到本次唯一的新图片，请核对本机生成结果",
    "invalid": "返回的图片未通过 PNG 校验，未保存",
    "cli": "Codex 命令未正常完成，未自动重试",
    "failed": "执行器未返回具体原因，未自动重试",
}


def allowed() -> bool:
    return (security.current_user.get() or {}).get("role") == "admin"


class HostBackend:
    def __init__(self, name: str, label: str):
        self.id = "local-" + name
        self.label = label
        self.requested = ""

    def for_model(self, model: str) -> "HostBackend":
        """选择只跟着本次调用走，不修改注册表单例或全局设置。"""
        bound = copy(self)
        bound.requested = model
        return bound

    def capabilities(self) -> Capabilities:
        return Capabilities(local_text=True)

    def enabled_by_default(self, cfg: dict) -> bool:
        return self.id in ("local-codex", cfg.get("global_agent"))

    def detect(self) -> Detection:
        row = host_link.read().get(self.id) or {}
        cfg = hub_settings.load()
        enabled, hidden = model_access.rule(cfg, self.id, default=self.enabled_by_default(cfg))
        models = [m for m in row.get("models", []) if m not in hidden] if enabled else []
        override = self.requested or agent_model(self.id)
        message = row.get("problem", "") if row else _ERRORS["offline"]
        if not enabled:
            message = "已关闭，请在系统配置的 AI 模型中启用"
        elif hidden and not override:
            message = "已限制部分型号，请先指定一个已启用的模型"
        if not message and not models:
            message = "暂无可用模型目录"
        if not message and override and override not in models:
            message = "指定模型已不在当前目录，请重新选择"
        return Detection(self.id, self.label, installed=bool(row.get("installed")), logged_in=row.get("login"),
                         model=override or "", account=row.get("account", ""), models=models,
                         capabilities=self.capabilities(), ready=not message and bool(row.get("login")),
                         problem=message, notice=row.get("notice") or "使用当前账号，普通对话不执行文件操作。")

    async def complete(self, prompt: str, system: str, timeout: float, model: str = "") -> str:
        if not allowed():
            raise AgentError(self.id, "文本调用仅对管理员开放", kind="unavailable")
        item = host_link.read().get(self.id) or {}
        det = self.for_model(model).detect() if model else self.detect()
        chosen = model or det.model
        if not det.ready or (chosen and chosen not in det.models):
            raise AgentError(self.id, det.problem or _ERRORS["changed"], kind="unavailable")
        body = {"action": "text", "agent": self.id, "key": item.get("key"), "model": chosen,
                "prompt": prompt, "system": system, "timeout": min(300, max(1, int(timeout)))}
        try:
            reply = await asyncio.wait_for(host_link.request(body), body["timeout"] + 38)
        except asyncio.TimeoutError:
            reply = {"error": "timeout"}
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            reply = {"error": "offline"}
        except ValueError:
            reply = {"error": "large"}
        text = reply.get("text", "").strip()
        code = reply.get("error")
        audit.record("agents", "local.text", detail={"reason": code} if code in _ERRORS else None, target=self.id + "/" + (chosen or "default"),
                     outcome="ok" if text else "failed")
        if not text:
            raise AgentError(self.id, _ERRORS.get(reply.get("error"), _ERRORS["failed"]), kind="unavailable")
        return text

    async def draw(self, prompt: str) -> bytes:
        """只用本次对话选定的来源和型号，不查全局生图设置，也不传对话历史。"""
        try:
            target = image_target(self)
            return await generate_png(target, prompt, [], backend=self)
        except ServiceError as exc:
            raise AgentError(self.id, str(exc), kind="unavailable") from exc

    async def generate(self, req: TextRequest) -> AsyncIterator[str]:
        yield await self.complete(req.prompt, req.system, req.timeout)

    async def see(self, req: VisionRequest, observed=None) -> AsyncIterator[str]:
        raise AgentError(self.id, "文本模式不支持图片", kind="unavailable")
        yield ""  # pragma: no cover

    async def run_task(self, req: TaskRequest) -> TaskResult:
        if req.write or req.skill or req.builtin_skill:
            raise AgentError(self.id, "此智能体仅处理文本，请换用支持工具的智能体", kind="unavailable")
        text = await self.complete(req.prompt, req.system, req.timeout)
        # 无原生会话的文本后端使用现有的续聊标识保存上一次明确选择的型号。
        return TaskResult(text=text, session_id=self.requested)


BACKENDS = {a.id: a for a in (HostBackend("codex", "Codex"), HostBackend("claude", "Claude Code"),
                               HostBackend("antigravity", "Antigravity"))}


TEXT_PREFIX = "text/"


def text_selection(value: str) -> tuple[HostBackend, str]:
    """text/<执行端>:<原始型号>。仅对已启用、在线、可用的精确组合放行。"""
    key, _, model = value.removeprefix(TEXT_PREFIX).partition(":")
    if not allowed():
        raise AgentError(key, "文本智能体仅限管理员使用", kind="unavailable")
    if not value.startswith(TEXT_PREFIX) or key not in BACKENDS or not model or model.strip() != model:
        raise AgentError(key, "文本模型无效，请重新选择", kind="unavailable")
    backend = BACKENDS[key].for_model(model)
    det = backend.detect()
    if not det.ready or model not in det.models:
        raise AgentError(key, det.problem or "文本模型未就绪，请重新选择", kind="unavailable")
    return backend, model


def text_directory() -> list[dict]:
    """型号和账号显示名来自同一份文本智能体目录。绝不返回执行端的内部校验码。"""
    if not allowed():
        return []
    result = []
    for key, backend in BACKENDS.items():
        det = backend.detect()
        if not det.models or not det.logged_in:
            continue
        # 默认型号未设或失效时，仍允许明确选取未被关闭的型号。
        if not det.ready and not backend.for_model(det.models[0]).detect().ready:
            continue
        image = (host_link.read().get(key) or {}).get("image") is True
        result.append({"native_image": image, "id": TEXT_PREFIX + key, "label": backend.label, "text_only": True,
                       "account": det.account, "models": det.models, "model_count": len(det.models),
                       "key_status": "valid", "default_model": det.model if det.ready else ""})
    return result


def image_target(backend: HostBackend | None = None) -> dict[str, str]:
    """只允许已启用的本机执行端。临时身份码不返回网页，不写入配置。"""
    if not allowed():
        raise ServiceError(403, "生图仅对管理员开放")
    backend = backend or BACKENDS["local-codex"]
    row = host_link.read().get(backend.id) or {}
    if backend.id == "local-codex" and row.get("image") is False:
        raise ServiceError(503, "本机 Codex 当前为按量计费登录，请切换到订阅账号")
    if row.get("image") is not True:
        raise ServiceError(503, backend.label + " 生图未连接，请检查当前账号和执行器")
    if not row.get("key"):
        raise ServiceError(503, "本机生图未连接，请启动或更新 Mac 上的本机执行器")
    det = backend.detect()
    if not det.ready:
        raise ServiceError(503, det.problem or "请检查当前账号和模型设置")
    return {"agent": backend.id, "key": row["key"], "model": det.model or ""}


async def generate_png(target: dict[str, str], prompt: str, refs: list[str], *,
                       backend: HostBackend | None = None) -> bytes:
    if image_target(backend) != target:
        raise ServiceError(409, "本机账号或模型已变化，请重新提交")
    body = {**target, "action": "image", "prompt": prompt, "refs": refs, "timeout": 240}
    try:
        reply = await asyncio.wait_for(host_link.request(body), 280)
    except asyncio.TimeoutError:
        reply = {"error": "timeout"}
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        reply = {"error": "offline"}
    except ValueError:
        reply = {"error": "large"}
    try:
        raw = base64.b64decode(reply.get("png", ""), validate=True)
        with Image.open(BytesIO(raw), formats=("PNG",)) as image:
            image.verify()
        ok = not reply.get("error")
    except (ValueError, TypeError, OSError, SyntaxError, Image.DecompressionBombError):
        ok = False
    error = reply.get("error") or "invalid"
    reason = error if isinstance(error, str) and error in _IMAGE_ERRORS else "failed"
    audit.record("agents", "local.image", target=target["agent"] + "/" + (target["model"] or "default"),
                 outcome="ok" if ok else "failed", detail=None if ok else {"reason": reason})
    if not ok:
        raise ServiceError(502, BACKENDS[target["agent"]].label + " 生图失败：" + _IMAGE_ERRORS[reason])
    return raw
