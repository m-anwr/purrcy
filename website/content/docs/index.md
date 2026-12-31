---
title: Purrcy Documentation
description: Get your Linux Host Node running in under five minutes and pair your browser or Android phone.
navigation: false
---

## Start with a Quick Start

Choose the Quick Start that matches what you are setting up right now:

- **[Linux Host Node + Web App](/docs/quick-start/linux)** — Install `purrcy` on your Linux machine, start the background service, pair with [`app.purrcy.ai`](https://app.purrcy.ai), and optionally enable Tailscale Serve for your phone.
- **[Android Paired Device (Preview)](/docs/quick-start/android)** — Install and verify the signed GitHub Release APK, scan a **Pairing Code** QR link, and review every Android permission and Android 13+ Restricted Settings step.

::mascot-callout{state="greeting-happy" title="Privacy-first by design"}
Your **Host Node** runs directly on your own Linux workstation and owns your **Timeline**, **Memory Entries**, **Reminders**, **Routines**, and local **Tool Runs**. The hosted Web/PWA client at `https://app.purrcy.ai` is a static thin client that talks directly to your **Host Node** — Purrcy never stores your conversations or API keys on a cloud server.
::

## How the docs are organized

Purrcy’s documentation is structured around four complementary sections:

1. **Quick Starts** — Shortest path from install to working **Host Node** and **Paired Device** (always first in navigation).
2. **Learn** — Deep conceptual walkthroughs in learning-graph order covering every canonical Purrcy concept.
3. **Guides** — Focused task recipes (Tailscale Serve/Funnel, headless Linux/VPS vault setup, LLM providers & Ollama, browser automation, self-hosting the Web/PWA, **Routines** & **Reminders**, **Skills** & **MCP Servers**, upgrades & troubleshooting).
4. **Reference** — Exact CLI subcommands, `config.toml` keys, `PURRCY_*` environment variables, and **Settings Drawer** options.
