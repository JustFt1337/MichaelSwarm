import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from account_link import ATTEMPT_SECONDS, LINK_IDLE, AccountLinks
from main import data_key
from migrate_storage import rewrite
from stars import CHECKOUT_SECONDS, ORDER_RETENTION, TestOrders
from storage import KEY_ENV, LegacyStorage, StorageError, parse_key
from test_account_link import KEY, REDIRECT, query

OWNER, SUBJECT = 989800012340000001, "989800012340000002"


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "data.sqlite3"
        self.now = 100

    def links(self, key=KEY):
        return AccountLinks(self.path, "client", REDIRECT, key=key, clock=lambda: self.now, wall=lambda: self.now)

    def legacy(self, sql, values):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(sql)
            db.execute(f"INSERT INTO {sql.split()[2]} VALUES ({','.join('?' * len(values))})", values)

    def test_missing_malformed_wrong_key_and_tamper_fail_closed(self):
        with patch.dict(os.environ, {KEY_ENV: ""}):
            with self.assertRaises(StorageError):
                data_key()
        with self.assertRaises(StorageError):
            parse_key("invalid")
        self.assertFalse(self.path.exists())
        links = self.links()
        with links.connect(write=True) as db:
            links.insert(db, OWNER, SUBJECT, self.now + LINK_IDLE)
        self.assertEqual(links.linked_roblox(OWNER), SUBJECT)
        with self.assertRaises(StorageError):
            self.links(bytes(32))
        with links.connect(write=True) as db:
            db.execute("UPDATE records SET data=zeroblob(length(data))")
        with self.assertRaises(StorageError):
            links.linked_roblox(OWNER)

    def test_offline_legacy_migration_and_rotation(self):
        self.legacy("CREATE TABLE account_links (telegram_id TEXT PRIMARY KEY, roblox_id TEXT UNIQUE)", (str(OWNER), SUBJECT))
        original = self.path.read_bytes()
        with self.assertRaises(LegacyStorage):
            self.links()
        self.assertEqual(rewrite(self.path, "links", KEY), 1)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(rewrite(self.path, "links", KEY, apply=True), 1)
        self.assertEqual(self.links().linked_roblox(OWNER), SUBJECT)
        for value in (str(OWNER), SUBJECT):
            self.assertNotIn(value.encode(), self.path.read_bytes())
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        other = bytes(32)
        rewrite(self.path, "links", other, old_key=KEY, apply=True)
        self.assertEqual(self.links(other).linked_roblox(OWNER), SUBJECT)
        with self.assertRaises(StorageError):
            self.links()

    def test_refuse_sidecar(self):
        self.legacy("CREATE TABLE account_links (telegram_id TEXT PRIMARY KEY, roblox_id TEXT UNIQUE)", (str(OWNER), SUBJECT))
        original = self.path.read_bytes()
        self.path.with_name(self.path.name + "-wal").touch()
        with self.assertRaises(StorageError):
            rewrite(self.path, "links", KEY, apply=True)
        self.assertEqual(self.path.read_bytes(), original)

    def test_cleanup_and_unlink_remove_only_owner_and_pending(self):
        links = self.links()
        state = query(links.begin(OWNER))["state"]
        links.take_state(state)
        ticket = links.stage_confirmation(state, SUBJECT)
        self.assertEqual(links.confirm(ticket, OWNER), ("linked", SUBJECT))
        with links.connect(write=True) as db:
            links.insert(db, OWNER + 2, "42", self.now + LINK_IDLE)
        self.now += 5
        state = query(links.begin(OWNER))["state"]
        links.unlink(OWNER)
        self.assertIsNone(links.take_state(state))
        self.assertIsNone(links.linked_roblox(OWNER))
        self.assertEqual(links.linked_roblox(OWNER + 2), "42")
        links.begin(OWNER)
        self.now += ATTEMPT_SECONDS
        links.prune()
        self.assertFalse(links.attempts)
        self.now += LINK_IDLE
        links.clean_storage()
        with links.connect() as db:
            self.assertEqual(list(links.records(db)), [])

    def test_migrate_sandbox_and_delete_or_expire_only_matching_orders(self):
        self.legacy("CREATE TABLE test_orders (payload TEXT, owner TEXT, currency TEXT, amount INTEGER, expires_at REAL, checkout TEXT, charge TEXT)",
                    ("very-distinct-payload", str(OWNER), "XTR", 15, 900, "very-distinct-checkout", "very-distinct-charge"))
        rewrite(self.path, "stars", KEY, apply=True)
        orders = TestOrders(self.path, key=KEY, clock=lambda: self.now)
        self.assertEqual(orders.record("very-distinct-payload", OWNER, "XTR", 15, "very-distinct-charge"), "duplicate")
        for value in (str(OWNER), "very-distinct-checkout", "very-distinct-charge", "very-distinct-payload"):
            self.assertNotIn(value.encode(), self.path.read_bytes())
        other = orders.create(OWNER + 1)
        orders.delete_user(OWNER)
        self.assertEqual(orders.record("very-distinct-payload", OWNER, "XTR", 15, "very-distinct-charge"), "invalid")
        self.assertTrue(orders.authorize(other, OWNER + 1, "XTR", 15, "checkout"))
        self.now += CHECKOUT_SECONDS + ORDER_RETENTION
        orders.prune()
        with orders.connect() as db:
            self.assertEqual(list(orders.records(db)), [])
