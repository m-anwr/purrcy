# External Ingress and Passive Endpoint Discovery

This ADR supersedes the `TunnelProvider` portion of ADR-0002 (leaving its decoupled PWA and Bearer + first-frame WebSocket auth decisions intact). The **Host Node** no longer spawns or supervises tunnel processes (`cloudflared`, `tailscale funnel`, or any `TunnelProvider`/`TunnelSupervisor` abstraction); remote ingress is strictly externally managed (e.g., `tailscale serve --bg`, `tailscale funnel --bg`, Cloudflare Tunnel, reverse proxy, or LAN). Instead, the **Host Node** passively discovers reachable endpoints from `[server].public_url`, active Tailscale Serve/Funnel proxies targeting `config.server.port`, and non-loopback LAN/Tailnet bindings, and `purrcy pair` lets the user pick a single endpoint to render one QR code (or a link-only output for localhost).

## Considered Options

- **Managed `TunnelProvider` / `TunnelSupervisor` child processes (dropped from ADR-0002)**: Dropped. Spawning third-party networking daemons as child processes inside Purrcy duplicates lifecycle management that Tailscale (`--bg`), `cloudflared`, and systemd already handle better, fits poorly with daemon-managed Tailscale Serve/Funnel permissions, and adds supervisor/config/token complexity to the **Host Node**.
- **Explicit `public_url` config only (no Tailscale detection)**: Rejected. Passive `tailscale` CLI inspection (`tailscale status --json` and `tailscale serve status --json`) gives zero-config endpoint discovery for both Tailscale Serve (tailnet-only HTTPS) and Tailscale Funnel (public HTTPS) without managing the daemon.
- **Printing multiple QR codes at once for every endpoint and client**: Rejected. Dumping multiple terminal QR codes is noisy, a localhost QR cannot be scanned by a phone, and Android App Links (`https://app.purrcy.ai/pair` with a web fallback button to `purrcy://pair#...`) let a single QR serve both the Web PWA and the installed Android companion app.
- **Binding `server.host = "0.0.0.0"` by default for LAN pairing**: Rejected. Keeping `127.0.0.1` as the default avoids exposing an unencrypted HTTP port on untrusted Wi-Fi networks; LAN pairing is offered only when the user explicitly binds a non-loopback address.

## Consequences

- `config.toml` removes `[tunnel]` and adds optional `[server].public_url` (`PURRCY_SERVER_PUBLIC_URL`); unknown `[tunnel]` sections in existing configs are ignored safely.
- `/api/diagnostics`, `purrcy status`, `purrcy doctor`, and the **Settings Drawer** replace `TunnelDiagnostics` with informational endpoint/ingress diagnostics that never mark the **Host Node** `degraded`.
- `purrcy pair` shows an interactive single-choice picker when multiple endpoints exist (defaulting to `#1` on Enter, with non-TTY / `--host-url` fallback), omits the QR code for localhost (printing a clickable link and remote-access hint instead), and uses `https://app.purrcy.ai/pair#host=...&code=...` so verified Android App Links open the Android app directly while `/pair` offers an "Open in Purrcy app" (`purrcy://pair#...`) fallback for debug/sideloaded builds.
