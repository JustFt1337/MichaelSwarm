import hashlib
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError
from aiogram.methods import SendDocument
from aiohttp.test_utils import TestClient, TestServer

from kk_service import KKService
from kk_store import (KEY_RE, REDACTED, REPORT_SCHEMA, KKError, KKStore, MAX_DELIVERY_ATTEMPTS,
                      prepare_report)
from kk_ui import KKUI
from kk_web import KKLimiter, add_kk_routes, kk_app
from roblox_login import health_app
from storage import StorageError

KEY = b"k" * 32


class FakeLinks:
    def __init__(self):
        self.values = {}

    def linked_roblox(self, telegram_id, *, touch=False):
        return self.values.get(int(telegram_id))


def make_report(report_id="A" * 20, *, value="diagnostic data"):
    return {"schema": REPORT_SCHEMA, "report_id": report_id,
            "diagnostics": {"ok": True, "value": value}}


class FakeBot:
    def __init__(self, effects=None):
        self.effects = list(effects or [])
        self.calls = []

    async def send_document(self, **kwargs):
        self.calls.append(kwargs)
        effect = self.effects.pop(0) if self.effects else None
        if isinstance(effect, BaseException):
            raise effect
        return True


class KKStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "kk.sqlite3"
        self.now = [1800000000.0]
        self.links = FakeLinks()
        self.store = self.make_store()
        self.service = KKService(self.store, self.links, now=lambda: self.now[0])

    def make_store(self):
        return KKStore(self.path, key=KEY, clock=lambda: self.now[0])

    def linked_key(self, telegram_id=7, roblox_id="42", days=30):
        self.links.values[int(telegram_id)] = str(roblox_id)
        self.store.grant_license(str(roblox_id), days, actor=999)
        raw, _item = self.service.issue_key(int(telegram_id))
        return raw

    def test_license_lifecycle_is_independent_of_michael_swarm_pass(self):
        self.assertEqual(self.store.license_info("42")["status"], "missing")
        granted = self.store.grant_license("42", 30, actor=999)
        self.assertEqual(granted["state"], 0)
        self.assertEqual(self.store.license_info("42")["status"], "active")
        self.assertTrue(self.store.license_info("42")["active"])
        self.now[0] += 30 * 86400
        expired = self.store.license_info("42")
        self.assertEqual((expired["status"], expired["active"]), ("expired", False))
        self.store.grant_license("42", 5)
        self.assertTrue(self.store.revoke_license("42", actor=999))
        self.assertEqual(self.store.license_info("42")["status"], "revoked")
        self.assertFalse(self.store.license_info("42")["active"])
        self.assertFalse(self.store.revoke_license("999"))
        with self.assertRaises(KKError):
            self.store.grant_license("42", 0)
        with self.assertRaises(KKError):
            self.store.grant_license("42", 3651)

    def test_key_is_hashed_reissued_and_revoked(self):
        raw = self.linked_key()
        self.assertTrue(raw.startswith("kk_"))
        self.assertTrue(KEY_RE.fullmatch(raw))
        digest = hashlib.sha256(raw.encode()).hexdigest()
        self.assertEqual(self.store.find_key(raw)["id"], "key:" + digest)
        self.assertNotIn(raw.encode(), self.path.read_bytes())
        self.assertEqual(len(self.store.find_key(raw)["fingerprint"]), 10)
        old = self.store.find_key(raw)
        replacement, _ = self.service.issue_key(7)
        self.assertNotEqual(raw, replacement)
        self.assertIsNone(self.store.find_key(raw))
        self.assertEqual(self.store.find_key(replacement)["id"], "key:" +
                         hashlib.sha256(replacement.encode()).hexdigest())
        self.assertEqual(self.store.find_key(replacement)["revoked_at"], None)
        self.assertTrue(self.service.revoke_key(replacement))
        self.assertIsNone(self.store.find_key(replacement))
        self.assertFalse(self.service.revoke_key(replacement))

    def test_key_issue_requires_current_link_and_active_license(self):
        with self.assertRaises(KKError) as missing_link:
            self.service.issue_key(7)
        self.assertEqual(missing_link.exception.code, "not_linked")
        self.links.values[7] = "42"
        with self.assertRaises(KKError) as missing_license:
            self.service.issue_key(7)
        self.assertEqual(missing_license.exception.code, "no_license")
        self.store.grant_license("42", 30)
        self.now[0] += 30 * 86400
        with self.assertRaises(KKError) as expired:
            self.service.issue_key(7)
        self.assertEqual(expired.exception.code, "no_license")
        self.store.grant_license("42", 1)
        raw, _ = self.service.issue_key(7)
        self.assertIsNotNone(self.service.authenticate(raw))

    def test_expired_license_and_relink_block_reports_but_me_stays_accessible(self):
        raw = self.linked_key(days=1)
        key = self.service.authenticate(raw)
        self.service.submit_report(key, make_report())
        self.now[0] += 2 * 86400
        key = self.service.authenticate(raw)
        self.assertIsNotNone(key)  # The key remains valid for /me.
        payload = self.service.me(key)
        self.assertFalse(payload["account"]["license"]["active"])
        self.assertTrue(payload["account"]["telegram_linked"])
        self.assertFalse(self.service.key_access(key))
        with self.assertRaises(KKError) as denied:
            self.service.submit_report(key, make_report("B" * 20))
        self.assertEqual(denied.exception.code, "forbidden")
        self.store.grant_license("42", 30)
        self.links.values[7] = "43"
        payload = self.service.me(key)
        self.assertTrue(payload["account"]["license"]["active"])
        self.assertFalse(payload["account"]["telegram_linked"])
        self.assertFalse(self.service.key_access(key))
        with self.assertRaises(KKError):
            self.service.submit_report(key, make_report("C" * 20))
        self.store.grant_license("43", 30)
        linked_to_other = self.service.issue_key(7)
        self.assertIsNotNone(self.service.authenticate(linked_to_other[0]))
        self.assertIsNone(self.service.authenticate(raw))

    def test_reports_are_encrypted_deduplicated_and_owner_scoped(self):
        raw1 = self.linked_key(7, "42")
        raw2 = self.linked_key(8, "43")
        key1, key2 = self.service.authenticate(raw1), self.service.authenticate(raw2)
        report = make_report(value="marker-must-not-be-on-disk")
        self.assertEqual(self.service.submit_report(key1, report), ("A" * 20, "accepted"))
        self.assertEqual(self.service.submit_report(key1, report), ("A" * 20, "duplicate"))
        with self.assertRaises(KKError) as conflict:
            self.service.submit_report(key1, make_report(value="different"))
        self.assertEqual(conflict.exception.code, "conflict")
        self.assertEqual(self.store.report_counts(7), {"pending": 1, "delivered": 0, "failed": 0})
        self.assertEqual(self.store.report_counts(8), {"pending": 0, "delivered": 0, "failed": 0})
        self.assertNotIn(b"marker-must-not-be-on-disk", self.path.read_bytes())
        # The same report_id is independent for another owner.
        self.assertEqual(self.service.submit_report(key2, make_report()), ("A" * 20, "accepted"))
        self.assertEqual(self.store.report_counts(8)["pending"], 1)
        self.assertEqual(self.store.report_counts(7)["pending"], 1)

    def test_sanitizer_redacts_sensitive_fields_recursively(self):
        report = make_report()
        report.update({
            "token": "secret-token",
            "accessToken": "camel-token",
            "client_secret": "client-secret",
            "password": "secret-password",
            "session": {"id": "session-metadata", "job_id": "job-1"},
            "headers": {"Authorization": "Bearer abc", "Cookie": "session=1",
                        "X-Api-Key": "key", "webhook_url": "https://hook"},
            "nested": [{"refresh_token": "refresh-value", "safe": "keep"}],
            "components": {"tracked_tables": {
                "tokens": 12, "tokenlink": ">=10",
                "dupedtokens": "secret-duped-value",
            }},
        })
        report_id, cleaned = prepare_report(report)
        self.assertEqual(report_id, "A" * 20)
        self.assertEqual(cleaned["token"], REDACTED)
        self.assertEqual(cleaned["accessToken"], REDACTED)
        self.assertEqual(cleaned["client_secret"], REDACTED)
        self.assertEqual(cleaned["headers"]["Authorization"], REDACTED)
        self.assertEqual(cleaned["headers"]["Cookie"], REDACTED)
        self.assertEqual(cleaned["headers"]["X-Api-Key"], REDACTED)
        self.assertEqual(cleaned["nested"][0]["refresh_token"], REDACTED)
        self.assertEqual(cleaned["nested"][0]["safe"], "keep")
        self.assertEqual(cleaned["components"]["tracked_tables"]["tokens"], 12)
        self.assertEqual(cleaned["components"]["tracked_tables"]["tokenlink"], ">=10")
        self.assertEqual(cleaned["components"]["tracked_tables"]["dupedtokens"], REDACTED)
        self.assertEqual(cleaned["session"], {"id": "session-metadata", "job_id": "job-1"})
        serialized = json.dumps(cleaned)
        for marker in ("secret-token", "camel-token", "client-secret", "secret-password",
                       "Bearer abc", "session=1", "https://hook", "refresh-value",
                       "secret-duped-value"):
            self.assertNotIn(marker, serialized)
        with self.assertRaises(KKError):
            prepare_report({"schema": "wrong", "report_id": "A" * 20})
        with self.assertRaises(KKError):
            prepare_report({"schema": REPORT_SCHEMA, "report_id": "short"})

    def test_karta_report_envelope_keeps_session_and_timeline(self):
        report_id_value = "crash-" + "C" * 32
        report = {
            "schema": REPORT_SCHEMA,
            "report_id": report_id_value,
            "kind": "disconnect",
            "session": {"id": "session-1", "job_id": "job-1", "user_id": "42"},
            "incident": {"message": "Lost connection", "error_code": "277"},
            "timeline": [{"seq": 1, "kind": "sample", "data": {"fps": 60}}],
            "movement": {
                "current": {"humanoid_walkspeed": 45, "source": "manual_input", "stop": True},
                "history": [{"humanoid_walkspeed": 45, "physical_speed": 30}],
            },
            "background": {
                "current": {"stop": True, "thread_names": ["walkspeed"],
                            "flags": {"walkspeed_thread": True}},
                "settings_history": [{"changes": [{"field": "vars.walkspeed",
                                                    "old": 45, "new": 30}]}],
            },
            "components": {
                "tracked_tables": {"tokens": 12, "tokenlink": 3, "dupedtokens": 4},
            },
            "diagnostics": {
                "build": "2.0.0-diag.phase2", "base_revision": "4cbab85",
                "schema_revision": 2,
                "overhead": {"collect": {"count": 2, "total_ms": 0.4}},
            },
            "hypotheses": {
                "note": "not conclusions",
                "character_movement": {"assessment": "not_determined"},
                "unestablished_server_cause": {"observable": False},
            },
            "delivery": {"key_saved": True, "queued": True},
            "configuration": {
                "diagnostics": {"key_saved": True},
                "vars": {"walkspeed": 45, "walkdynamic": False},
            },
        }
        report_id, cleaned = prepare_report(report)
        self.assertEqual(report_id, report_id_value)
        self.assertEqual(cleaned["session"]["job_id"], "job-1")
        self.assertEqual(cleaned["timeline"][0]["data"]["fps"], 60)
        self.assertEqual(cleaned["movement"]["current"]["humanoid_walkspeed"], 45)
        self.assertEqual(cleaned["background"]["current"]["thread_names"], ["walkspeed"])
        self.assertEqual(cleaned["components"]["tracked_tables"]["tokens"], 12)
        self.assertEqual(cleaned["components"]["tracked_tables"]["tokenlink"], 3)
        self.assertEqual(cleaned["components"]["tracked_tables"]["dupedtokens"], 4)
        self.assertEqual(cleaned["diagnostics"]["schema_revision"], 2)
        self.assertEqual(cleaned["hypotheses"]["character_movement"]["assessment"],
                         "not_determined")
        self.assertFalse(cleaned["hypotheses"]["unestablished_server_cause"]["observable"])
        self.assertTrue(cleaned["delivery"]["key_saved"])
        self.assertTrue(cleaned["configuration"]["diagnostics"]["key_saved"])

    def test_wrong_key_and_restart_preserve_records(self):
        raw = self.linked_key()
        self.service.submit_report(self.service.authenticate(raw), make_report())
        reopened = self.make_store()
        self.assertEqual(reopened.report_counts(7)["pending"], 1)
        self.assertIsNotNone(reopened.find_key(raw))
        with self.assertRaises(StorageError):
            KKStore(self.path, key=b"z" * 32, clock=lambda: self.now[0])

    def test_delete_user_and_prune(self):
        raw = self.linked_key()
        self.service.submit_report(self.service.authenticate(raw), make_report())
        self.assertEqual(self.store.user_summary(7), {"keys": 1, "reports": 1})
        self.store.delete_user(7)
        self.assertIsNone(self.store.find_key(raw))
        self.assertEqual(self.store.user_summary(7), {"keys": 0, "reports": 0})
        self.links.values[7] = "42"
        raw = self.linked_key(days=30)
        self.service.submit_report(self.service.authenticate(raw), make_report("D" * 20))
        self.now[0] += 31 * 86400
        self.store.prune()
        self.assertEqual(self.store.user_summary(7)["reports"], 0)
        self.assertEqual(self.store.license_info("42")["status"], "expired")


class KKDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "kk.sqlite3"
        self.now = [1800000000.0]
        self.links = FakeLinks()
        self.store = KKStore(self.path, key=KEY, clock=lambda: self.now[0])
        self.service = KKService(self.store, self.links, now=lambda: self.now[0])
        self.links.values[7] = "42"
        self.store.grant_license("42", 30)
        self.raw, _ = self.service.issue_key(7)
        self.key = self.service.authenticate(self.raw)

    def submit(self, report_id="A" * 20):
        self.service.submit_report(self.key, make_report(report_id))

    async def test_document_is_sanitized_and_success_persists(self):
        report = make_report()
        report["token"] = "not-for-telegram"
        self.service.submit_report(self.key, report)
        bot = FakeBot()
        self.assertEqual(await self.service.deliver_due(bot), 1)
        self.assertEqual(len(bot.calls), 1)
        call = bot.calls[0]
        self.assertEqual(call["chat_id"], 7)
        self.assertIn("Konturnaya Karta", call["caption"])
        document = call["document"]
        self.assertTrue(document.filename.endswith(".json"))
        delivered = json.loads(document.data)
        self.assertEqual(delivered["token"], REDACTED)
        self.assertNotIn(b"not-for-telegram", document.data)
        self.assertEqual(self.store.report_counts(7),
                         {"pending": 0, "delivered": 1, "failed": 0})
        reopened = KKStore(self.path, key=KEY, clock=lambda: self.now[0])
        self.assertEqual(reopened.report_counts(7)["delivered"], 1)
        reopened_service = KKService(reopened, self.links, now=lambda: self.now[0])
        self.assertEqual(await reopened_service.deliver_due(FakeBot()), 0)

    async def test_temporary_telegram_error_retries_with_backoff_after_restart(self):
        self.submit()
        method = SendDocument(chat_id=7, document="stub")
        bot = FakeBot([TelegramNetworkError(method, "synthetic network detail")])
        self.assertEqual(await self.service.deliver_due(bot), 0)
        self.assertEqual(len(bot.calls), 1)
        self.assertEqual(self.store.report_counts(7)["pending"], 1)
        reopened = KKStore(self.path, key=KEY, clock=lambda: self.now[0])
        service = KKService(reopened, self.links, now=lambda: self.now[0])
        self.assertEqual(reopened.due_reports(10), [])
        with reopened.connect() as db:
            row = db.execute("SELECT * FROM records WHERE kind='report'").fetchone()
        persisted = reopened._read(row)
        self.assertEqual(persisted["attempts"], 1)
        self.assertGreater(persisted["next_at"], self.now[0])
        # Too early: no retry. After the persisted backoff: one retry succeeds.
        self.assertEqual(await service.deliver_due(bot), 0)
        self.assertEqual(len(bot.calls), 1)
        self.now[0] = persisted["next_at"] + 1
        self.assertEqual(await service.deliver_due(bot), 1)
        self.assertEqual(len(bot.calls), 2)
        self.assertEqual(reopened.report_counts(7)["delivered"], 1)

    async def test_report_survives_key_rotation_and_telegram_outage(self):
        self.submit()
        method = SendDocument(chat_id=7, document="stub")
        bot = FakeBot([TelegramNetworkError(method, "synthetic network detail")])
        self.assertEqual(await self.service.deliver_due(bot), 0)
        self.assertEqual(self.store.report_counts(7)["pending"], 1)
        self.assertEqual(self.store.report_counts(7)["delivered"], 0)

        replacement, _ = self.service.issue_key(7)
        self.assertIsNone(self.service.authenticate(self.raw))
        self.assertIsNotNone(self.service.authenticate(replacement))
        self.assertEqual(self.store.report_counts(7)["pending"], 1)

        self.now[0] += 3600
        self.assertEqual(await self.service.deliver_due(bot), 1)
        self.assertEqual(self.store.report_counts(7)["delivered"], 1)
        self.assertEqual(len(bot.calls), 2)

    async def test_blocked_bot_fails_after_bounded_attempts(self):
        self.submit()
        method = SendDocument(chat_id=7, document="stub")
        bot = FakeBot([TelegramForbiddenError(method, "synthetic blocked")]
                      * MAX_DELIVERY_ATTEMPTS)
        for _ in range(MAX_DELIVERY_ATTEMPTS):
            await self.service.deliver_due(bot)
            self.now[0] += 3600
        self.assertEqual(len(bot.calls), MAX_DELIVERY_ATTEMPTS)
        self.assertEqual(self.store.report_counts(7),
                         {"pending": 0, "delivered": 0, "failed": 1})
        self.now[0] += 365 * 86400
        self.assertEqual(await self.service.deliver_due(bot), 0)
        self.assertEqual(len(bot.calls), MAX_DELIVERY_ATTEMPTS)


class KKHttpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "kk.sqlite3"
        self.now = [1800000000.0]
        self.links = FakeLinks()
        self.store = KKStore(self.path, key=KEY, clock=lambda: self.now[0])
        self.service = KKService(self.store, self.links, now=lambda: self.now[0])
        self.limiter = KKLimiter(key_limit=100, unauth_limit=100, clock=lambda: self.now[0])
        self.app = kk_app(self.service, limiter=self.limiter)

    def make_key(self, telegram_id=7, roblox_id="42", days=30):
        self.links.values[int(telegram_id)] = str(roblox_id)
        self.store.grant_license(str(roblox_id), days)
        raw, _ = self.service.issue_key(int(telegram_id))
        return raw

    @staticmethod
    def auth(raw):
        return {"Authorization": "Bearer " + raw}

    async def test_me_auth_shape_and_unlink(self):
        raw = self.make_key()
        async with TestClient(TestServer(self.app)) as client:
            response = await client.get("/kk/me")
            self.assertEqual(response.status, 401)
            response = await client.get("/kk/me", headers=self.auth("kk_" + "A" * 43))
            self.assertEqual(response.status, 401)
            response = await client.get("/kk/me", headers=self.auth(raw))
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertTrue(response.headers["Content-Type"].startswith("application/json"))
            body = await response.json()
            self.assertEqual(body, {
                "ok": True,
                "account": {
                    "roblox_id": "42",
                    "telegram_linked": True,
                    "license": {"active": True, "expires_at": body["account"]["license"]["expires_at"]},
                    "api_key": {"active": True,
                                "fingerprint": self.service.authenticate(raw)["fingerprint"]},
                    "reports": {"pending": 0, "delivered": 0},
                },
            })
            self.assertTrue(body["account"]["license"]["expires_at"].endswith("Z"))
            response = await client.post("/kk/unlink", headers=self.auth(raw))
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.json(), {"ok": True, "revoked": True})
            self.assertEqual((await client.get("/kk/me", headers=self.auth(raw))).status, 401)
            self.assertEqual((await client.post("/kk/unlink", headers=self.auth(raw))).status, 401)
            self.assertEqual((await client.get("/kk/me")).status, 401)

    async def test_me_reports_expired_license_and_changed_binding(self):
        raw = self.make_key(days=1)
        async with TestClient(TestServer(self.app)) as client:
            self.now[0] += 2 * 86400
            response = await client.get("/kk/me", headers=self.auth(raw))
            self.assertEqual(response.status, 200)
            body = await response.json()
            self.assertFalse(body["account"]["license"]["active"])
            self.assertTrue(body["account"]["telegram_linked"])
            response = await client.post("/kk/reports", headers=self.auth(raw),
                                         json=make_report())
            self.assertEqual(response.status, 403)
            self.store.grant_license("42", 30)
            self.links.values[7] = "43"
            response = await client.get("/kk/me", headers=self.auth(raw))
            self.assertEqual(response.status, 200)
            body = await response.json()
            self.assertTrue(body["account"]["license"]["active"])
            self.assertFalse(body["account"]["telegram_linked"])
            self.assertEqual((await client.post("/kk/reports", headers=self.auth(raw),
                                                json=make_report())).status, 403)
            self.store.grant_license("43", 30)
            response = await client.get("/kk/me", headers=self.auth(raw))
            self.assertFalse((await response.json())["account"]["telegram_linked"])

    async def test_reports_contract_dedup_conflict_and_errors(self):
        raw = self.make_key()
        async with TestClient(TestServer(self.app)) as client:
            response = await client.post("/kk/reports", headers=self.auth(raw), json=make_report())
            self.assertEqual(response.status, 202)
            self.assertEqual(await response.json(),
                             {"ok": True, "report_id": "A" * 20, "status": "accepted"})
            response = await client.post("/kk/reports", headers=self.auth(raw), json=make_report())
            self.assertEqual(response.status, 202)
            self.assertEqual(self.store.report_counts(7)["pending"], 1)
            response = await client.post("/kk/reports", headers=self.auth(raw),
                                         json=make_report(value="changed"))
            self.assertEqual(response.status, 409)
            self.assertEqual((await client.post(
                "/kk/reports", headers={**self.auth(raw), "Content-Type": "application/json"},
                data="not json")).status, 400)
            self.assertEqual((await client.post("/kk/reports", headers=self.auth(raw),
                                                json={"schema": "wrong", "report_id": "A" * 20})).status, 400)
            self.assertEqual((await client.post("/kk/reports", headers=self.auth(raw),
                                                json={"schema": REPORT_SCHEMA, "report_id": "x"})).status, 400)
            self.assertEqual((await client.post("/kk/reports", headers=self.auth(raw),
                                                json=[])).status, 400)
            self.assertEqual((await client.post(
                "/kk/reports", headers={**self.auth(raw), "Content-Type": "text/plain"},
                data=json.dumps(make_report()))).status, 415)
            leak = make_report("B" * 20)
            leak["debug"] = raw
            self.assertEqual((await client.post("/kk/reports", headers=self.auth(raw),
                                                json=leak)).status, 400)
            self.assertEqual((await client.post("/kk/reports", json=make_report())).status, 401)

    async def test_report_size_limit(self):
        raw = self.make_key()
        huge = make_report("C" * 20)
        huge["padding"] = "x" * (2 * 1024 * 1024)
        async with TestClient(TestServer(self.app)) as client:
            response = await client.post("/kk/reports",
                                         headers={**self.auth(raw),
                                                  "Content-Type": "application/json"},
                                         data=io.BytesIO(json.dumps(huge).encode()))
            self.assertEqual(response.status, 413)
        self.assertEqual(self.store.report_counts(7)["pending"], 0)

    async def test_no_license_is_403_and_sanitized_report_is_queued(self):
        raw = self.make_key()
        self.store.revoke_license("42")
        async with TestClient(TestServer(self.app)) as client:
            response = await client.get("/kk/me", headers=self.auth(raw))
            self.assertEqual(response.status, 200)
            body = await response.json()
            self.assertFalse(body["account"]["license"]["active"])
            self.assertEqual((await client.post("/kk/reports", headers=self.auth(raw),
                                                json=make_report())).status, 403)
        self.store.grant_license("42", 30)
        async with TestClient(TestServer(self.app)) as client:
            payload = make_report("D" * 20)
            payload["secret"] = "do-not-store"
            response = await client.post("/kk/reports", headers=self.auth(raw), json=payload)
            self.assertEqual(response.status, 202)
        due = self.store.due_reports(10)
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["content"]["secret"], REDACTED)
        self.assertNotIn("do-not-store", json.dumps(due[0]["content"]))

    async def test_rate_limits_by_key_and_unauthenticated_client(self):
        raw = self.make_key()
        client_app = kk_app(self.service, limiter=KKLimiter(
            key_limit=2, unauth_limit=2, clock=lambda: self.now[0]))
        async with TestClient(TestServer(client_app)) as client:
            for _ in range(2):
                self.assertEqual((await client.get("/kk/me", headers=self.auth(raw))).status, 200)
            limited = await client.get("/kk/me", headers=self.auth(raw))
            self.assertEqual(limited.status, 429)
            self.assertEqual(limited.headers["Cache-Control"], "no-store")
            for _ in range(2):
                self.assertEqual((await client.get("/kk/me")).status, 401)
            self.assertEqual((await client.get("/kk/me")).status, 429)
            self.now[0] += 61
            self.assertEqual((await client.get("/kk/me", headers=self.auth(raw))).status, 200)

    async def test_owner_isolation_and_unknown_routes(self):
        raw1 = self.make_key(7, "42")
        raw2 = self.make_key(8, "43")
        async with TestClient(TestServer(self.app)) as client:
            await client.post("/kk/reports", headers=self.auth(raw1), json=make_report())
            first = await (await client.get("/kk/me", headers=self.auth(raw1))).json()
            second = await (await client.get("/kk/me", headers=self.auth(raw2))).json()
            self.assertEqual(first["account"]["reports"], {"pending": 1, "delivered": 0})
            self.assertEqual(second["account"]["reports"], {"pending": 0, "delivered": 0})
            self.assertEqual((await client.get("/kk/nope")).status, 404)
            self.assertEqual((await client.post("/kk/me")).status, 405)

    async def test_shared_app_keeps_health_and_adds_kk_routes(self):
        app = health_app()
        add_kk_routes(app, self.service, limiter=self.limiter)
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/")
            self.assertEqual((response.status, await response.text()), (200, "OK"))
            self.assertEqual((await client.get("/kk/me")).status, 401)


