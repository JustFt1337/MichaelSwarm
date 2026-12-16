"""Encrypted Konturnaya Karta licenses, API keys, reports and delivery queue."""
import hashlib
import json
import re
import secrets
import time
from datetime import datetime, timezone

from storage import EncryptedDB, StorageError

REPORT_SCHEMA = "kk.diagnostics.report/1"
REPORT_ID_RE = re.compile(r"[A-Za-z0-9_-]{16,64}")
KEY_RE = re.compile(r"kk_[A-Za-z0-9_-]{43}")
ROBLOX_ID_RE = re.compile(r"[1-9][0-9]{0,19}")
REPORT_LIMIT = 2 * 1024 * 1024
MAX_LICENSE_DAYS = 3650
REPORT_RETENTION = 30 * 86400
KEY_REVOKED_RETENTION = 90 * 86400
LICENSE_RETENTION = 365 * 86400
MAX_DELIVERY_ATTEMPTS = 5
DELIVERY_BACKOFF = 30
DELIVERY_BACKOFF_MAX = 3600
MAX_REPORTS = 10000
REDACTED = "[REDACTED]"
SENSITIVE_FIELD_RE = re.compile(
    r"token|secret|passw|authorization|cookie|api[_-]?key|apikey|webhook|"
    r"credential|bearer|private[_-]?key|signature",
    re.IGNORECASE,
)
# These are diagnostic counters, not credential fields. The Karta report uses
# tracker-table names such as "tokens", "tokenlink" and "dupedtokens"; the
# broad key-name defense above would otherwise erase the evidence needed for
# the precision/token hypotheses. Only numeric/count-shaped values are exempt.
SAFE_DIAGNOSTIC_KEYS = frozenset({"tokens", "tokenlink", "dupedtokens"})


def _safe_diagnostic_counter(value):
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    return isinstance(value, str) and re.fullmatch(r"(?:>=)?[0-9]+", value) is not None

SCHEMA = """CREATE TABLE records (
    id TEXT PRIMARY KEY NOT NULL, owner BLOB NOT NULL, kind TEXT NOT NULL,
    state INTEGER NOT NULL, expires REAL NOT NULL, attempts INTEGER NOT NULL,
    next_at REAL NOT NULL, updated REAL NOT NULL, data BLOB NOT NULL)"""


class KKError(Exception):
    """Expected refusal; the code is safe for the client, the text is not sent."""

    def __init__(self, code="invalid", message=""):
        self.code = code
        super().__init__(message or code)


def iso_time(timestamp):
    if timestamp is None:
        return None
    return (datetime.fromtimestamp(float(timestamp), timezone.utc)
            .isoformat(timespec="seconds").replace("+00:00", "Z"))


def valid_roblox_id(value):
    return isinstance(value, str) and bool(ROBLOX_ID_RE.fullmatch(value))


