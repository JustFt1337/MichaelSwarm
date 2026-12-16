"""Konturnaya Karta business rules, authorization and Telegram report delivery."""
import asyncio
import json
import logging
import sqlite3
import time

import aiohttp
from aiogram.exceptions import (TelegramAPIError, TelegramBadRequest, TelegramForbiddenError,
                                TelegramRetryAfter)
from aiogram.types import BufferedInputFile

from kk_store import (KKError, iso_time, prepare_report)
from storage import StorageError

logger = logging.getLogger(__name__)


class KKService:
    def __init__(self, store, links=None, *, now=time.time):
        self.store, self.links, self.now = store, links, now

    def linked_roblox(self, telegram_id):
        if self.links is None:
            return None
        try:
            value = self.links.linked_roblox(telegram_id)
        except (StorageError, sqlite3.Error, AttributeError, TypeError, ValueError):
            return None
        return str(value) if value is not None else None

    def linked_matches(self, telegram_id, roblox_id):
        return self.linked_roblox(telegram_id) == str(roblox_id)

    def license_status(self, roblox_id):
        return self.store.license_info(roblox_id)

    def key_access(self, key):
        return (self.linked_matches(key["telegram_id"], key["roblox_id"])
                and self.store.license_info(key["roblox_id"])["active"])

    def issue_key(self, telegram_id):
        linked = self.linked_roblox(telegram_id)
        if not linked:
            raise KKError("not_linked", "Roblox account is not linked.")
        if not self.store.license_info(linked)["active"]:
            raise KKError("no_license", "Konturnaya Karta license is not active.")
        return self.store.issue_key(str(telegram_id), linked)

    def authenticate(self, raw_key):
        return self.store.find_key(raw_key)

    def revoke_key(self, raw_key):
        return self.store.revoke_key(raw_key)

    def revoke_owner_keys(self, telegram_id):
        return self.store.revoke_keys_for_owner(telegram_id)

    def account(self, telegram_id):
        linked = self.linked_roblox(telegram_id)
        license_info = (self.store.license_info(linked) if linked
                        else {"status": "missing", "active": False, "expires_at": None})
        return {"linked": linked, "license": license_info,
                "key": self.store.active_key(telegram_id)}

    def me(self, key):
        counts = self.store.report_counts(key["telegram_id"])
        license_info = self.store.license_info(key["roblox_id"])
        return {
            "ok": True,
            "account": {
                "roblox_id": str(key["roblox_id"]),
                "telegram_linked": self.linked_matches(key["telegram_id"], key["roblox_id"]),
                "license": {
                    "active": bool(license_info["active"]),
                    "expires_at": iso_time(license_info["expires_at"]),
                },
                "api_key": {"active": True, "fingerprint": key["fingerprint"]},
                "reports": {"pending": counts["pending"], "delivered": counts["delivered"]},
            },
        }

    def submit_report(self, key, report):
        if not self.key_access(key):
            raise KKError("forbidden", "No active license or current binding.")
        report_id, cleaned = prepare_report(report)
        status, _ = self.store.accept_report(
            key["telegram_id"], key["roblox_id"], report_id, cleaned)
        if status == "conflict":
            raise KKError("conflict", "Report ID was already used with other content.")
        return report_id, status

    async def deliver_due(self, bot, limit=2):
        """Deliver a bounded batch; failures persist retry/backoff state."""
        if bot is None:
            return 0
        try:
            due = self.store.due_reports(limit)
        except (StorageError, sqlite3.Error):
            logger.warning("Konturnaya Karta queue could not be read.")
            return 0
        delivered = 0
        for item in due:
            payload = json.dumps(item["content"], ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":")).encode("utf-8")
            document = BufferedInputFile(
                payload, filename="kk-report-" + item["report_id"][:24] + ".json")
            caption = "🗺 Отчёт Konturnaya Karta · " + item["report_id"]
            retry_after = None
            error_kind = "telegram"
            try:
                async with asyncio.timeout(20):
                    await bot.send_document(chat_id=int(item["telegram_id"]),
                                            document=document, caption=caption)
            except TelegramRetryAfter as exc:
                retry_after = getattr(exc, "retry_after", None)
                error_kind = "retry_after"
                logger.warning("Konturnaya Karta report delivery delayed.")
            except TelegramForbiddenError:
                error_kind = "forbidden"
                logger.warning("Konturnaya Karta report delivery forbidden.")
            except TelegramBadRequest:
                error_kind = "bad_request"
                logger.warning("Konturnaya Karta report delivery rejected.")
            except TelegramAPIError:
                error_kind = "telegram"
                logger.warning("Konturnaya Karta report delivery failed.")
            except (TimeoutError, OSError, ValueError, TypeError, aiohttp.ClientError):
                error_kind = "timeout"
                logger.warning("Konturnaya Karta report delivery timed out.")
            except Exception:
                error_kind = "unknown"
                logger.warning("Konturnaya Karta report delivery failed.")
            else:
                try:
                    self.store.mark_delivered(item["id"])
                except (StorageError, sqlite3.Error):
                    logger.warning("Konturnaya Karta report could not be marked delivered.")
                else:
                    delivered += 1
                continue
            try:
                self.store.mark_delivery_failure(item["id"], error_kind=error_kind,
                                                 retry_after=retry_after)
            except (StorageError, sqlite3.Error):
                logger.warning("Konturnaya Karta retry state could not be saved.")
        return delivered
