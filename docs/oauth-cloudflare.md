# Cloudflare OAuth proxy (optional)

This optional route can help when a user's DNS resolver cannot reach the Bothost hostname but the Cloudflare network can. It is not a replacement for the Python OAuth server. If Bothost's hostname is not publicly resolvable or the origin is down, the Worker returns 502; repair the origin or arrange a stable authenticated tunnel before switching. No Cloudflare account or live deployment is created by this commit.

## Stage 1 — test without changing OAuth

1. Open https://dash.cloudflare.com/ and create a free Worker named michaelswarm-auth using the Hello World starter in Workers & Pages.
2. Open Edit code and replace the starter with the contents of cloudflare/worker.js. The ORIGIN constant is the existing Bothost HTTPS hostname. If Bothost changes it, update the fixed origin. Do not copy BOT_TOKEN, Roblox client secret, API keys or DATA_ENCRYPTION_KEY into Cloudflare.
3. Disable Workers Observability logs and traces, invocation logging, log export and live tailing for this Worker. Do not log request URLs or bodies. OAuth codes/state arrive in query strings; the Worker processes these transiently. Verify applicable Cloudflare and Bothost infrastructure log and retention settings; application-level no-store and no logging do not guarantee that the providers retain no request metadata. Update the public privacy notice with Cloudflare's role and verify provider/transfer arrangements before switching live OAuth.
4. Deploy. Visit the generated https://michaelswarm-auth.<your-subdomain>.workers.dev/ . It must show OK, fetched from the original Bothost server, not a local success placeholder. Then visit /roblox/callback with no query: the expected response is HTTP 400 with a Russian invalid-link message. Test the same addresses from the affected Ukrainian user's network. Do not use real OAuth code/state in screenshots, test URLs or shared logs.
5. If the root shows 502, do not switch redirect settings. Check the original domain and Bothost's public HTTPS port mapping. A Worker cannot repair global DNS failure; use a working origin or a separately configured stable tunnel.

## Stage 2 — coordinated switch

1. Back up data/ securely, keep the current encryption key, and merge/deploy the bot's automatic return update. Do not change the live Stars or referral settings.
2. Add the exact new redirect URL in the SAME existing Roblox OAuth app in Creator Dashboard. Example only: https://michaelswarm-auth.<your-subdomain>.workers.dev/roblox/callback . Keep the old URL temporarily if the platform permits multiple URLs.
3. Set ROBLOX_OAUTH_REDIRECT_URI in Bothost to that exact new HTTPS URL and restart the bot. Keep PORT, client ID, secret, token, scopes (openid profile) and database unchanged. Existing linked accounts do not require relinking. Any login already in flight must be started again.
4. Test a new login. The Worker forwards only GET / and GET /roblox/callback to the fixed origin and does not forward arbitrary headers or follow redirects. The Python server performs the existing state, PKCE and identity checks. After it creates an owner-bound confirmation ticket, the success page attempts navigation to Telegram after one second and displays a fallback link. Some Telegram clients require tapping Start; explicit account confirmation is still necessary. Test from the affected network too.
5. Rollback: restore the old registered redirect URI in the Roblox app and Bothost and restart. This only helps users able to resolve the original domain.

Official references: https://developers.cloudflare.com/workers/get-started/dashboard/ , https://developers.cloudflare.com/workers/observability/logs/workers-logs/ , https://create.roblox.com/docs/cloud/auth/oauth2-develop , https://core.telegram.org/api/links . For long-term production use consider a stable custom domain.

## Project custom domain and replacement OAuth application

The configured public target is https://auth.michaelswarm.site/roblox/callback . The Worker remains a fixed-origin proxy to Bothost; do not change the upstream to the custom domain itself. Verify both the root (200 OK with body OK) and the callback without parameters (400) externally before switching.

Create the replacement OAuth application under the intended owner or owned group. Roblox requires a globally unique application name and ID verification for registration/publication; select Account Linking Tools and only openid/profile. Do not delete the old application until rollback is no longer needed. Use the public legal links from privacy.py; verify the links work without login. The official registration/review instructions are at https://create.roblox.com/docs/cloud/auth/oauth2-registration . The review requires a public demo video of the real flow, no longer than one minute. Do not film credentials, callback query strings, or other users' data.

Set ROBLOX_OAUTH_CLIENT_ID, ROBLOX_OAUTH_CLIENT_SECRET and ROBLOX_OAUTH_REDIRECT_URI together on Bothost, then rebuild/restart. Do not paste secrets in chat or commit them. Keep DATA_ENCRYPTION_KEY, data/, BOT_TOKEN, ROBLOX_GROUP_ID and the working ROBLOX_API_KEY unchanged. Take a secure backup first. New authorizations must use the new registered application's client ID and secret. Existing local links store only Telegram/Roblox IDs, not OAuth tokens. They are not automatically erased on credential change. Existing grants in the old Roblox app are separate and may be revoked by users. In-flight authorizations must be restarted.

Identity migration caution: Roblox documents domain-scoped user IDs, not yet broadly rolled out as of this revision (https://create.roblox.com/docs/players/users). The current bot assumes global numeric Roblox IDs across OAuth, profiles and group APIs. Verify a known test account returns the same ID in the new application and resolves to the correct membership before broad deployment. Do not infer identity by display name or overwrite existing links/orders on mismatch. If scoped IDs are returned, stop rollout and require a documented, supported identity migration before relying on these checks. Keep real sales and referrals disabled pending this verification and other launch requirements. Roll back all three OAuth settings together if necessary; no database reset is needed merely to restore credentials.

## Styled callback page

After merging the admin/promo UI update, redeploy the current cloudflare/worker.js in the existing michaelswarm-auth Worker. Its CSP permits inline CSS only; scripts, external resources and framing remain blocked. The old deployed Worker strips the origin CSP and applies its original no-style policy, so the page will look unstyled until the Worker code is updated. The existing custom domain, upstream and OAuth redirect URI remain unchanged. Keep observability disabled. Test / and /roblox/callback without credentials first.
