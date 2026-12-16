"""SellerOS distribution identifiers and one-way compatibility with old installations."""
from __future__ import annotations

import os
from typing import Mapping, MutableMapping, Optional

PRODUCT = "SellerOS"
REPOSITORY = "XiaoGuaiShow/seller-os"
RELEASES = f"https://github.com/{REPOSITORY}/releases"
RELEASE_API = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
WINDOWS_ASSET = "SellerOS-Windows-x64.zip"
LEGACY_COOKIE = "ivyea_ops_session"
LEGACY_PREFIX = "IVYEA_OPS_"
PREFIX = "SELLER_OS_"


def import_legacy_env(env: MutableMapping[str, str] = os.environ) -> None:
    """Map aliases in memory only. Refuse conflicting identity or storage settings."""
    for key, value in list(env.items()):
        if not key.startswith(LEGACY_PREFIX):
            continue
        suffix = key[len(LEGACY_PREFIX):]
        new = PREFIX + suffix
        if new in env and env[new] != value and suffix in {
            "ROOT", "DATA_DIR", "USER", "SECRET", "PASSWORD_HASH", "ADMIN_PASSWORD",
            "ALERT_APP_SECRET", "KIRO_GATEWAY_KEY",
        }:
            raise RuntimeError(f"配置冲突，请核对 {new} 与 {key}，保留同一份配置后再启动。")
        env.setdefault(new, value)


def session_token(cookies: Mapping[str, str], name: str) -> Optional[str]:
    """Do not downgrade to the previous identity when a new cookie is present."""
    return cookies.get(name, cookies.get(LEGACY_COOKIE))
