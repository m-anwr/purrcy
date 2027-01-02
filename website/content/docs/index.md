---
title: Purrcy Documentation
description: Get your Host Node running on Linux, Apple Silicon macOS, or Windows (WSL2) in under five minutes and pair your browser or Android phone.
navigation: false
---

## Start with a Quick Start

Choose the Quick Start that matches what you are setting up right now:

- **[Host Node + Web App](/docs/quick-start/host-node)** — Install `purrcy` on Linux, Apple Silicon macOS, or Windows (WSL2), start the background service, pair with [`app.purrcy.ai`](https://app.purrcy.ai), and optionally enable Tailscale Serve for your phone.
- **[Android Paired Device (Preview)](/docs/quick-start/android)** — Install and verify the signed GitHub Release APK, scan a **Pairing Code** QR link, and review every Android permission and Android 13+ Restricted Settings step.
- **[3-minute Quick Start video (YouTube)](https://youtu.be/ghNirvE0A70)** — Watch the full walkthrough from install to your first message on the **Timeline**.

::mascot-callout{state="greeting-happy" title="Privacy-first by design"}
Your **Host Node** runs directly on your own machine (Linux, Apple Silicon macOS, or Windows via WSL2) and owns your **Timeline**, **Memory Entries**, **Reminders**, **Routines**, and local **Tool Runs**. The hosted Web/PWA client at `https://app.purrcy.ai` is a static thin client that talks directly to your **Host Node** — Purrcy never stores your conversations or API keys on a cloud server.
::

## How the docs are organized

Purrcy’s documentation is structured around four complementary sections:

1. **Quick Starts** — Shortest path from install to working **Host Node** and **Paired Device** (always first in navigation).
2. **[Learn](/docs/learn/architecture-and-pairing)** — Eight conceptual walkthroughs in strict learning-graph order covering every canonical Purrcy concept:
   - [1. Architecture & Pairing](/docs/learn/architecture-and-pairing)
   - [2. Timeline & Interface](/docs/learn/timeline-and-interface)
   - [3. Tools & Safety](/docs/learn/tools-and-safety)
   - [4. Memory](/docs/learn/memory)
   - [5. Web & Browser](/docs/learn/web-and-browser)
   - [6. Background Work & Automation](/docs/learn/background-work-and-automation)
   - [7. Mini-Apps & Extensions](/docs/learn/mini-apps-and-extensions)
   - [8. Notifications & Android Context](/docs/learn/notifications-and-android-context)
3. **[Guides](/docs/guides/remote-phone-pairing)** — Focused task recipes:
   - [1. Pair your phone over Tailscale Serve, Funnel, or a reverse proxy](/docs/guides/remote-phone-pairing)
   - [2. Run Purrcy on WSL2, a headless server, or a VPS (encrypted vault)](/docs/guides/headless-vps-vault)
   - [3. Configure LLM providers and local Ollama](/docs/guides/llm-providers-and-ollama)
   - [4. Set up browser automation and Browser Handoff](/docs/guides/browser-automation-and-handoff)
   - [5. Self-host the Web/PWA client](/docs/guides/self-hosting-web-client)
   - [6. Automate with Routines and Reminders](/docs/guides/routines-and-reminders)
   - [7. Install Skills and MCP Servers](/docs/guides/skills-and-mcp-servers)
   - [8. Upgrade, back up, and troubleshoot your Host Node](/docs/guides/upgrading-backing-up-and-troubleshooting)
4. **Reference** — Exact lookup tables, each entry linked back to the Learn page that explains it:
   - [CLI commands](/docs/reference/cli) — every `purrcy` subcommand and flag.
   - [Configuration](/docs/reference/configuration) — every `config.toml` key and `PURRCY_*` environment variable.
   - [Settings Drawer](/docs/reference/settings) — every **Host Setting** and **Device Setting**.
