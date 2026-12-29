"""SellerOS relying party. Only the browser that started the flow can finish it."""
from __future__ import annotations

import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from pydantic import BaseModel

from app.core import tradeos, users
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


@router.get("/status")
def status(request: Request, response: Response) -> dict:
    response.headers.update(_HEADERS)
    return {"enabled": settings.tradeos_enabled, "available": tradeos.configured() and _canonical(request)}


@router.get("/start")
def start(request: Request, source: str = "public", register: bool = False):
    if not settings.tradeos_enabled:
        return RedirectResponse("/", 303, headers=_HEADERS)
    if not tradeos.configured() or not _canonical(request):
        return RedirectResponse("/login?tradeos=unavailable", 303, headers=_HEADERS)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(32)
    query = urlencode({"state": state, "challenge": tradeos.challenge(verifier)})
    issuer = settings.tradeos_issuer
    target = "/selleros/authorize?" + query
    if register:
        target = "/register?" + urlencode({"redirect": target})
    elif source == "system":
        issuer = "https://system." + issuer.removeprefix("https://")
        target = "/system" + target
    response = RedirectResponse(issuer + target, 303, headers=_HEADERS)
    response.set_cookie(
        _FLOW, _signer.dumps({"state": state, "verifier": verifier}),
        httponly=True, secure=True, samesite="lax", max_age=600, path="/",
    )
    return response


def clear_flow(response: Response) -> None:
    if settings.tradeos_enabled:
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
