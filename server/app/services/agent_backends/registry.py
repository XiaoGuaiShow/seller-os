"""Agent 注册表：有哪几家、全局选的是哪家、它现在能不能干活。

调用方只用这几个函数：
- :func:`current` 全局 Agent（选的那家不可用时**不**偷换，调用它会抛出说清原因的 AgentError）
- :func:`get`     按 id 取某一家（审计页可以单独指定）
- :func:`builtin` 随 ops 打包的那一家（看图兜底等「不管全局选谁都由它来」的事）
- :func:`knowledge_home` 全局 Agent 若是知识库的家就返回它，否则 None
- :func:`detect_all` 五家的真实状态（缓存 20 秒；``fresh=True`` 强刷）
- :func:`select`  改全局选择（校验 + 落配置）。接入共享层是上层（services.global_agent）的事，
  这里不碰 —— 注册表在最底下，不认识共享层。

**别用 id 做判断**：``current_id() == "某家"`` 由架构守卫拦下，要分情况就问 ``capabilities()``。

加一家 Agent：写一个实现 AgentBackend 协议的模块，在 ``_BACKENDS`` 里加一行，再在
catalog.AGENTS 里登记显示名和可执行文件名。别的地方都不用改。
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from . import host, host_link
from .antigravity import AntigravityBackend
from .claude import ClaudeBackend
from .codex import CodexBackend
from .hermes import HermesBackend
from .ivyea import IvyeaBackend
from .catalog import builtin_id
from .protocol import AgentBackend, AgentError, Detection, KnowledgeHome
from .settings import DEFAULT_AGENT, selected

logger = logging.getLogger("seller_os.services.agent_backends.registry")

#: 顺序 = 界面上的顺序。IvyeaAgent 排第一：它是默认服务，也提供知识库和记忆。
_BACKENDS: dict[str, AgentBackend] = {
    b.id: b for b in (IvyeaBackend(), ClaudeBackend(), CodexBackend(), AntigravityBackend(), HermesBackend())
}

#: 老 id → 新 id。审计任务表、旧前端里存的是 runner 名（ivyea-agent），读进来统一转。
ALIASES = {"ivyea-agent": "ivyea", "agy": "antigravity", "claude-code": "claude"}

_DETECT_TTL = 20.0
_detect_cache: tuple[float, list[Detection]] = (0.0, [])
_detect_lock = threading.Lock()


def ids() -> list[str]:
    from app.core.security import workspace_id
    return [builtin_id()] if workspace_id() is not None else [*_BACKENDS, *_local_ids()]


def _local_ids() -> list[str]:
    # 未启用的安装不显示额外选项。已选择的本机执行端离线时不自动改用别家。
    if host.allowed() and host_link.snapshot().is_file():
        return list(host.BACKENDS)
    key = selected()
    return [key] if key in host.BACKENDS else []


def normalize(agent_id: str) -> str:
    key = (agent_id or "").strip().lower()
    return ALIASES.get(key, key)


def get(agent_id: str) -> AgentBackend:
    key = normalize(agent_id)
    from app.core.security import workspace_id
    if workspace_id() is not None and key != builtin_id():
        raise AgentError(key, "个人账号不能使用主机上的智能体", kind="unavailable")
    backend = _BACKENDS.get(key) or host.BACKENDS.get(key)
    if backend is None:
        raise AgentError(key or "?", f"不认识的智能体：{agent_id}", kind="unavailable")
    return backend


def current_id() -> str:
    from app.core.security import workspace_id
    if workspace_id() is not None:
        return builtin_id()
    key = normalize(selected())
    if key not in _BACKENDS and key not in host.BACKENDS:
        logger.warning("配置里的全局智能体 %r 不认识，按 %s 处理", key, DEFAULT_AGENT)
        return DEFAULT_AGENT
    return key


def current() -> AgentBackend:
    key = current_id()
    return _BACKENDS.get(key) or host.BACKENDS[key]


def builtin() -> AgentBackend:
    return _BACKENDS[builtin_id()]


def knowledge_home() -> Optional[KnowledgeHome]:
    """全局 Agent 若是知识库的家（native_knowledge 且实现了 KnowledgeHome）就返回它。"""
    from app.core.security import workspace_id
    if workspace_id() is not None:
        return None
    backend = current()
    if backend.capabilities().native_knowledge and isinstance(backend, KnowledgeHome):
        return backend
    return None


def detect_all(*, fresh: bool = False) -> list[Detection]:
    from app.core.security import workspace_id
    if workspace_id() is not None:
        # 不探测主机 CLI、读取部署账号和上一轮业务错误，也不触发旧模型配置接管。
        return [builtin().detect()]
    result = _service_detections(fresh=fresh)
    for key in _local_ids():
        backend = host.BACKENDS[key]
        if host.allowed():
            result.append(backend.detect())
        else:
            result.append(Detection(key, backend.label, problem="文本智能体仅限管理员使用", capabilities=backend.capabilities()))
    return result


def _service_detections(*, fresh: bool) -> list[Detection]:
    global _detect_cache
    with _detect_lock:
        stamp, cached = _detect_cache
        if not fresh and cached and time.monotonic() - stamp < _DETECT_TTL:
            return list(cached)

    def one(backend: AgentBackend) -> Detection:
        try:
            return backend.detect()
        except Exception as exc:  # noqa: BLE001 —— 一家探测炸了不能带走整页
            logger.warning("探测 %s 失败", backend.id, exc_info=True)
            return Detection(id=backend.id, label=backend.label, problem=f"探测失败：{exc}",
                             capabilities=backend.capabilities())

    with ThreadPoolExecutor(max_workers=len(_BACKENDS), thread_name_prefix="agent-detect") as pool:
        result = list(pool.map(one, _BACKENDS.values()))
    with _detect_lock:
        _detect_cache = (time.monotonic(), list(result))
    return result


def detect(agent_id: str, *, fresh: bool = False) -> Detection:
    key = normalize(agent_id)
    for d in detect_all(fresh=fresh):
        if d.id == key:
            return d
    raise AgentError(key, f"不认识的智能体：{agent_id}", kind="unavailable")


def invalidate() -> None:
    global _detect_cache
    with _detect_lock:
        _detect_cache = (0.0, [])


def select(agent_id: str) -> dict:
    """仅允许切换到已就绪的执行端。"""
    from app.core import hub_settings
    key = normalize(agent_id)
    backend = get(key)
    det = detect(key, fresh=True)
    if not det.installed:
        raise AgentError(key, f"{backend.label} 没装在这台机器上，装好后再选", kind="unavailable")
    if not det.ready:
        raise AgentError(key, f"{backend.label} 未就绪：{det.problem or '请检查登录和模型'}", kind="unavailable")
    hub_settings.save({"global_agent": key})
    from app.core import audit
    audit.record("agents", "global.select", target=key)
    invalidate()
    return {"selected": key, "detection": det.to_dict()}
