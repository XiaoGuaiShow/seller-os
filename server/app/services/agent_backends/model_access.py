"""SellerAgent 服务商与本机文本入口的开关。只保存选择，不接触登录或密钥。"""
from __future__ import annotations

from app.core.errors import ServiceError

# 对齐 SellerAgent 接收「主脑配置」时的别名。逐轮 provider:model 使用目录原始 id。
CONFIG_ALIASES = {"google": "gemini", "kimi": "kimi-coding", "moonshot": "kimi"}


def config_id(name: str) -> str:
    name = name.strip().lower()
    return CONFIG_ALIASES.get(name, name)


def saved_primary(cfg: dict) -> tuple[str, str]:
    return (config_id(str(cfg.get("ivyea_agent_provider") or "")),
            str(cfg.get("ivyea_agent_model") or "").strip())


def rule(cfg: dict, key: str, *, default: bool) -> tuple[bool, list[str]]:
    stored = cfg.get("model_access") or {}
    if not isinstance(stored, dict):
        return False, []
    if key not in stored:
        return default, []
    item = stored[key]
    if not isinstance(item, dict) or not isinstance(item.get("disabled_models"), list):
        return False, []
    return item.get("enabled") is True, item["disabled_models"]


def visible(row: dict) -> dict:
    hidden = set(row["disabled_models"])
    models = [m for m in row.get("models", []) if m not in hidden]
    return {**row, "models": models, "model_count": len(models),
            "default_model": "" if row.get("default_model") in hidden else row.get("default_model", "")}


def require(provider: str, model: str, cfg: dict, *, current: str = "") -> None:
    enabled, blocked = rule(cfg, provider, default=provider in (current, saved_primary(cfg)[0]))
    if not provider or not enabled:
        raise ServiceError(403, "该服务商未启用，请在「系统配置 → AI 模型」中管理，或改选其他模型。")
    if model in blocked or (not model and blocked):
        raise ServiceError(403, "该模型已关闭或默认型号无法确认，请重新选择已启用的模型。")


def protect_and_merge(changes: dict, rows: list[dict], cfg: dict) -> dict:
    """只合并本次编辑的服务商。拒绝未知字段及关闭运行中或已保存的主脑。"""
    known = {p["id"]: p for p in rows}
    if not isinstance(changes, dict) or not changes or not changes.keys() <= known.keys():
        raise ServiceError(400, "服务商清单已变化，请刷新后重试。")
    result = dict(cfg.get("model_access") or {})
    for key, edit in changes.items():
        row = known[key]
        if (not isinstance(edit, dict) or set(edit) != {"enabled", "disabled_models"}
                or type(edit["enabled"]) is not bool or not isinstance(edit["disabled_models"], list)
                or len(edit["disabled_models"]) > 2000
                or any(not isinstance(m, str) or not m or m.strip() != m or len(m) > 256
                       for m in edit["disabled_models"])):
            raise ServiceError(400, "模型开关格式不正确。")
        off = sorted(set(edit["disabled_models"]))
        if row["protected"] and (not edit["enabled"] or set(off).intersection(row["protected_models"])
                                 or (off and not row["protected_models"])):
            raise ServiceError(409, "当前主脑或全局智能体正在使用此项，请先指定其他已启用的模型或服务。")
        # 无法再取到的旧型号仍可解除限制，但不凭空接受新名字。
        if set(off).difference(row["disabled_models"], row.get("models") or []):
            raise ServiceError(409, "可选模型已变化，请刷新后重试。")
        result[key] = {"enabled": edit["enabled"], "disabled_models": off}
    return result
