"""Pin host operations to one independently verified TradeOS link."""
from __future__ import annotations

import hashlib
import json
import secrets

from app.core.config import settings


def binding(uid: int, issuer: str, subject: str) -> str:
    if type(uid) is not int or uid < 1 or not issuer or not subject:
        raise ValueError("无有效的统一账号关联")
    data = json.dumps([issuer, subject], separators=(",", ":")).encode()
    return f"tradeos:{uid}:{hashlib.sha256(data).hexdigest()}"


def authorized(uid: int, issuer: str, subject: str) -> bool:
    return bool(settings.host_admin and issuer == settings.tradeos_issuer and
                secrets.compare_digest(settings.host_admin.encode(), binding(uid, issuer, subject).encode()))
