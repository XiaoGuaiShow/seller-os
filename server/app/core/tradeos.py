"""Single configured TradeOS issuer. Identity is received over HTTPS only."""
from __future__ import annotations

import base64
import hashlib
import re
import time
from threading import Lock

import httpx

from app.core import secret_env
from app.core.config import settings
from app.core.errors import ServiceError

_ORIGIN = re.compile(r"https://[a-z0-9][a-z0-9.-]*[a-z0-9](?::[0-9]+)?")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_verified: dict[tuple[str, str, str], float] = {}
_lock = Lock()


def configured() -> bool:
    secret = secret_env.get("TRADEOS_SSO_SECRET")
    return bool(
        settings.tradeos_enabled and not settings.cookie_domain
        and _ORIGIN.fullmatch(settings.tradeos_issuer)
        and _ORIGIN.fullmatch(settings.tradeos_origin)
        and settings.tradeos_origin != settings.tradeos_issuer
        and (not settings.allowed_origins or settings.tradeos_origin in settings.allowed_origins)
        and re.fullmatch(r"[a-zA-Z0-9_-]{43,128}", secret)
        and settings.secret_key != secret and len(settings.secret_key) >= 32
    )


def challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def _post(endpoint: str, body: dict) -> dict:
    if not configured():
        raise ServiceError(503, "统一登录暂不可用，请联系管理员。")
    try:
        response = httpx.post(
            settings.tradeos_issuer + "/api/auth/selleros/" + endpoint,
            auth=("selleros", secret_env.get("TRADEOS_SSO_SECRET")),
            json=body, timeout=4.0, follow_redirects=False, trust_env=False,
        )
        if response.status_code == 400:
            raise ServiceError(400, "登录请求已失效，请重新登录。")
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise ServiceError(503, "暂时无法核验 TradeOS 登录，请稍后重试。") from None
    return data


def task_account_active(subject: str) -> bool:
    """A scheduled job belongs to the account, independent of browser sessions."""
    data = _post("account", {"sub": subject})
    return (isinstance(data, dict) and data.get("active") is True
            and data.get("sub") == subject and data.get("iss") == settings.tradeos_issuer
            and data.get("aud") == "selleros")


def _request(endpoint: str, body: dict) -> dict:
    data = _post(endpoint, body)
    if not (isinstance(data, dict) and data.get("active") is True
            and data.get("iss") == settings.tradeos_issuer and data.get("aud") == "selleros"
            and all(isinstance(data.get(k), str) and TOKEN.fullmatch(data[k]) for k in ("sub", "sid"))):
        raise ServiceError(401, "TradeOS 登录已失效，请重新登录。")
    return data


def exchange(code: str, verifier: str, state: str) -> dict:
    data = _request("exchange", {"code": code, "verifier": verifier, "state": state})
    if not isinstance(data.get("email"), str):
        raise ServiceError(400, "TradeOS 账号缺少邮箱。")
    return data


def check_session(identity: dict) -> None:
    if not configured() or identity.get("iss") != settings.tradeos_issuer:
        raise ServiceError(401, "统一登录已失效")
    key = (identity["iss"], identity["sub"], identity["sid"])
    now = time.monotonic()
    with _lock:
        if _verified.get(key, 0) > now:
            return
    data = _request("session", {"sid": key[2], "sub": key[1]})
    if (data["sub"], data["sid"]) != key[1:]:
        raise ServiceError(401, "统一登录已失效")
    with _lock:
        if len(_verified) >= 1024:
            _verified.clear()
        _verified[key] = now + 30
