// Deploy as an ES module Cloudflare Worker. Do not enable request URL logging.
const ORIGIN = "https://bot-1796837961-2221-justft.bothost.tech";
const CALLBACK = "/roblox/callback";
const REPORT_LIMIT = 2 * 1024 * 1024;
const UNLINK_LIMIT = 4096;
const KK_ALLOWED = new Set([200, 202, 400, 401, 403, 405, 409, 413, 415, 429, 500, 503]);

function headers(type = "text/plain; charset=utf-8") {
  return {
    "Content-Type": type,
    "Cache-Control": "no-store, private, max-age=0",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Robots-Tag": "noindex, nofollow",
  };
}

function reply(text, status) {
  return new Response(text, {status, headers: headers()});
}

function jsonReply(value, status) {
  return new Response(JSON.stringify(value), {
    status,
    headers: headers("application/json; charset=utf-8"),
  });
}

async function readLimited(request, limit) {
  const declared = request.headers.get("Content-Length");
  if (declared && /^\d+$/.test(declared) && Number(declared) > limit) return null;
  if (!request.body) return new Uint8Array(0);
  const reader = request.body.getReader();
  const chunks = [];
  let total = 0;
  while (true) {
    const {done, value} = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > limit) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const body = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

function kkHeaders(request) {
  const forwarded = {};
  const authorization = request.headers.get("Authorization");
  if (authorization) forwarded["Authorization"] = authorization;
  const contentType = request.headers.get("Content-Type");
  if (contentType) forwarded["Content-Type"] = contentType;
  return forwarded;
}

async function proxyKK(target, method, request, body) {
  const init = {
    method,
    redirect: "manual",
    cache: "no-store",
    signal: AbortSignal.timeout(45000),
    headers: kkHeaders(request),
  };
  if (body !== undefined) init.body = body;
  let upstream;
  try {
    upstream = await fetch(target.toString(), init);
  } catch {
    return jsonReply({ok: false, error: "unavailable"}, 502);
  }
  const type = upstream.headers.get("content-type") || "";
  if (!KK_ALLOWED.has(upstream.status) || !/^application\/json(?:;|$)/i.test(type)) {
    return jsonReply({ok: false, error: "unavailable"}, 502);
  }
  const payload = await upstream.arrayBuffer();
  return new Response(payload, {
    status: upstream.status,
    headers: headers("application/json; charset=utf-8"),
  });
}

async function health(incoming) {
  try {
    const upstream = await fetch(new URL("/", ORIGIN).toString(), {
      method: "GET",
      redirect: "manual",
      cache: "no-store",
      signal: AbortSignal.timeout(45000),
      headers: {"Accept": "text/plain"},
    });
    if (upstream.status !== 200 || (await upstream.text()).trim() !== "OK") {
      return reply("MichaelSwarm origin unavailable", 502);
    }
    return reply("OK", 200);
  } catch {
    return reply("MichaelSwarm origin unavailable", 502);
  }
}

async function oauthCallback(incoming, request) {
  if (request.method !== "GET") return reply("Method not allowed", 405);
  if (incoming.search.length > 8192) return reply("Invalid request", 400);
  const target = new URL(CALLBACK, ORIGIN);
  // Only OAuth fields; preserve duplicates so the backend can reject them.
  for (const [key, value] of incoming.searchParams) {
    if (key === "code" || key === "state" || key === "error") {
      target.searchParams.append(key, value);
    }
  }
  try {
    // Fixed upstream, no browser cookies/headers, no automatic redirect or cache.
    const upstream = await fetch(target.toString(), {
      method: "GET",
      redirect: "manual",
      cache: "no-store",
      signal: AbortSignal.timeout(45000),
      headers: {"Accept": "text/html"},
    });
    const type = upstream.headers.get("content-type") || "";
    if (![200, 400, 429, 502].includes(upstream.status) ||
        !/^text\/html(?:;|$)/i.test(type)) {
      return reply("Сервер авторизации недоступен. Начните вход заново позже.", 502);
    }
    return new Response(upstream.body, {
      status: upstream.status,
      headers: headers("text/html; charset=utf-8"),
    });
  } catch {
    return reply("Сервер MichaelSwarm недоступен. Попробуйте позже.", 502);
  }
}

export default {
  async fetch(request) {
    const incoming = new URL(request.url);
    const path = incoming.pathname;
    if (path === "/") {
      if (request.method !== "GET") return reply("Method not allowed", 405);
      return health(incoming);
    }
    if (path === CALLBACK) return oauthCallback(incoming, request);
    if (path === "/kk/me") {
      if (request.method !== "GET") return reply("Method not allowed", 405);
      if (incoming.search) return reply("Invalid request", 400);
      return proxyKK(new URL(path, ORIGIN), "GET", request);
    }
    if (path === "/kk/reports") {
      if (request.method !== "POST") return reply("Method not allowed", 405);
      if (incoming.search) return reply("Invalid request", 400);
      const body = await readLimited(request, REPORT_LIMIT);
      if (body === null) return jsonReply({ok: false, error: "payload_too_large"}, 413);
      return proxyKK(new URL(path, ORIGIN), "POST", request, body);
    }
    if (path === "/kk/unlink") {
      if (request.method !== "POST") return reply("Method not allowed", 405);
      if (incoming.search) return reply("Invalid request", 400);
      const body = await readLimited(request, UNLINK_LIMIT);
      if (body === null) return jsonReply({ok: false, error: "payload_too_large"}, 413);
      return proxyKK(new URL(path, ORIGIN), "POST", request, body);
    }
    return reply("Not found", 404);
  },
};