def _sanitize(value, depth=0):
    if depth > 32:
        raise KKError("invalid_report", "Report nesting is too deep.")
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise KKError("invalid_report", "Report key is not a string.")
            safe_counter = key.lower() in SAFE_DIAGNOSTIC_KEYS and _safe_diagnostic_counter(item)
            if not safe_counter and SENSITIVE_FIELD_RE.search(key):
                cleaned[key] = REDACTED
            else:
                cleaned[key] = _sanitize(item, depth + 1)
        return cleaned
    if isinstance(value, list):
        return [_sanitize(item, depth + 1) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise KKError("invalid_report", "Unsupported report value.")


def prepare_report(report):
    """Validate the envelope and return (report_id, sanitized report)."""
    if not isinstance(report, dict) or report.get("schema") != REPORT_SCHEMA:
        raise KKError("invalid_report", "Unsupported report schema.")
    report_id = report.get("report_id")
    if not isinstance(report_id, str) or not REPORT_ID_RE.fullmatch(report_id):
        raise KKError("invalid_report", "Invalid report identifier.")
    return report_id, _sanitize(report)


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_hash(report):
    return hashlib.sha256(canonical_json(report).encode("utf-8")).hexdigest()


class KKStore(EncryptedDB):
    def __init__(self, path, *, key, clock=time.time):
        super().__init__(path, key, "kk_v1", "kk", SCHEMA)
        self.clock = clock
        with self.connect(write=True) as db:
            db.execute("CREATE INDEX IF NOT EXISTS kk_kind_owner ON records(kind, owner, state)")
            db.execute("CREATE INDEX IF NOT EXISTS kk_queue ON records(kind, state, next_at)")
            db.execute("CREATE INDEX IF NOT EXISTS kk_expires ON records(kind, expires)")

    def _columns(self, item):
        kind = item["kind"]
        if kind == "license":
            owner = self.crypto.index("kk_roblox", item["roblox_id"])
        elif kind in {"key", "report"}:
            owner = self.crypto.index("kk_telegram", item["telegram_id"])
        else:
            raise StorageError("Неизвестная запись Konturnaya Karta.")
        return (
            item["id"], owner, kind, int(item["state"]), float(item["expires"]),
            int(item["attempts"]), float(item["next_at"]), float(item["updated"]),
        )

    @staticmethod
    def _aad(columns):
        rid, owner, kind, state, expires, attempts, next_at, updated = columns
        return (
            rid.encode("utf-8") + b"\0" + owner + b"\0" + kind.encode("ascii") + b"\0"
            + str(state).encode("ascii") + b"\0" + repr(float(expires)).encode("ascii") + b"\0"
            + str(attempts).encode("ascii") + b"\0" + repr(float(next_at)).encode("ascii")
            + b"\0" + repr(float(updated)).encode("ascii")
        )

    def _read(self, row):
        columns = tuple(row[:8])
        item = self.crypto.open(row[8], self._aad(columns))
        if self._columns(item) != columns:
            raise StorageError("Нарушена целостность записи Konturnaya Karta.")
        return item

    def _save(self, db, item, *, new=False):
        item["updated"] = float(self.clock())
        columns = self._columns(item)
        data = self.crypto.seal(item, self._aad(columns))
        if new:
            db.execute("INSERT INTO records "
                       "(id,owner,kind,state,expires,attempts,next_at,updated,data) "
                       "VALUES (?,?,?,?,?,?,?,?,?)", (*columns, data))
        else:
            db.execute("UPDATE records SET owner=?,kind=?,state=?,expires=?,attempts=?,"
                       "next_at=?,updated=?,data=? WHERE id=?", (*columns[1:], data, columns[0]))

    def _get(self, db, record_id, kind):
        row = db.execute("SELECT * FROM records WHERE id=? AND kind=?", (record_id, kind)).fetchone()
        return self._read(row) if row else None

    def _license_id(self, roblox_id):
        return "license:" + self.crypto.index("kk_roblox", roblox_id).hex()

    def _key_id(self, digest):
        return "key:" + digest

    def _report_id(self, telegram_id, report_id):
        return "report:" + self.crypto.index("kk_telegram", telegram_id).hex() + ":" + report_id

    # Licenses are administered separately from Michael Swarm passes.
    def grant_license(self, roblox_id, days, *, actor=None):
        if not valid_roblox_id(roblox_id):
            raise KKError("invalid_request", "Invalid Roblox ID.")
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_LICENSE_DAYS:
            raise KKError("invalid_request", "License duration is out of range.")
        now = self.clock()
        record_id = self._license_id(roblox_id)
        with self.connect(write=True) as db:
            existing = self._get(db, record_id, "license")
            item = {
                "id": record_id, "kind": "license", "roblox_id": roblox_id,
                "state": 0, "expires": now + days * 86400, "attempts": 0, "next_at": 0,
                "updated": now, "days": days, "granted_at": now,
                "granted_by": str(actor) if actor is not None else None,
                "revoked_at": None, "revoked_by": None,
            }
            self._save(db, item, new=existing is None)
            return item

    def revoke_license(self, roblox_id, *, actor=None):
        if not valid_roblox_id(roblox_id):
            raise KKError("invalid_request", "Invalid Roblox ID.")
        now = self.clock()
        record_id = self._license_id(roblox_id)
        with self.connect(write=True) as db:
            item = self._get(db, record_id, "license")
            if item is None:
                return False
            item["state"] = 1
            item["revoked_at"] = now
            item["revoked_by"] = str(actor) if actor is not None else None
            self._save(db, item)
            return True

    def license_info(self, roblox_id):
        if not isinstance(roblox_id, str):
            return {"status": "missing", "active": False, "expires_at": None, "revoked_at": None}
        with self.connect() as db:
            item = self._get(db, self._license_id(roblox_id), "license")
        now = self.clock()
        if item is None:
            return {"status": "missing", "active": False, "expires_at": None, "revoked_at": None}
        active = item["state"] == 0 and item["expires"] > now
        status = "revoked" if item["state"] == 1 else ("expired" if item["expires"] <= now else "active")
        return {
            "status": status, "active": active, "expires_at": float(item["expires"]),
            "revoked_at": item.get("revoked_at"), "roblox_id": item["roblox_id"],
        }

    def count_active_keys(self, roblox_id=None):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM records WHERE kind='key' AND state=0").fetchall()
        count = 0
        for row in rows:
            item = self._read(row)
            if roblox_id is None or item["roblox_id"] == roblox_id:
                count += 1
        return count

    # API keys are stored only as SHA-256 hex hashes.
    def issue_key(self, telegram_id, roblox_id):
        if not valid_roblox_id(str(roblox_id)):
            raise KKError("invalid_request", "Invalid Roblox ID.")
        telegram_id, roblox_id = str(telegram_id), str(roblox_id)
        raw_key = "kk_" + secrets.token_urlsafe(32)
        digest = hashlib.sha256(raw_key.encode("ascii")).hexdigest()
        now = self.clock()
        record_id = self._key_id(digest)
        owner = self.crypto.index("kk_telegram", telegram_id)
        with self.connect(write=True) as db:
            for row in db.execute("SELECT * FROM records WHERE kind='key' AND owner=? AND state=0",
                                  (owner,)).fetchall():
                old = self._read(row)
                old["state"] = 1
                old["revoked_at"] = now
                old["revoked_reason"] = "reissued"
                self._save(db, old)
            item = {
                "id": record_id, "kind": "key", "telegram_id": telegram_id,
                "roblox_id": roblox_id, "state": 0, "expires": 0, "attempts": 0,
                "next_at": 0, "updated": now, "created_at": now, "revoked_at": None,
                "revoked_reason": None, "fingerprint": digest[:10],
            }
            self._save(db, item, new=True)
            return raw_key, item

    def find_key(self, raw_key):
        if not isinstance(raw_key, str) or not KEY_RE.fullmatch(raw_key):
            return None
        digest = hashlib.sha256(raw_key.encode("ascii")).hexdigest()
        with self.connect() as db:
            row = db.execute("SELECT * FROM records WHERE id=? AND kind='key'",
                             (self._key_id(digest),)).fetchone()
        if row is None:
            return None
        item = self._read(row)
        return item if item["state"] == 0 else None

    def revoke_key(self, raw_key):
        if not isinstance(raw_key, str) or not KEY_RE.fullmatch(raw_key):
            return False
        digest = hashlib.sha256(raw_key.encode("ascii")).hexdigest()
        with self.connect(write=True) as db:
            item = self._get(db, self._key_id(digest), "key")
            if item is None or item["state"] != 0:
                return False
            item["state"] = 1
            item["revoked_at"] = self.clock()
            item["revoked_reason"] = "unlink"
            self._save(db, item)
            return True

    def revoke_keys_for_owner(self, telegram_id):
        owner = self.crypto.index("kk_telegram", str(telegram_id))
        now = self.clock()
        with self.connect(write=True) as db:
            rows = db.execute("SELECT * FROM records WHERE kind='key' AND owner=? AND state=0",
                              (owner,)).fetchall()
            for row in rows:
                item = self._read(row)
                item["state"] = 1
                item["revoked_at"] = now
                item["revoked_reason"] = "revoked"
                self._save(db, item)
            return len(rows)

    def active_key(self, telegram_id):
        owner = self.crypto.index("kk_telegram", str(telegram_id))
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM records WHERE kind='key' AND owner=? AND state=0 "
                "ORDER BY updated DESC,id", (owner,)).fetchall()
        for row in rows:
            return self._read(row)
        return None

    # Reports and persisted Telegram delivery state.
    def accept_report(self, telegram_id, roblox_id, report_id, content):
        telegram_id, roblox_id = str(telegram_id), str(roblox_id)
        record_id = self._report_id(telegram_id, report_id)
        digest = content_hash(content)
        now = self.clock()
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE kind='report' AND expires<=?", (now,))
            existing = self._get(db, record_id, "report")
            if existing is not None:
                if existing.get("content_hash") == digest and existing.get("content") == content:
                    return "duplicate", existing
                return "conflict", None
            if db.execute("SELECT COUNT(*) FROM records WHERE kind='report'").fetchone()[0] >= MAX_REPORTS:
                raise KKError("busy", "Report queue is full.")
            item = {
                "id": record_id, "kind": "report", "telegram_id": telegram_id,
                "roblox_id": roblox_id, "report_id": report_id, "state": 0,
                "expires": now + REPORT_RETENTION, "attempts": 0, "next_at": 0,
                "updated": now, "accepted_at": now, "delivered_at": None,
                "failed_at": None, "content_hash": digest, "content": content,
                "last_error": None,
            }
            self._save(db, item, new=True)
            return "accepted", item

    def report_counts(self, telegram_id):
        owner = self.crypto.index("kk_telegram", str(telegram_id))
        with self.connect() as db:
            rows = db.execute(
                "SELECT state, COUNT(*) FROM records WHERE kind='report' AND owner=? AND expires>? "
                "GROUP BY state", (owner, self.clock())).fetchall()
        counts = {int(state): int(count) for state, count in rows}
        return {"pending": counts.get(0, 0), "delivered": counts.get(1, 0),
                "failed": counts.get(2, 0)}

    def due_reports(self, limit=3):
        now = self.clock()
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM records WHERE kind='report' AND state=0 AND next_at<=? "
                "AND expires>? ORDER BY next_at,updated,id LIMIT ?",
                (now, now, max(0, min(int(limit), 50)))).fetchall()
        return [self._read(row) for row in rows]

    def mark_delivered(self, record_id):
        now = self.clock()
        with self.connect(write=True) as db:
            item = self._get(db, record_id, "report")
            if item is None:
                return None
            if item["state"] != 0:
                return item
            item.update(state=1, delivered_at=now, next_at=0, last_error=None)
            self._save(db, item)
            return item

    def mark_delivery_failure(self, record_id, *, error_kind="telegram", retry_after=None):
        now = self.clock()
        with self.connect(write=True) as db:
            item = self._get(db, record_id, "report")
            if item is None:
                return None
            if item["state"] != 0:
                return item
            attempts = int(item["attempts"]) + 1
            item["attempts"] = attempts
            item["last_error"] = str(error_kind)
            if attempts >= MAX_DELIVERY_ATTEMPTS:
                item.update(state=2, failed_at=now, next_at=0)
            else:
                delay = min(DELIVERY_BACKOFF_MAX, DELIVERY_BACKOFF * (2 ** max(0, attempts - 1)))
                if isinstance(retry_after, (int, float)) and retry_after > 0:
                    delay = max(delay, min(float(retry_after), DELIVERY_BACKOFF_MAX))
                item["next_at"] = now + delay
            self._save(db, item)
            return item

    def delete_user(self, telegram_id):
        owner = self.crypto.index("kk_telegram", str(telegram_id))
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE owner=? AND kind IN ('key','report')", (owner,))

    def user_summary(self, telegram_id):
        owner = self.crypto.index("kk_telegram", str(telegram_id))
        with self.connect() as db:
            keys = db.execute("SELECT COUNT(*) FROM records WHERE owner=? AND kind='key' AND state=0",
                              (owner,)).fetchone()[0]
            reports = db.execute("SELECT COUNT(*) FROM records WHERE owner=? AND kind='report'",
                                 (owner,)).fetchone()[0]
        return {"keys": int(keys), "reports": int(reports)}

    def prune(self):
        now = self.clock()
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE kind='report' AND expires<=?", (now,))
            db.execute("DELETE FROM records WHERE kind='key' AND state=1 AND updated<=?",
                       (now - KEY_REVOKED_RETENTION,))
            db.execute("DELETE FROM records WHERE kind='license' AND state=1 AND updated<=?",
                       (now - LICENSE_RETENTION,))
            db.execute("DELETE FROM records WHERE kind='license' AND state=0 AND expires<=?",
                       (now - LICENSE_RETENTION,))