class KKUITests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "kk.sqlite3"
        self.now = [1800000000.0]
        self.links = FakeLinks()
        self.store = KKStore(self.path, key=KEY, clock=lambda: self.now[0])
        self.service = KKService(self.store, self.links, now=lambda: self.now[0])
        self.ui = KKUI(self.store, self.service, self.links, 999)

    def callbacks(self, markup):
        return [button.callback_data for row in markup.inline_keyboard for button in row]

    def test_screen_states_keys_and_warnings(self):
        text, markup = self.ui.view(7)
        self.assertIn("Roblox не привязан", text)
        self.assertIn("Лицензии Konturnaya Karta нет", text)
        self.assertIn("Пропуск Michael Swarm не используется", text)
        self.assertIn("hy:link", self.callbacks(markup))
        self.assertNotIn("kk:create", self.callbacks(markup))
        self.links.values[7] = "42"
        self.store.grant_license("42", 30)
        text, markup = self.ui.view(7)
        self.assertIn("Roblox привязан", text)
        self.assertIn("активна до", text)
        self.assertIn("API-ключ: нет", text)
        self.assertIn("показывается один раз", text)
        self.assertIn("kk:create", self.callbacks(markup))
        self.assertIn("hy:stats", self.callbacks(markup))
        raw, _ = self.service.issue_key(7)
        text, markup = self.ui.view(7)
        self.assertIn("API-ключ: есть", text)
        self.assertIn(self.service.authenticate(raw)["fingerprint"], text)
        self.assertNotIn(raw, text)
        self.assertIn("kk:rotate", self.callbacks(markup))
        self.assertIn("kk:revoke", self.callbacks(markup))
        self.assertNotIn("kk:create", self.callbacks(markup))
        text, _ = self.ui.view(7, raw_key=raw)
        self.assertIn(raw, text)
        self.assertIn("показывается один раз", text)
        self.store.revoke_license("42")
        text, markup = self.ui.view(7)
        self.assertIn("отозвана", text)
        self.assertNotIn("kk:rotate", self.callbacks(markup))
        self.assertIn("kk:revoke", self.callbacks(markup))

    async def test_admin_license_commands_are_owner_only(self):
        message = SimpleNamespace(from_user=SimpleNamespace(id=123), answers=[])

        async def answer(text):
            message.answers.append(text)

        message.answer = answer
        command = SimpleNamespace(args="grant 42 30")
        await self.ui.license_command(message, command)
        self.assertEqual(self.store.license_info("42")["status"], "missing")
        self.assertIn("только администратору", message.answers[-1])
        message.from_user.id = 999
        await self.ui.license_command(message, SimpleNamespace(args="grant 42 30"))
        self.assertTrue(self.store.license_info("42")["active"])
        await self.ui.license_command(message, SimpleNamespace(args="grant 42 0"))
        self.assertIn("1–3650", message.answers[-1])
        await self.ui.license_command(message, SimpleNamespace(args="status 42"))
        self.assertIn("активна", message.answers[-1])
        await self.ui.license_command(message, SimpleNamespace(args="revoke 42"))
        self.assertIn("отозвана", message.answers[-1])
        self.assertEqual(self.store.license_info("42")["status"], "revoked")
        await self.ui.license_command(message, SimpleNamespace(args="status 777"))
        self.assertIn("не найдена", message.answers[-1])


class KKConfigurationTests(unittest.TestCase):
    def test_configuration_report_knows_kk_flag_and_hides_secrets(self):
        env = {"BOT_TOKEN": "dummy-token", "ROBLOX_GROUP_ID": "123", "ROBLOX_API_KEY": "dummy-key",
               "KK_INTEGRATION_ENABLED": "1"}
        out = io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch("main.Path.exists", return_value=False), \
                redirect_stdout(out):
            with self.assertRaises(SystemExit):
                from main import configuration_report
                configuration_report()
        output = out.getvalue()
        self.assertIn("DATA_ENCRYPTION_KEY", output)
        self.assertIn("ADMIN_TELEGRAM_ID", output)
        self.assertNotIn("dummy-token", output)
        self.assertNotIn("dummy-key", output)
        env.update({"ADMIN_TELEGRAM_ID": "999", "DATA_ENCRYPTION_KEY": "x" * 43 + "="})
        out = io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch("main.Path.exists", return_value=False), \
                redirect_stdout(out):
            from main import configuration_report
            configuration_report()
        self.assertIn("Все обязательные переменные присутствуют", out.getvalue())
        self.assertNotIn("x" * 43, out.getvalue())


if __name__ == "__main__":
    unittest.main()
