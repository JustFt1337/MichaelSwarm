// Deploy as an ES module Cloudflare Worker. Do not enable request URL logging.
const ORIGIN = "https://bot-1796837961-2221-justft.bothost.tech";
const CALLBACK = "/roblox/callback";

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

export default {
  async fetch(request) {
    const incoming = new URL(request.url);
    if (request.method !== "GET") return reply("Method not allowed", 405);
    if (incoming.pathname !== "/" && incoming.pathname !== CALLBACK) {
      return reply("Not found", 404);
    }
    const target = new URL(incoming.pathname, ORIGIN);
    if (incoming.pathname === CALLBACK) {
      if (incoming.search.length > 8192) return reply("Invalid request", 400);
      // Only OAuth fields; preserve duplicates so the backend can reject them.
      for (const [key, value] of incoming.searchParams) {
        if (key === "code" || key === "state" || key === "error") {
          target.searchParams.append(key, value);
        }
      }
    }
    try {
      // Fixed upstream, no browser cookies/headers, no automatic redirect or cache.
      const upstream = await fetch(target.toString(), {
        method: "GET",
        redirect: "manual",
        cache: "no-store",
        signal: AbortSignal.timeout(45000),
        headers: {"Accept": incoming.pathname === "/" ? "text/plain" : "text/html"},
      });
      if (incoming.pathname === "/") {
        if (upstream.status !== 200 || (await upstream.text()).trim() !== "OK") {
          return reply("MichaelSwarm origin unavailable", 502);
        }
        return reply("OK", 200);
      }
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
  },
};
