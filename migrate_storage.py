"""Offline, explicit SQLite migration / rekeying. Never invoked by the bot."""
import argparse
import base64
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from account_link import LINK_IDLE, AccountLinks
from stars import TestOrders
from storage import KEY_ENV, LegacyStorage, StorageError, parse_key


def no_sidecars(path):
    if any(Path(str(path) + ext).exists() for ext in ("-journal", "-wal", "-shm")):
        raise StorageError("Обнаружены журналы SQLite. Не удаляй их вручную; см. README.")


def open_store(kind, path, key):
    return AccountLinks(path, None, None, key=key) if kind == "links" else TestOrders(path, key=key)


def rewrite(path, kind, new_key, *, old_key=None, apply=False):
    if kind not in {"links", "stars"} or (old_key is not None and old_key == new_key):
        raise StorageError("Некорректный вариант миграции или ключ ротации совпадает со старым.")
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        raise StorageError("Нужен существующий файл SQLite (не символическая ссылка).")
    no_sidecars(path)
    original = path.stat()
    if original.st_nlink != 1:
        raise StorageError("У исходного файла есть жёсткие ссылки; миграция остановлена.")
    with tempfile.TemporaryDirectory(prefix=".encrypted-", dir=path.parent) as directory:
        target = Path(directory) / "staging.sqlite3"
        dest = open_store(kind, target, new_key)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
            source.execute("PRAGMA temp_store=MEMORY")
            if source.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise StorageError("Проверка исходной SQLite не прошла.")
            old = None
            if old_key is None:
                if kind == "links":
                    expiry = int(time.time()) + LINK_IDLE
                    rows = source.execute("SELECT telegram_id, roblox_id, ? FROM account_links", (expiry,))
                else:
                    rows = source.execute("SELECT payload, owner, currency, amount, expires_at, checkout, charge FROM test_orders")
            else:
                try:
                    if kind == "links":
                        old = AccountLinks.read_existing(source, old_key, "links", "account_links")
                    else:
                        old = TestOrders.read_existing(source, old_key, "stars_test", "test_orders")
                except LegacyStorage:
                    raise StorageError("Сначала нужна миграция legacy базы, а не ротация.") from None
                rows = old.records(source)
            expected = 0
            with dest.connect(write=True) as output:
                for row in rows:
                    expected += dest.insert(output, *row)
            with open_store(kind, target, new_key).connect() as check:
                if (check.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                        or sum(1 for _ in dest.records(check)) != expected):
                    raise StorageError("Проверка зашифрованной копии не прошла.")
            table = "records" if old is not None else ("account_links" if kind == "links" else "test_orders")
            if source.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != expected:
                raise StorageError("Число записей не совпало; исходник не заменён.")
        if apply:
            no_sidecars(path)
            current = path.stat()
            if (original.st_ino, original.st_size, original.st_mtime_ns) != (current.st_ino, current.st_size, current.st_mtime_ns):
                raise StorageError("Исходник изменился. Останови все экземпляры и повтори проверку.")
            os.replace(target, path)
            if os.name == "posix":
                directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        return expected


def cli():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("generate-key", "migrate", "rotate"))
    parser.add_argument("kind", nargs="?", choices=("links", "stars"))
    parser.add_argument("path", nargs="?")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.operation == "generate-key":
        print(base64.urlsafe_b64encode(os.urandom(32)).decode())
        return
    if not args.kind or not args.path:
        parser.error("Укажи тип и путь к остановленной БД.")
    try:
        key = parse_key(os.environ.get(KEY_ENV))
        old = parse_key(os.environ.get("OLD_DATA_ENCRYPTION_KEY")) if args.operation == "rotate" else None
        count = rewrite(args.path, args.kind, key, old_key=old, apply=args.apply)
    except StorageError as exc:
        sys.exit(str(exc))
    except (sqlite3.Error, OSError):
        sys.exit("Ошибка SQLite или файловой операции. Проверь состояние базы и журналы перед повтором.")
    print(f"Проверено записей: {count}. " + ("Файл заменён." if args.apply else "Исходник не менялся."))


if __name__ == "__main__":
    cli()
