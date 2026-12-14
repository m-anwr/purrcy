# Decoupled hosted PWA, unified Bearer + first-frame WS auth, and pluggable TunnelProvider

The FastAPI **Host Node** is strictly an API server with zero coupling to the frontend: the official `/web-client` PWA is hosted online (e.g., `https://app.purrcy.ai`) and connects cross-origin to each user's self-hosted **Host Node** using the exact same auth and API contract as the future `purrcy-android` app. Because cross-origin `SameSite=None` cookies are blocked on iOS Safari PWAs, all clients authenticate with short-lived JWT Bearer tokens + 30-day rotating refresh tokens on REST and a first-frame `auth.hello` message on `/ws/agent` (avoiding secrets in WebSocket URLs/logs). Remote ingress sits behind a thin `TunnelProvider` interface shipping `cloudflared` (Named & Quick), `tailscale funnel`, and `none` (local-only) adapters so users can pick the easiest zero-friction tunnel without operating a central relay server in v1.

## Considered Options

- **Serving the Nuxt PWA from FastAPI on the same origin**: Rejected to keep FastAPI purely an API, allow a single hosted `app.purrcy.ai` entry point for any user's self-hosted **Host Node**, and unify Web/PWA with future `purrcy-android`.
- **Cookie-based session auth or `?token=` WebSocket query params**: Rejected because third-party cookies fail on cross-origin iOS Safari PWAs, and query-string tokens leak into proxy/access logs.
- **Cloudflare Access IdP-only auth**: Rejected as a required dependency so self-hosted users aren't forced into Cloudflare Zero Trust IdP setup (though Cloudflare Access can still be layered in front optionally).
- **Vendor-hosted Purrcy relay server**: Rejected for v1 to avoid building and operating central cloud relay infrastructure; `cloudflared` Quick Tunnel and `tailscale funnel` provide low-friction self-hosted alternatives behind `TunnelProvider`.

## Consequences

- `purrcy pair` generates a 5-minute single-use **Pairing Code** and terminal QR encoding `https://app.purrcy.ai/pair#host=<url>&code=<code>` (using the URL fragment `#` so the code never hits static host HTTP logs).
- `/ws/agent` requires `auth.hello` within 5 seconds of connection before the **Host Node** pushes `session.snapshot` (closing with `4401` on failure/timeout).
- The **Host Node** enforces an explicit `allowed_origins` list (defaulting to `https://app.purrcy.ai`, plus `localhost` in dev/local mode) on CORS and WebSocket upgrades, while allowing authenticated requests with no `Origin` header for native clients.
