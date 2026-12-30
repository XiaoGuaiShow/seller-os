"""Personal text-only connections. No inherited host keys, supplied URLs or tools."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core import hub_settings, secrets, security
from app.core.errors import ServiceError
from app.services.model_endpoints import PROVIDER_BASE

# Fixed OpenAI-compatible endpoints. Never accept a URL or read an admin preset.
_PROVIDERS = {
    "deepseek": "DeepSeek", "openai": "OpenAI", "dashscope": "阿里云百炼",
    "siliconflow": "硅基流动", "zhipu": "智谱", "openrouter": "OpenRouter",
}
_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,119}")
_KEY = re.compile(r"[!-~]{1,512}")


class ConfigurationError(RuntimeError):
    """Only fixed, user-safe guidance. Never include the remote response or credentials."""


@dataclass(frozen=True)
class Connection:
    provider: str
    model: str
    api_key: str = field(repr=False)

    def valid(self) -> bool:
        return bool(self.provider in _PROVIDERS and _MODEL.fullmatch(self.model)
                    and _KEY.fullmatch(self.api_key) and not secrets.is_encrypted(self.api_key)
                    and self.model != self.api_key)

    @property
    def endpoint(self) -> str:
        return PROVIDER_BASE[self.provider]


def connection() -> Connection | None:
    """Missing personal credentials preserve existing behavior. Broken credentials never fall back."""
    if security.workspace_id() is None:
        return None
    cfg = hub_settings.load(strict=True)
    values = [cfg[f"personal_text_{k}"] for k in ("provider", "model", "api_key")]
    if all(value == "" for value in values):
        return None
    return Connection(*(value if isinstance(value, str) else "" for value in values))


def status() -> dict:
    if security.workspace_id() is None:
        raise ServiceError(403, "仅限个人工作区")
    target = connection()
    configured = target is not None and target.valid()
    return {
        "configured": configured, "invalid": target is not None and not configured,
        "provider": target.provider if configured else "", "model": target.model if configured else "",
        "providers": [{"id": key, "label": label, "endpoint": PROVIDER_BASE[key]}
                      for key, label in _PROVIDERS.items()],
    }


def save(target: Connection | None) -> dict:
    if security.workspace_id() is None:
        raise ServiceError(403, "仅限个人工作区")
    if target is not None and not target.valid():
        raise ServiceError(400, "请核对文本服务商、模型名称和 API 密钥")
    hub_settings.load(strict=True)
    hub_settings.save({"personal_text_provider": target.provider if target else "",
                       "personal_text_model": target.model if target else "",
                       "personal_text_api_key": target.api_key if target else ""})
    return status()
