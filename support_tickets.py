"""Encrypted support conversations, with bounded retention and owner checks."""
import secrets
import time

from storage import EncryptedDB, StorageError

RETENTION = 30 * 86400
MAX_TEXT = 1200
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
MAX_MESSAGES = 24
PAGE_SIZE = 8
SCHEMA = """CREATE TABLE records (
    ticket TEXT PRIMARY KEY NOT NULL, owner BLOB NOT NULL,
    closed INTEGER NOT NULL, updated REAL NOT NULL, data BLOB NOT NULL)"""


class TicketError(Exception):
    """Expected user-facing refusal; contains no private data."""


class SupportTickets(EncryptedDB):
    def __init__(self, path, *, key, clock=time.time):
        super().__init__(path, key, "support_v1", "support_tickets", SCHEMA)
        self.clock = clock
        with self.connect(write=True) as db:
            db.execute("CREATE INDEX IF NOT EXISTS support_owner ON records(owner, updated)")
            db.execute("CREATE INDEX IF NOT EXISTS support_queue ON records(closed, updated)")

    def _owner(self, owner):
        return self.crypto.index("owner", owner)

    @staticmethod
    def _aad(ticket, owner, closed, updated):
        return ticket.encode("ascii") + owner + bytes([closed]) + repr(float(updated)).encode("ascii")

    def _read(self, row):
        ticket, owner, closed, updated, data = row
        record = self.crypto.open(data, self._aad(ticket, owner, closed, updated))
        if record["ticket"] != ticket or self._owner(record["owner"]) != owner:
            raise StorageError("Нарушена целостность обращения.")
        return {**record, "closed": bool(closed), "updated": updated}

    def _save(self, db, record, closed, updated, *, new=False):
        ticket, owner = record["ticket"], self._owner(record["owner"])
        closed, updated = int(closed), float(updated)
        payload = {k: record[k] for k in ("ticket", "owner", "messages")}
        data = self.crypto.seal(payload, self._aad(ticket, owner, closed, updated))
        if new:
            db.execute("INSERT INTO records VALUES (?,?,?,?,?)", (ticket, owner, closed, updated, data))
        else:
            db.execute("UPDATE records SET closed=?, updated=?, data=? WHERE ticket=?",
                       (closed, updated, data, ticket))

    def _find(self, db, ticket, owner, admin):
        row = db.execute("SELECT * FROM records WHERE ticket=? AND updated>?",
                         (ticket, self.clock() - RETENTION)).fetchone()
        if row is None or (not admin and row[1] != self._owner(owner)):
            return None
        return self._read(row)

    @staticmethod
    def _entry(role, now, text, attachment=None):
        if not isinstance(text, str) or len(text.strip()) > MAX_TEXT or (not text.strip() and attachment is None):
            raise TicketError(f"Напишите сообщение до {MAX_TEXT} символов или прикрепите файл.")
        entry = [role, now, text.strip()]
        if attachment is not None:
            if not isinstance(attachment, dict):
                raise TicketError("Некорректное вложение.")
            kind, file_id, size = (attachment.get(k) for k in ("kind", "file_id", "size"))
            if (kind not in {"photo", "document"} or not isinstance(file_id, str)
                    or not 1 <= len(file_id) <= 1024 or not isinstance(size, int)
                    or not 0 < size <= MAX_ATTACHMENT_BYTES):
                raise TicketError("Принимаются изображения и файлы до 20 МБ.")
            entry.append({"kind": kind, "file_id": file_id, "size": size})
        return entry

    def create(self, owner, text, *, attachment=None):
        entry = self._entry("user", self.clock(), text, attachment)
        now = self.clock()
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE updated<=?", (now - RETENTION,))
            rows = db.execute("SELECT closed,updated FROM records WHERE owner=?", (self._owner(owner),)).fetchall()
            if len(rows) >= 10 or sum(not closed for closed, _ in rows) >= 3:
                raise TicketError("Лимит обращений: 3 открытых и 10 сохранённых. Закройте или удалите старое обращение.")
            if rows and max(updated for _, updated in rows) > now - 60:
                raise TicketError("Подождите минуту перед созданием следующего обращения.")
            if db.execute("SELECT count(*) FROM records").fetchone()[0] >= 5000:
                raise TicketError("Поддержка перегружена. Попробуйте позже.")
            ticket = secrets.token_hex(8)
            record = {"ticket": ticket, "owner": str(owner), "messages": [entry]}
            self._save(db, record, False, now, new=True)
            return ticket

    def get(self, ticket, owner, *, admin=False):
        with self.connect() as db:
            return self._find(db, ticket, owner, admin)

    def list(self, owner, *, admin=False, closed=None, offset=0):
        where, args = ["updated>?"], [self.clock() - RETENTION]
        if not admin:
            where.append("owner=?")
            args.append(self._owner(owner))
        if closed is not None:
            where.append("closed=?")
            args.append(int(closed))
        with self.connect() as db:
            rows = db.execute("SELECT * FROM records WHERE " + " AND ".join(where)
                              + " ORDER BY updated DESC,ticket LIMIT ? OFFSET ?",
                              (*args, PAGE_SIZE + 1, max(0, min(int(offset), 5000)))).fetchall()
            return [self._read(row) for row in rows[:PAGE_SIZE]], len(rows) > PAGE_SIZE

    def append(self, ticket, owner, text, *, admin=False, attachment=None):
        now = self.clock()
        with self.connect(write=True) as db:
            record = self._find(db, ticket, owner, admin)
            if not record or record["closed"]:
                raise TicketError("Обращение закрыто или недоступно.")
            role = "admin" if admin else "user"
            messages = record["messages"]
            if len(messages) >= MAX_MESSAGES:
                raise TicketError("Лимит переписки достигнут. Закройте обращение и создайте новое.")
            if messages[-1][0] == role and messages[-1][1] > now - 10:
                raise TicketError("Подождите 10 секунд перед следующим сообщением.")
            messages.append(self._entry(role, now, text, attachment))
            self._save(db, record, False, now)
            return record["owner"]

    def close(self, ticket, owner, *, admin=False):
        with self.connect(write=True) as db:
            record = self._find(db, ticket, owner, admin)
            if not record or record["closed"]:
                return None
            self._save(db, record, True, self.clock())
            return record["owner"]

    def delete(self, ticket, owner):
        with self.connect(write=True) as db:
            return bool(db.execute("DELETE FROM records WHERE ticket=? AND owner=?",
                                   (ticket, self._owner(owner))).rowcount)

    def delete_user(self, owner):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE owner=?", (self._owner(owner),))

    def count_user(self, owner):
        with self.connect() as db:
            return db.execute("SELECT count(*) FROM records WHERE owner=? AND updated>?",
                              (self._owner(owner), self.clock() - RETENTION)).fetchone()[0]

    def prune(self):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM records WHERE updated<=?", (self.clock() - RETENTION,))
