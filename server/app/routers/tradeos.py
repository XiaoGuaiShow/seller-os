"""SellerOS relying party. Only the browser that started the flow can finish it."""
from __future__ import annotations

import re
import secrets
import time
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel

from app.core import secret_env, tradeos, users
from app.core.version import app_version
from app.core.errors import ServiceError
from app.core.brand import LEGACY_COOKIE, session_token
from app.core.config import settings
from app.core.security import _resolve_session_principal, issue_session

router = APIRouter(prefix="/tradeos")
_FLOW = "__Host-selleros-flow"
_signer = URLSafeTimedSerializer(settings.secret_key, salt="selleros.tradeos.flow")
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _canonical(request: Request) -> bool:
    return request.headers.get("host", "").lower() == settings.tradeos_origin.removeprefix("https://")


def _platform(request: Request, response: Response) -> None:
    response.headers.update(_HEADERS)
    key = secret_env.get("SELLER_OS_ADMIN_BRIDGE_SECRET")
    if not (_canonical(request) and tradeos.configured()
            and re.fullmatch(r"[a-zA-Z0-9_-]{43,128}", key)
            and key not in (secret_env.get("TRADEOS_SSO_SECRET"), settings.secret_key)):
        raise HTTPException(503, "平台管理未配置")
    header = request.headers.get("authorization", "")
    if (any(name in request.headers for name in ("cookie", "origin", "referer"))
            or len(request.headers.getlist("authorization")) != 1
            or not secrets.compare_digest(header.encode(), ("Bearer " + key).encode())):
        raise HTTPException(403, "平台认证失败")


platform = APIRouter(prefix="/admin", dependencies=[Depends(_platform)])


@platform.post("/accounts")
def accounts(body: dict) -> dict:
    subjects = body.get("subjects")
    if (not isinstance(subjects, list) or not 1 <= len(subjects) <= 100
            or any(not isinstance(s, str) or not tradeos.TOKEN.fullmatch(s) for s in subjects)
            or len(set(subjects)) != len(subjects)):
        raise HTTPException(400, "账号标识无效")
    return {"accounts": users.linked_accounts(settings.tradeos_issuer, subjects)}


@platform.post("/access")
def access(body: dict) -> dict:
    subject, active = body.get("subject"), body.get("active")
    if (not isinstance(subject, str) or not tradeos.TOKEN.fullmatch(subject)
            or not isinstance(active, bool)):
        raise HTTPException(400, "账号标识或状态无效")
    if not users.set_linked_access(settings.tradeos_issuer, subject, active):
        raise HTTPException(409, "账号未开通或不可修改")
    return {"subject": subject, "active": active}


@platform.post("/health")
def platform_health(request: Request) -> dict:
    from app.services import schedules
    from app.services.agent_backends import host_link

    scheduler = getattr(request.app.state, "selleros_scheduler", None)
    return {
        "service": "SellerOS", "version": app_version(),
        "worker": host_link.heartbeat(time.time()),
        "scheduler": scheduler is not None and not scheduler.done(),
        "tasks": schedules.platform_summary(),
    }


@platform.post("/maintenance")
def maintenance(body: dict) -> dict:
    from app.services import platform_settings
    return platform_settings.overview(body)


@platform.post("/maintenance/settings")
def maintenance_settings(body: dict) -> dict:
    from app.services import platform_settings
    return platform_settings.update(body)


@platform.post("/maintenance/backups")
def maintenance_backups(body: dict) -> dict:
    from app.services import platform_backups
    return platform_backups.overview(body)


@platform.post("/maintenance/backup")
def maintenance_backup(body: dict, background: BackgroundTasks) -> dict:
    from app.services import platform_backups
    receipt = platform_backups.submit(body)
    background.add_task(platform_backups.execute, receipt["id"], body["actor"], receipt["action"])
    return receipt


router.include_router(platform)


@router.get("/status")
def status(request: Request, response: Response) -> dict:
    response.headers.update(_HEADERS)
    return {"enabled": True, "available": tradeos.configured() and _canonical(request)}


@router.get("/home")
def home(request: Request):
    """Leave SellerOS without starting a new authorization or signing out of TradeOS."""
    if not tradeos.configured() or not _canonical(request):
        return RedirectResponse("/login?tradeos=unavailable", 303, headers=_HEADERS)
    return RedirectResponse(settings.tradeos_issuer + "/", 303, headers=_HEADERS)


@router.get("/start")
def start(request: Request, source: str = "public"):
    if not tradeos.configured() or not _canonical(request):
        return RedirectResponse("/login?tradeos=unavailable", 303, headers=_HEADERS)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(32)
    query = urlencode({"state": state, "challenge": tradeos.challenge(verifier)})
    issuer = settings.tradeos_issuer
    target = "/selleros/authorize?" + query
    if source == "system":
        issuer = "https://system." + issuer.removeprefix("https://")
        target = "/system" + target
    response = RedirectResponse(issuer + target, 303, headers=_HEADERS)
    response.set_cookie(
        _FLOW, _signer.dumps({"state": state, "verifier": verifier}),
        httponly=True, secure=True, samesite="lax", max_age=600, path="/",
    )
    return response


def clear_flow(response: Response) -> None:
    response.delete_cookie(_FLOW, secure=True, httponly=True, samesite="lax")


class Callback(BaseModel):
    code: str
    state: str


@router.post("/callback")
def callback(body: Callback, request: Request, response: Response) -> dict:
    if not tradeos.configured() or not _canonical(request) or (
        request.headers.get("origin") != settings.tradeos_origin
    ):
        raise HTTPException(403, "登录来源无效。")
    try:
        flow = _signer.loads(request.cookies.get(_FLOW, ""), max_age=600)
    except BadSignature:
        raise HTTPException(400, "登录请求已过期，请重新登录。") from None
    if not (tradeos.TOKEN.fullmatch(body.code) and tradeos.TOKEN.fullmatch(body.state)
            and secrets.compare_digest(body.state, flow["state"])):
        raise HTTPException(400, "请从原浏览器重新发起登录。")

    current_id = None
    token = session_token(request.cookies, settings.session_cookie_name)
    if token:
        try:
            current_id = _resolve_session_principal(token)["id"]
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
    try:
        identity = tradeos.exchange(body.code, flow["verifier"], body.state)
    except ServiceError as exc:
        raise HTTPException(exc.status_code, exc.detail) from None
    try:
        user = users.tradeos_user(identity["iss"], identity["sub"], identity["email"], current_id)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from None
    response.headers.update(_HEADERS)
    clear_flow(response)
    response.delete_cookie(LEGACY_COOKIE, path="/")
    response.set_cookie(
        settings.session_cookie_name, issue_session(user["id"], "user", tradeos=identity),
        httponly=True, secure=True, samesite="lax", path="/", max_age=settings.session_max_age_seconds,
    )
    return {"ok": True}
