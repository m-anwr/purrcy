# Security Policy

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues, discussions, or pull requests.**

Report vulnerabilities privately using **GitHub Security Advisories** on this repository (Security tab → *Report a vulnerability*).

- **Acknowledgement:** Best-effort acknowledgement within **72 hours**.
- **Bug bounty:** Purrcy does not offer a paid bug bounty program in v1.
- **What to include:** Affected component (**Host Node**, Web/PWA **Paired Device**, or Android **Paired Device**), version or commit SHA, reproduction steps or proof of concept, and potential impact.

Please allow reasonable time for investigation and a coordinated fix before public disclosure.

## Supported Versions

| Version | Supported |
| --- | --- |
| Latest `v0.x` on `master` | Yes |
| Older `v0.x` releases | No (upgrade to latest) |

## Threat Model

Purrcy is a self-hosted personal AI companion whose **Host Node** runs directly on your Linux workstation and pairs with thin clients (**Paired Devices**). Understanding what Purrcy enforces—and what it intentionally does not attempt to isolate—helps you run it safely.

### Real Security Boundaries

These controls are enforced in code and form Purrcy's primary security model:

- **Approval Gate + Autonomy Level hard floor:** Potentially destructive or external **Tool Runs** pause at an **Approval Gate** according to your active **Autonomy Level** (`Careful`, `Balanced`, or `Auto`). A hard floor of high-impact actions remains gated at every **Autonomy Level**, including `Auto`.
- **Untrusted External Content tainting + Quarantined Reader:** Content from outside your direct instructions (such as **Web Search** results, **Web Fetch** pages, browser outputs, **Captured Notifications**, incoming SMS, external calendar invites, watched-folder files, and untrusted **MCP Server** outputs) is tracked as **Untrusted External Content**. Unattended **Routines** route tool-fetched **Untrusted External Content** through the tool-less **Quarantined Reader** before the **Routine** can act on extracted facts.
- **Mini-App opaque-origin iframe + strict CSP:** Every **Mini-App** runs inside an opaque-origin sandboxed `iframe` with a strict Content Security Policy. **Mini-Apps** cannot access host cookies, browser storage, or bearer tokens, and persist state only through scoped JSON APIs mediated by the **Host Node**.
- **Rotating bearer tokens + strict `Origin` allowlist:** **Paired Devices** enroll with short-lived, single-use **Pairing Codes** (capped in memory) and authenticate using short-lived JWT access tokens plus rotating refresh tokens with reuse detection (reusing a rotated refresh token immediately revokes the **Paired Device**). Pairing and refresh endpoints are rate-limited per IP with stale bucket pruning. Browser HTTP and WebSocket requests are checked against an explicit `Origin` allowlist that defaults in production to `https://app.purrcy.ai` and the Android WebView asset origin (`https://appassets.androidplatform.net`), excluding local development origins unless explicitly configured.
- **Android cleartext HTTP constraint & Kotlin guard:** Android's XML `network_security_config` cannot express arbitrary RFC1918 private LAN ranges. To preserve quick local home-Wi-Fi testing before setting up Tailscale Serve or HTTPS, Android retains cleartext traffic permission in XML and mixed-content compatibility mode on the WebView, while **enforcing strict loopback and RFC1918-only cleartext HTTP in Kotlin** (rejecting any public `http://` host across deep-link parsing, auth requests, an OkHttp interceptor, and WebView request interception). For any remote or untrusted network, always pair over HTTPS (such as Tailscale Serve).

### Explicit Non-Boundaries

Purrcy is designed for a trusted single-user workstation and does **not** claim to defend against the following:

- **Native Linux OS execution:** The **Host Node** runs directly as your Linux user account—not inside a VM or container sandbox. Any shell command or file operation you approve at an **Approval Gate** (or allow via a **Standing Approval** or **Routine**) executes with your OS user's permissions.
- **Scratch Directory:** The **Scratch Directory** is a convenience zone where file reads and writes skip the **Approval Gate**; it is **not** a security sandbox or filesystem jail.
- **Prompt fencing as defense-in-depth:** System-prompt instruction hierarchy and anti-injection rules reduce prompt-injection risk, but LLM prompt boundaries are defense-in-depth—not a hard isolation or cryptographic boundary against determined adversarial inputs.
- **Compromised local workstation account:** If an attacker already has shell access to your Linux user account, they can directly read or modify the **Host Node** process, database, and secret store.
- **Malicious installed Skill or MCP Server:** **Skills** and **MCP Servers** are installed only after an explicit **Approval Gate**. Once installed, a **Skill** is treated as trusted instruction content (not **Untrusted External Content**), and an **MCP Server** runs code or connects to endpoints you explicitly chose to trust.
