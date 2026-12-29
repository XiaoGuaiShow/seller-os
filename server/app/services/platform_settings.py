"""Small host-wide policy surface for the authenticated TradeOS service only."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from app.core import audit, config, hub_settings, secrets, security
from app.core.errors import ServiceError
from app.services import ivyea_agent_service, skill_repo
from app.services.agent_backends import catalog, host, host_link, registry

_LIMITS = {
    "alert_threshold": (10, 9999),
    "alert_sustain": (1, 60),
    "alert_cooldown": (1, 1440),
    "agent_cli_concurrency": (1, 16),
}
_SWITCHES = ("ivyea_agent_auto_start", "skill_market_enabled")
_BUDGET = "ai_budget_monthly_usd"
_DEFAULT = "global_agent"
_KEYS = {*_LIMITS, *_SWITCHES, _BUDGET, _DEFAULT}


def operator(body: dict, *fields: str) -> int:
    actor = body.get("actor")
    if (set(body) != {"actor", *fields} or type(actor) is not int or not 0 < actor < 2**53
            or security.current_user.get() is not None or security.workspace_id() is not None):
        raise ServiceError(400, "平台操作参数无效")
    return actor


def record(actor: int, action: str, target: str, outcome: str = "ok") -> None:
    audit.record("tradeos", action, target=target, outcome=outcome,
                 actor_id=f"tradeos:{actor}", actor_name=f"TradeOS #{actor}")


def _valid(key: str, value: object) -> bool:
    if key in _LIMITS:
        low, high = _LIMITS[key]
        return type(value) is int and low <= value <= high
    if key in _SWITCHES:
        return type(value) is bool
    if key == _BUDGET:
        return type(value) in (int, float) and 0 <= value <= 2**53 - 1
    return (key == _DEFAULT and isinstance(value, str)
            and (value == catalog.builtin_id() or value in host.BACKENDS))


def _settings_file() -> Path:
    path = Path(config.settings.data_dir) / "hub_settings.json"
    if (hub_settings._path() != path or path.is_symlink()
            or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1))):
        raise ServiceError(409, "请在本机检查全局配置")
    return path


def _snapshot() -> tuple[dict, dict]:
    path = _settings_file()
    try:
        raw = json.loads(path.read_bytes()) if path.exists() else {}
    except (OSError, ValueError):
        raise ServiceError(409, "请在本机检查全局配置") from None
    if not isinstance(raw, dict):
        raise ServiceError(409, "全局配置无效")
    # Do not let an otherwise read-only health request create a replacement key.
    master = path.parent / ".master.key"
    if master.is_symlink() or (any(secrets.is_encrypted(v) for v in raw.values())
                               and not master.is_file()):
        raise ServiceError(409, "请在本机检查主密钥")
    values = {key: hub_settings.get(key) for key in _KEYS}
    # Match ensure_available() on installations with an environment override.
    if not isinstance(values["ivyea_agent_auto_start"], bool):
        values["ivyea_agent_auto_start"] = os.getenv("IVYEA_AGENT_AUTO_START", "1").lower() not in {
            "0", "false", "no",
        }
    selected = values[_DEFAULT]
    if not isinstance(selected, str):
        raise ServiceError(409, "当前智能体无效")
    values[_DEFAULT] = registry.normalize(selected) if selected.strip() else catalog.builtin_id()
    if (values[_DEFAULT] not in {*catalog.AGENTS, *host.BACKENDS}
            or any(not _valid(k, v) for k, v in values.items() if k != _DEFAULT)):
        raise ServiceError(409, "请在本机检查全局配置的取值")
    policies = {"config": values, "script_install": hub_settings.get("skill_market_allow_class_b") is True}
    revision = hashlib.sha256(json.dumps(policies, sort_keys=True).encode()).hexdigest()
    return raw, {**policies, "revision": revision}


def _agents() -> list[dict]:
    # The usual detection flow may adopt old credentials or execute local tools.
    # Only use the configured service's health check and the worker's last snapshot.
    status = ivyea_agent_service.availability()
    health = status.get("health") or {}
    model = health.get("model") if isinstance(health, dict) else None
    online = status.get("available") is True
    ready = (online and isinstance(model, dict) and bool(model.get("model"))
             and not str(model.get("key_status", "")).startswith("missing"))
    rows = [{"id": catalog.builtin_id(), "available": online, "ready": ready}]
    for key, backend in host.BACKENDS.items():
        item = backend.detect()
        rows.append({"id": key, "available": item.installed, "ready": item.installed and item.ready})
    return rows


def overview(body: dict) -> dict:
    operator(body)
    with hub_settings._save_lock:
        _, policies = _snapshot()
    # Only expose installed identifiers. Do not parse skill bodies, scripts or user files.
    root = skill_repo.SKILLS_ROOT
    names = [] if root.is_symlink() else sorted(
        item.name for item in skill_repo._iter_skill_candidates(root)
        if re.fullmatch(r"[A-Za-z0-9_./-]{1,180}", item.name)
        and not item.skill_md.is_symlink() and item.skill_md.is_file()
    )
    return {**policies, "worker": host_link.heartbeat(time.time()), "agents": _agents(),
            "skills": names[:200], "skill_count": len(names)}


def update(body: dict) -> dict:
    actor = operator(body, "revision", "changes")
    changes = body["changes"]
    if (not isinstance(changes, dict) or not changes
            or not all(_valid(key, value) for key, value in changes.items())):
        raise ServiceError(400, "设置项或取值无效")
    with hub_settings._save_lock:
        raw, previous = _snapshot()
        if body["revision"] != previous["revision"]:
            raise ServiceError(409, "设置已变化，请刷新后核对")
    if _DEFAULT in changes and not any(
        a["id"] == changes[_DEFAULT] and a["ready"] for a in _agents()
    ):
        raise ServiceError(409, "目标智能体未就绪")

    with hub_settings._save_lock:
        path = _settings_file()
        # Preserve even unknown and encrypted fields exactly as stored. The normal
        # full-form save would decrypt, re-encrypt and expand unrelated defaults.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".platform-", suffix=".tmp", delete=False) as tmp:
            scratch = Path(tmp.name)
            try:
                json.dump({**raw, **changes}, tmp, ensure_ascii=False, indent=2, allow_nan=False)
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                if _snapshot() != (raw, previous):
                    raise ServiceError(409, "配置已变化，请刷新")
                os.replace(scratch, path)
            finally:
                scratch.unlink(missing_ok=True)
        if _DEFAULT in changes:
            registry.invalidate()
        _, result = _snapshot()
        if any(result["config"][k] != v for k, v in changes.items()):
            raise ServiceError(409, "未能核实保存结果")
    record(actor, "settings.update", ",".join(sorted(changes)))
    return result
