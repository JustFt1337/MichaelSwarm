import base64
import hashlib
import re
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer
from unittest.mock import patch

from account_link import ATTEMPT_SECONDS, BEGIN_INTERVAL, AccountLinks
from roblox_login import login_app


KEY = bytes(range(32))
REDIRECT = "https://bot.example/roblox/callback"


def query(url):
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


class LinkTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(folder) / "data" / "links.sqlite3"
        self.now = 0
        self.links = AccountLinks(self.db, "test-app", REDIRECT, key=KEY, clock=lambda: self.now)

    def stage(self, telegram_id, roblox_id):
        self.now += BEGIN_INTERVAL
        params = query(self.links.begin(telegram_id))
        attempt = self.links.take_state(params["state"])
        self.assertIsNotNone(attempt)
        self.assertIsNone(self.links.take_state(params["state"]))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(attempt.verifier.encode()).digest())
        self.assertEqual(params["code_challenge"], challenge.decode().rstrip("="))
        self.assertEqual(params["code_challenge_method"], "S256")
        return self.links.stage_confirmation(params["state"], roblox_id)

    def test_only_initiating_telegram_can_confirm_and_binding_persists(self):
        ticket = self.stage(7, "919191000012345678")
        self.assertIsNone(self.links.linked_roblox(7))
        self.assertEqual(self.links.confirm(ticket, 8), ("invalid", None))
        self.assertEqual(self.links.confirm(ticket, 7), ("linked", "919191000012345678"))
        self.assertEqual(self.links.confirm(ticket, 7), ("invalid", None))
        self.assertEqual(AccountLinks(self.db, "test-app", REDIRECT, key=KEY).linked_roblox(7), "919191000012345678")

    def test_conflicts_do_not_overwrite_either_account(self):
        self.assertEqual(self.links.confirm(self.stage(7, "42"), 7), ("linked", "42"))
        self.assertEqual(self.links.confirm(self.stage(8, "42"), 8), ("conflict", None))
        self.assertEqual(self.links.confirm(self.stage(7, "43"), 7), ("conflict", None))
        self.assertEqual(self.links.linked_roblox(7), "42")
        self.assertIsNone(self.links.linked_roblox(8))

    def test_attempts_expire_and_are_replaced(self):
        first = query(self.links.begin(7))["state"]
        self.assertIsNone(self.links.begin(7))
        self.now += BEGIN_INTERVAL
        second = query(self.links.begin(7))["state"]
        self.assertIsNone(self.links.take_state(first))
        self.assertIsNotNone(self.links.take_state(second))
        self.now += BEGIN_INTERVAL
        self.links.begin(7)
        self.assertIsNone(self.links.stage_confirmation(second, "42"))
        ticket = self.stage(7, "42")
        self.now += ATTEMPT_SECONDS
        self.assertEqual(self.links.confirm(ticket, 7), ("invalid", None))

    def test_invalid_roblox_subject_never_gets_a_ticket(self):
        self.assertIsNone(self.stage(7, "not-a-roblox-id"))
        self.assertIsNone(self.links.linked_roblox(7))


class CallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_callback_exchanges_code_and_requires_telegram_confirmation(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        links = AccountLinks(Path(folder) / "db.sqlite3", "test-app", REDIRECT, key=KEY)
        params = query(links.begin(7))
        calls = []

        async def token(request):
            calls.append("token")
            data = await request.post()
            self.assertEqual(data["client_id"], "test-app")
            self.assertEqual(data["client_secret"], "test-secret")
            self.assertEqual(data["code"], "mock-code")
            self.assertEqual(data["redirect_uri"], REDIRECT)
            self.assertEqual(data["grant_type"], "authorization_code")
            self.assertEqual(data["code_verifier"], links.attempts[params["state"]].verifier)
            return web.json_response({"access_token": "mock-token"})

        async def userinfo(request):
            calls.append("userinfo")
            self.assertEqual(request.headers["Authorization"], "Bearer mock-token")
            return web.json_response({"sub": "42"})

        upstream_app = web.Application()
        upstream_app.router.add_post("/token", token)
        upstream_app.router.add_get("/userinfo", userinfo)
        async with TestServer(upstream_app) as upstream, ClientSession() as session:
            with patch("roblox_login.OAUTH_BASE", str(upstream.make_url("/")).rstrip("/")):
                async with TestClient(TestServer(login_app(links, "test-secret", session, "test_bot"))) as client:
                    response = await client.get("/roblox/callback?state=unknown&code=mock-code")
                    self.assertEqual(response.status, 400)
                    self.assertEqual(calls, [])
                    callback = {"state": params["state"], "code": "mock-code"}
                    response = await client.get("/roblox/callback", params=callback)
                    self.assertEqual(response.status, 200)
                    body = await response.text()
                    self.assertNotIn("mock-code", body)
                    self.assertNotIn("mock-token", body)
                    self.assertEqual(response.headers["Cache-Control"], "no-store")
                    ticket = re.search(r"https://t.me/test_bot\?start=link_([\w-]+)", body)[1]
                    self.assertIsNone(links.linked_roblox(7))
                    self.assertEqual(links.confirm(ticket, 7), ("linked", "42"))
                    response = await client.get("/roblox/callback", params=callback)
                    self.assertEqual(response.status, 400)
                    self.assertEqual(calls, ["token", "userinfo"])


class IdentityTokenTests(unittest.IsolatedAsyncioTestCase):
    async def test_signed_identity_requires_audience_nonce_and_matching_subject(self):
        import json
        import time
        import jwt
        from cryptography.hazmat.primitives.asymmetric import ec
        from roblox_login import ISSUER, OAuthError, Provider
        from unittest.mock import AsyncMock

        folder = self.enterContext(tempfile.TemporaryDirectory())
        links = AccountLinks(Path(folder) / "db.sqlite3", "test-app", REDIRECT, key=KEY)
        params = query(links.begin(7))
        attempt = links.take_state(params["state"])
        private = ec.generate_private_key(ec.SECP256R1())
        public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private.public_key()))
        public["kid"] = "test-key"
        now = int(time.time())
        claims = {"sub": "42", "iss": ISSUER, "aud": "test-app", "iat": now, "exp": now + 60, "nonce": attempt.nonce}

        def token(values):
            return {"access_token": "stub", "id_token": jwt.encode(values, private, algorithm="ES256", headers={"kid": "test-key"})}

        async with ClientSession() as session:
            provider = Provider(session, links, "mock-secret")
            provider.request = AsyncMock(side_effect=[token(claims), {"keys": [public]}, {"sub": "42"}])
            self.assertEqual(await provider.identify("mock-code", attempt), "42")
            provider.request = AsyncMock(side_effect=[token(claims), {"sub": "43"}])
            with self.assertRaises(OAuthError):
                await provider.identify("mock-code", attempt)
            provider.request = AsyncMock(return_value=token(dict(claims, nonce="wrong")))
            with self.assertRaises(OAuthError):
                await provider.identify("mock-code", attempt)
            provider.request = AsyncMock(return_value=token(dict(claims, aud="wrong")))
            with self.assertRaises(jwt.InvalidAudienceError):
                await provider.identify("mock-code", attempt)
