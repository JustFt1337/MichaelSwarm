"""HTTP API for Konturnaya Karta: GET /kk/me, POST /kk/reports, POST /kk/unlink."""
import asyncio
import json
import logging
import time
from collections import deque

from aiohttp import web

from kk_store import KEY_RE, KKError, REPORT_LIMIT
from storage import StorageError

logger = logging.getLogger(__name__)

MAX_REQUEST_BYTES = REPORT_LIMIT + 64 * 1024
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Robots-Tag": "noindex, nofollow",
    "Strict-Transport-Security": "max-age=31536000",
}


def _headers():
    headers = dict(SECURITY_HEADERS)
    headers["Content-Type"] = "application/json; charset=utf-8"
    return headers


def json_response(payload, status=200):
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return web.Response(body=body, status=status, headers=_headers())


def error(status, code, *, headers=None):
    response = json_response({"ok": False, "error": code}, status)
    if headers:
        response.headers.update(headers)
    return response


class KKLimiter:
    """Small in-memory sliding-window limiter; buckets never contain raw keys."""

    def __init__(self, *, key_limit=60, unauth_limit=30, window=60,
                 max_buckets=5000, clock=time.monotonic):
        self.key_limit, self.unauth_limit = key_limit, unauth_limit
        self.window, self.max_buckets, self.clock = window, max_buckets, clock
        self.buckets = {}

    def _allow(self, bucket, limit):
        now = self.clock()
        queue = self.buckets.get(bucket)
        if queue is None:
            if len(self.buckets) >= self.max_buckets:
                self._prune(now)
                if len(self.buckets) >= self.max_buckets:
                    return False
            queue = self.buckets.setdefault(bucket, deque())
        cutoff = now - self.window
        while queue and queue[0] <= cutoff:
            queue.popleft()
        if len(queue) >= limit:
            return False
        queue.append(now)
        return True

    def _prune(self, now):
        cutoff = now - self.window
        for bucket, queue in list(self.buckets.items()):
            while queue and queue[0] <= cutoff:
                queue.popleft()
            if not queue:
                self.buckets.pop(bucket, None)

    def allow_key(self, key_id):
        return self._allow(("key", key_id), self.key_limit)

    def allow_unauth(self, remote):
        return self._allow(("remote", str(remote or "unknown")), self.unauth_limit)


class BodyTooLarge(Exception):
    pass


def _bearer(request):
    values = request.headers.getall("Authorization", [])
    if len(values) != 1:
        return None
    parts = values[0].strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1] if KEY_RE.fullmatch(parts[1]) else None


def _json_content_type(request):
    raw = request.headers.get("Content-Type", "")
    if not raw:
        return False
    parts = [part.strip() for part in raw.split(";")]
    if parts[0].lower() != "application/json":
        return False
    for part in parts[1:]:
        if "=" in part:
            name, value = part.split("=", 1)
            if name.strip().lower() == "charset":
                if value.strip().strip('"').lower() not in {"utf-8", "utf8"}:
                    return False
    return True


async def _read_limited(request, limit):
    if request.content_length is not None and request.content_length > limit:
        raise BodyTooLarge
    total = 0
    chunks = []
    async for chunk in request.content.iter_chunked(64 * 1024):
        total += len(chunk)
        if total > limit:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


@web.middleware
async def kk_middleware(request, handler):
    if not (request.path == "/kk" or request.path.startswith("/kk/")):
        return await handler(request)
    try:
        async with asyncio.timeout(30):
            response = await handler(request)
    except web.HTTPException as exc:
        codes = {404: "not_found", 405: "method_not_allowed", 413: "payload_too_large"}
        response = error(exc.status, codes.get(exc.status, "request_error"))
        allow = exc.headers.get("Allow") if exc.headers else None
        if allow:
            response.headers["Allow"] = allow
    except TimeoutError:
        response = error(408, "timeout")
    except (StorageError, OSError):
        logger.warning("Konturnaya Karta storage request failed.")
        response = error(500, "internal_error")
    except Exception:
        logger.warning("Konturnaya Karta request failed.")
        response = error(500, "internal_error")
    for name, value in SECURITY_HEADERS.items():
        response.headers[name] = value
    return response


