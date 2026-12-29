"""The tests use only synthetic accounts, isolated settings and mock HTTPS."""
import asyncio
import secrets
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import security, tradeos, users
from app.core.config import settings
from app.core.brand import session_token
from app.routers.auth import router

SELLER = "https://seller.trade.test"
ISSUER = "https://trade.test"
BASE = "/api/auth/tradeos/"


class TradeLogin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(users, "_DB", Path(tmp.name) / "users.sqlite3"))
        self.enterContext(patch.multiple(
            settings, tradeos_enabled=True, tradeos_issuer=ISSUER, tradeos_origin=SELLER,
            admin_user="reserved@example.test", cookie_domain="", allowed_origins=[SELLER],
        ))
        self.enterContext(patch.object(tradeos.secret_env, "get", return_value=secrets.token_urlsafe(32)))
        users.init_db()
        users.init_db()
        app = FastAPI()
        app.include_router(router, prefix="/api/auth")
        @app.middleware("http")
        async def bind_identity(request, call_next):
            async with security.request_identity(session_token(request.cookies, settings.session_cookie_name)):
                return await call_next(request)

        self.client = TestClient(app, base_url=SELLER, follow_redirects=False, headers={"origin": SELLER})
        self.identity = dict(
            iss=ISSUER, aud="selleros", active=True, sub=secrets.token_urlsafe(32),
            sid=secrets.token_urlsafe(32), email="new@example.test", role="admin", permissions=["mail"],
        )
        self.network = self.enterContext(patch.object(tradeos.httpx, "post", side_effect=self.reply))

    def reply(self, url, **kwargs):
        self.assertTrue(url.startswith(ISSUER + "/api/auth/selleros/"))
        self.assertFalse(kwargs["follow_redirects"])
        self.assertFalse(kwargs["trust_env"])
        if url.endswith("exchange"):
            self.assertEqual(tradeos.challenge(kwargs["json"]["verifier"]), self.challenge)
        return httpx.Response(200, json=self.identity, request=httpx.Request("POST", url))

    def start(self):
        r = self.client.get(BASE + "start?source=system")
        self.assertEqual(r.status_code, 303)
        self.assertTrue(r.headers["location"].startswith("https://system.trade.test/system/selleros/authorize?"))
        for field in ("Secure", "HttpOnly", "SameSite=lax"):
            self.assertIn(field, r.headers["set-cookie"])
        fields = parse_qs(urlsplit(r.headers["location"]).query)
        self.challenge = fields["challenge"][0]
        return dict(state=fields["state"][0], code=secrets.token_urlsafe(32))

    def finish(self):
        return self.client.post(BASE + "callback", json=self.start())

    def test_register_once_and_keep_grants(self):
        body = self.start()
        result = self.client.post(BASE + "callback", json=body)
        self.assertEqual(result.status_code, 200)
        self.assertIn("Secure", result.headers["set-cookie"])
        self.assertEqual(self.client.post(BASE + "callback", json=body).status_code, 400)
        user = users.list_users()[0]
        uid = user["id"]
        self.assertEqual((user["status"], user["role"], user["permissions"]), ("active", "user", []))
        token = self.client.cookies.get(settings.session_cookie_name)
        self.assertIsNone(security.verify_session(token, module="agents"))
        self.assertEqual(self.client.get("/api/auth/admin/users").status_code, 403)
        me = self.client.get("/api/auth/me").json()
        self.assertEqual(me["account_id"], str(uid))
        self.assertEqual((me["role"], me["username"]), ("user", self.identity["email"]))
        self.assertEqual(security.verify_session(token), f"tradeos:{uid}")
        with self.assertRaises(ValueError):
            users.reset_password(uid, "Example123!")
        with self.assertRaises(ValueError):
            users.verify_login(user["email"], "Example123!")
        users.set_permissions(uid, "", ["mail"])
        self.assertEqual(self.finish().status_code, 200)
        self.assertEqual(users.list_users()[0]["permissions"], ["mail"])
        self.assertEqual(len(users.list_users()), 1)
        users.set_status(uid, "suspended")
        self.assertEqual(self.client.get("/api/auth/me").status_code, 403)
        self.client.post("/api/auth/logout")
        self.assertEqual(self.finish().status_code, 403)
        users.delete_user(uid)
        self.assertEqual(self.finish().status_code, 403)
        self.assertEqual(users.list_users(), [])

    def test_existing_admin_or_email_never_bound(self):
        self.client.cookies.set(settings.session_cookie_name, security.issue_session("admin", "admin"))
        self.assertEqual(self.finish().status_code, 403)
        self.assertEqual(self.client.get("/api/auth/me").json()["role"], "admin")
        self.client.cookies.clear()
        self.identity["email"] = settings.admin_user.upper()
        self.assertEqual(self.finish().status_code, 403)
        self.identity["email"] = "old@example.test"
        users.create_user(self.identity["email"], "Example123!")
        self.assertEqual(self.finish().status_code, 403)
        self.assertEqual(users.list_users()[0]["status"], "pending")

    def test_state_origin_and_issuer(self):
        body = self.start()
        route = BASE + "callback"
        self.assertEqual(self.client.post(route, json=body, headers={"origin": ISSUER}).status_code, 403)
        self.assertEqual(self.client.post(route, json={**body, "state": secrets.token_urlsafe(32)}).status_code, 400)
        self.network.assert_not_called()
        self.identity["iss"] = "https://another.test"
        self.assertEqual(self.client.post(route, json=body).status_code, 401)
        self.assertEqual(users.list_users(), [])

    def test_revocation_and_outage(self):
        self.assertEqual(self.finish().status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 200)
        self.identity["active"] = False
        with patch.object(tradeos, "_verified", {}):
            self.assertEqual(self.client.get("/api/auth/me").status_code, 401)
            self.network.side_effect = httpx.ConnectError("offline")
            self.network.reset_mock()
            self.assertEqual(self.client.get("/api/auth/me").status_code, 503)
            self.network.assert_called_once()

    def test_reused_email_cannot_reuse_business_key(self):
        old = users.create_user(self.identity["email"], "Example123!")
        users.delete_user(old["id"])
        self.assertEqual(self.finish().status_code, 200)
        first = users.list_users()[0]
        self.assertNotEqual(users.identity_key(first), old["email"])
        self.client.post("/api/auth/logout")
        users.delete_user(first["id"])
        self.identity["sub"] = secrets.token_urlsafe(32)
        self.assertEqual(self.finish().status_code, 200)
        self.assertNotEqual(users.identity_key(first), users.identity_key(users.list_users()[0]))

    def test_disabled_and_registration(self):
        registration = {"email": "old@example.test", "password": "Example123!"}
        self.assertEqual(self.client.post("/api/auth/register", json=registration).status_code, 403)
        with patch.object(settings, "tradeos_enabled", False):
            self.assertEqual(self.client.get(BASE + "start").headers["location"], "/")
            self.assertEqual(self.client.post("/api/auth/register", json=registration).status_code, 200)
            self.assertEqual(users.list_users()[0]["status"], "pending")

    def test_admin_can_login_during_outage(self):
        from app.core import hub_settings

        self.assertEqual(self.finish().status_code, 200)
        self.network.side_effect = httpx.ConnectError("offline")
        password = secrets.token_urlsafe(16)
        with patch.object(hub_settings, "get", return_value=security.hash_password(password)):
            result = self.client.post(
                "/api/auth/login", json={"username": settings.admin_user, "password": password},
            )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").json()["role"], "admin")
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

    def test_socket_permission_rechecked(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from fastapi import WebSocketDisconnect
        from app.agents import ws

        self.assertEqual(self.finish().status_code, 200)
        uid = users.list_users()[0]["id"]
        socket = SimpleNamespace(
            cookies=self.client.cookies, state=SimpleNamespace(), close=AsyncMock(),
            receive_text=AsyncMock(return_value="ready"),
        )

        async def check():
            self.assertFalse(await ws._authed(socket))
            users.set_permissions(uid, "", ["agents"])
            self.assertFalse(await ws._authed(socket))  # 旧授权不能打开共享主机
            local = users.create_user("local@example.test", secrets.token_urlsafe(18))["id"]
            users.set_status(local, "active")
            users.set_permissions(local, "", ["agents"])
            socket.cookies = {settings.session_cookie_name: security.issue_session(local, "user")}
            self.assertTrue(await ws._authed(socket))
            self.assertEqual(await ws._receive(socket), "ready")
            users.set_permissions(local, "", [])
            socket.state.auth_deadline = 0
            with self.assertRaises(WebSocketDisconnect):
                await ws._receive(socket)
            socket.close.assert_awaited_once_with(code=1008)
        asyncio.run(check())

    def test_concurrent_signup(self):
        def provision(_):
            return users.tradeos_user(ISSUER, self.identity["sub"], self.identity["email"])["id"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(len(set(pool.map(provision, range(8)))), 1)
        self.assertEqual(len(users.list_users()), 1)


if __name__ == "__main__":
    unittest.main()
