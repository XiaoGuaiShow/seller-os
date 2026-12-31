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

from app.core import account_access, host_access, security, tradeos, users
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
            admin_user="reserved@example.test", host_admin="", cookie_domain="", allowed_origins=[SELLER],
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
        self.identity = {
            "iss": ISSUER, "aud": "selleros", "active": True, "sub": secrets.token_urlsafe(32),
            "sid": secrets.token_urlsafe(32), "email": "new@example.test", "role": "admin", "permissions": ["mail"],
        }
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
        return {"state": fields["state"][0], "code": secrets.token_urlsafe(32)}

    def finish(self):
        return self.client.post(BASE + "callback", json=self.start())

    def seed_legacy_user(self):
        with users._connect() as conn:
            return conn.execute(
                "INSERT INTO users(email,password_hash,created_at) VALUES(?,'legacy-unusable',1)",
                (self.identity["email"],),
            ).lastrowid

    def delete_fixture(self, uid):
        with users._connect() as conn:
            conn.execute("DELETE FROM users WHERE id=?", (uid,))

    def test_link_once_and_keep_grants(self):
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
        self.assertEqual(self.client.get("/api/auth/permissions").status_code, 403)
        me = self.client.get("/api/auth/me").json()
        self.assertEqual(me["account_id"], str(uid))
        self.assertEqual((me["role"], me["username"]), ("user", self.identity["email"]))
        self.assertEqual(security.verify_session(token), f"tradeos:{uid}")
        self.assertTrue(me["personal_workspace"])
        self.assertFalse(me["host_admin"])
        self.assertEqual(me["permissions"], list(account_access.MODULES))
        users.update_grants(uid, me["permissions"], ["mail"])
        self.assertEqual(self.finish().status_code, 200)
        self.assertEqual(users.list_users()[0]["permissions"], ["mail"])
        self.assertEqual(len(users.list_users()), 1)
        self.assertTrue(users.set_linked_access(ISSUER, self.identity["sub"], False))
        self.assertEqual(self.client.get("/api/auth/me").status_code, 403)
        self.client.post("/api/auth/logout")
        self.assertEqual(self.finish().status_code, 403)
        self.delete_fixture(uid)
        self.assertEqual(self.finish().status_code, 403)
        self.assertEqual(users.list_users(), [])

    def test_reserved_or_existing_email_never_bound(self):
        self.identity["email"] = settings.admin_user.upper()
        self.assertEqual(self.finish().status_code, 403)
        self.identity["email"] = "old@example.test"
        self.seed_legacy_user()
        self.assertEqual(self.finish().status_code, 403)
        self.assertEqual(users.list_users()[0]["status"], "pending")
        self.assertEqual(users.linked_users(), [])

    def test_logout_required_before_switching_issuer_subject(self):
        self.assertEqual(self.finish().status_code, 200)
        first = self.client.get("/api/auth/me").json()["account_id"]
        self.identity = {**self.identity, "sub": secrets.token_urlsafe(32), "email": "second@example.test"}
        self.assertEqual(self.finish().status_code, 403)
        self.assertEqual(len(users.list_users()), 1)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)
        self.assertEqual(self.finish().status_code, 200)
        self.assertNotEqual(self.client.get("/api/auth/me").json()["account_id"], first)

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
        self.delete_fixture(self.seed_legacy_user())
        self.assertEqual(self.finish().status_code, 200)
        first = users.list_users()[0]
        self.assertNotEqual(users.identity_key(first), self.identity["email"])
        self.client.post("/api/auth/logout")
        self.delete_fixture(first["id"])
        self.identity["sub"] = secrets.token_urlsafe(32)
        self.assertEqual(self.finish().status_code, 200)
        self.assertNotEqual(users.identity_key(first), users.identity_key(users.list_users()[0]))

    def test_leave_workspace_uses_configured_home_without_authorization(self):
        result = self.client.get(BASE + "home", params={"next": "https://other.test/"})
        self.assertEqual(result.status_code, 303)
        self.assertEqual(result.headers["location"], ISSUER + "/")
        self.assertNotIn("set-cookie", result.headers)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.headers["referrer-policy"], "no-referrer")
        wrong_host = self.client.get(BASE + "home", headers={"host": "other.test"})
        self.assertEqual(wrong_host.headers["location"], "/login?tradeos=unavailable")
        self.network.assert_not_called()

    def test_sso_only_even_when_unconfigured_or_wrong_host(self):
        available = self.client.get(BASE + "status").json()
        self.assertEqual(available, {"enabled": True, "available": True})
        wrong_host = self.client.get(BASE + "status", headers={"host": "other.test"})
        self.assertEqual(wrong_host.json(), {"enabled": True, "available": False})
        with patch.object(settings, "tradeos_enabled", False):
            self.assertEqual(self.client.get(BASE + "status").json(), {"enabled": True, "available": False})
            self.assertEqual(self.client.get(BASE + "start").headers["location"], "/login?tradeos=unavailable")
            self.assertEqual(self.client.get(BASE + "home").headers["location"], "/login?tradeos=unavailable")
            for path in ("login", "register", "change-password", "admin/users/1/reset-password"):
                self.assertEqual(self.client.post("/api/auth/" + path).status_code, 404)
            self.assertEqual(self.client.get("/api/auth/admin/users").status_code, 404)
            self.assertEqual(users.list_users(), [])
            self.network.assert_not_called()

    def test_host_admin_outage_has_no_local_fallback(self):
        self.assertEqual(self.finish().status_code, 200)
        uid = users.list_users()[0]["id"]
        pin = host_access.binding(uid, ISSUER, self.identity["sub"])
        with patch.object(settings, "host_admin", pin), patch.object(tradeos, "_verified", {}):
            self.network.side_effect = httpx.ConnectError("offline")
            self.assertEqual(self.client.get("/api/auth/me").status_code, 503)
            self.assertEqual(self.client.post("/api/auth/login").status_code, 404)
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
            with users._connect() as conn:
                conn.execute("""UPDATE users SET permissions='["agents"]' WHERE id=?""", (uid,))
            self.assertFalse(await ws._authed(socket))  # Old grants cannot unlock the host.
            invalid = host_access.binding(uid, ISSUER, secrets.token_urlsafe(32))
            with patch.object(settings, "host_admin", invalid):
                self.assertFalse(await ws._authed(socket))
            pin = host_access.binding(uid, ISSUER, self.identity["sub"])
            with patch.object(settings, "host_admin", pin):
                self.assertTrue(await ws._authed(socket))
                self.assertEqual(await ws._receive(socket), "ready")
                principal = security._resolve_session_principal(socket.cookies.get(settings.session_cookie_name))
                self.assertTrue(principal["host_admin"])
                self.assertEqual(principal["role"], "user")
                self.assertEqual(principal["email"], f"tradeos:{uid}")
            socket.state.auth_deadline = 0
            with self.assertRaises(WebSocketDisconnect):
                await ws._receive(socket)
            socket.close.assert_awaited_once_with(code=1008)
        asyncio.run(check())

    def test_concurrent_link(self):
        def provision(_):
            return users.tradeos_user(ISSUER, self.identity["sub"], self.identity["email"])["id"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(len(set(pool.map(provision, range(8)))), 1)
        self.assertEqual(len(users.list_users()), 1)


if __name__ == "__main__":
    unittest.main()