class KKWeb:
    def __init__(self, service, *, limiter=None, bot=None, clock=time.monotonic):
        self.service = service
        self.limiter = limiter or KKLimiter(clock=clock)
        self.bot = bot

    async def _authenticate(self, request):
        raw = _bearer(request)
        if raw is None:
            if not self.limiter.allow_unauth(request.remote):
                return None, None, error(429, "rate_limited", headers={"Retry-After": "60"})
            return None, None, error(401, "unauthorized")
        try:
            key = self.service.authenticate(raw)
        except (StorageError, OSError):
            return None, None, error(500, "internal_error")
        if key is None:
            if not self.limiter.allow_unauth(request.remote):
                return None, None, error(429, "rate_limited", headers={"Retry-After": "60"})
            return None, None, error(401, "unauthorized")
        if not self.limiter.allow_key(key["id"]):
            return None, None, error(429, "rate_limited", headers={"Retry-After": "60"})
        return raw, key, None

    async def me(self, request):
        _raw, key, failure = await self._authenticate(request)
        if failure:
            return failure
        try:
            payload = self.service.me(key)
        except (StorageError, OSError):
            return error(500, "internal_error")
        return json_response(payload)

    async def reports(self, request):
        raw, key, failure = await self._authenticate(request)
        if failure:
            return failure
        try:
            allowed = self.service.key_access(key)
        except (StorageError, OSError):
            return error(500, "internal_error")
        if not allowed:
            return error(403, "forbidden")
        if not _json_content_type(request):
            return error(415, "unsupported_media_type")
        if request.headers.get("Content-Encoding", "identity").strip().lower() not in {"", "identity"}:
            return error(415, "unsupported_media_type")
        try:
            body = await _read_limited(request, REPORT_LIMIT)
        except BodyTooLarge:
            return error(413, "payload_too_large")
        if raw.encode("ascii") in body:
            return error(400, "invalid_request")
        try:
            report = json.loads(body.decode("utf-8"), parse_constant=self._reject_constant)
        except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
            return error(400, "invalid_request")
        if not isinstance(report, dict):
            return error(400, "invalid_request")
        try:
            serialized = json.dumps(report, ensure_ascii=False)
        except (ValueError, TypeError, RecursionError):
            return error(400, "invalid_request")
        if raw in serialized:
            # Catch the key hidden behind JSON escapes, not only as raw bytes.
            return error(400, "invalid_request")
        try:
            report_id, _status = self.service.submit_report(key, report)
        except KKError as exc:
            if exc.code == "forbidden":
                return error(403, "forbidden")
            if exc.code == "conflict":
                return error(409, "report_conflict")
            if exc.code == "busy":
                return error(503, "busy")
            return error(400, "invalid_request")
        except (StorageError, OSError):
            return error(500, "internal_error")
        return json_response({"ok": True, "report_id": report_id, "status": "accepted"}, 202)

    async def unlink(self, request):
        raw, _key, failure = await self._authenticate(request)
        if failure:
            return failure
        try:
            await _read_limited(request, 4096)
        except BodyTooLarge:
            return error(413, "payload_too_large")
        try:
            self.service.revoke_key(raw)
        except (StorageError, OSError):
            return error(500, "internal_error")
        return json_response({"ok": True, "revoked": True})

    @staticmethod
    def _reject_constant(value):
        raise ValueError("Invalid JSON constant.")


def add_kk_routes(app, service, *, limiter=None, bot=None, clock=time.monotonic):
    api = KKWeb(service, limiter=limiter, bot=bot, clock=clock)
    if getattr(app, "_kk_routes_added", False):
        raise RuntimeError("KK routes are already registered.")
    app.router.add_get("/kk/me", api.me)
    app.router.add_post("/kk/reports", api.reports)
    app.router.add_post("/kk/unlink", api.unlink)
    app.middlewares.append(kk_middleware)
    app._kk_routes_added = True
    return app


def kk_app(service, *, limiter=None, bot=None, clock=time.monotonic):
    app = web.Application(client_max_size=MAX_REQUEST_BYTES)

    async def health(_request):
        return web.Response(text="OK")

    app.router.add_get("/", health)
    return add_kk_routes(app, service, limiter=limiter, bot=bot, clock=clock)
