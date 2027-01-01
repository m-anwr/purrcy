<div align="center">

<img src="web-client/public/mascot/greeting-sparkle.webp" alt="Purrcy mascot greeting" width="144" />

# Purrcy

**A proactive, private AI companion**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](./LICENSE)
[![CI](https://github.com/m-anwr/purrcy/actions/workflows/ci.yml/badge.svg)](https://github.com/m-anwr/purrcy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/purrcy.svg)](https://pypi.org/project/purrcy/)

[Website & Docs](https://purrcy.ai) · [Quick Start](https://purrcy.ai/docs/quick-start/linux) · [3-Min Video](https://youtu.be/ghNirvE0A70) · [Hosted Web/PWA (`app.purrcy.ai`)](https://app.purrcy.ai) · [Android Preview](https://purrcy.ai/docs/quick-start/android)

</div>

Purrcy runs continuously on your own Linux workstation (**Host Node**) and pairs with the hosted Web/PWA client at [app.purrcy.ai](https://app.purrcy.ai) or the opt-in Android **Paired Device** preview. Your **Timeline**, long-term **Memory Entries**, **Rolling Summary**, **Reminders**, **Routines**, and local tools stay under your roof — with no Purrcy cloud storing your data or provider keys.

---

## See Purrcy in action

**[Watch the 3-minute Quick Start video on YouTube](https://youtu.be/ghNirvE0A70)** — from installing your Linux **Host Node** to pairing your browser and chatting on the **Timeline**.

<!-- HERO-MEDIA-SLOT: 20-30s silent hero loop
     Target path: website/public/media/hero-loop.gif
     Sequence: Companion Mode prompt -> live Mascot State progress -> Approval Gate -> interactive Mini-App
-->

> **Hero Demo Loop (20–30s silent loop)** — *slot reserved at `website/public/media/hero-loop.gif`*
> Sending a prompt in **Companion Mode** → live **Mascot State** progress (`Thinking` → `Executing` → `Alert` → `Completed`) → approving a local **Tool Run** at an **Approval Gate** → viewing an interactive **Mini-App** on the **Timeline**.

<!-- HERO-MEDIA-SLOT: 3 static screenshots
     Target paths:
     1. website/public/media/companion-chat-modes.png (Desktop Companion Mode & Chat Mode)
     2. website/public/media/settings-drawer.png (Settings Drawer: BYOK providers & Autonomy Level)
     3. website/public/media/android-floating-bubble.png (Android Paired Device Floating Bubble preview)
-->

| Companion & Chat Modes | Settings Drawer (BYOK & Autonomy) | Android Floating Bubble Preview |
| :---: | :---: | :---: |
| <img src="web-client/public/mascot/greeting-happy.webp" alt="Purrcy Companion Mode and Chat Mode" width="96" /><br />*Slot:* `website/public/media/companion-chat-modes.png`<br />Single continuous **Timeline** across **Companion Mode** and **Chat Mode**. | <img src="web-client/public/mascot/thinking-reading.webp" alt="Purrcy Settings Drawer" width="96" /><br />*Slot:* `website/public/media/settings-drawer.png`<br />Configure providers, **Autonomy Level**, **Standing Approvals**, and **Paired Devices**. | <img src="web-client/public/mascot/alert-bell.webp" alt="Purrcy Android Floating Bubble" width="96" /><br />*Slot:* `website/public/media/android-floating-bubble.png`<br />Opt-in **Floating Bubble**, **Alarm Reminders**, and **Device Tools** on Android. |

## What makes Purrcy different

- **Private & self-hosted by architecture** — Your Linux **Host Node** owns your **Timeline**, **Memory Entries**, **Rolling Summary**, and isolated **Browser Profile**. Thin **Paired Devices** connect directly to your **Host Node** over `localhost` or your own encrypted tunnel.
- **Proactive, not just reactive** — Schedule deterministic **Reminders** and persistent **Alarm Reminders**, launch asynchronous **Background Tasks** (**Agent Tasks** and **Shell Tasks**), or set up unattended **Routines** triggered by schedules, **Captured Notifications**, **Context Signals** (such as **Saved Places**), or watched folders — silent unless there is something worth reporting.
- **Safe local & phone actions** — Execute local **Tool Runs**, **Device Tools**, **Browser Handoff**, reusable **Skills**, and **MCP Servers** behind deterministic **Approval Gates** and your chosen **Autonomy Level** (`Careful`, `Balanced`, or `Auto`), with **Standing Approvals**, **Turn Grants**, and a **Quarantined Reader** isolating **Untrusted External Content**.
- **Bring your own models** — Connect directly from your **Host Node** to **Anthropic**, **OpenAI**, **Google Gemini**, **OpenRouter**, or local **Ollama**. Mix frontier models for deep reasoning with fast or offline local models for everyday **Turns**, **Routines**, and **Memory Entries**.
- **Companion-first UX** — Switch seamlessly between **Companion Mode** (live **Mascot States**, **Captions**, **Response Box**, **Reading Sheet**, and **Petting**) and full-screen **Chat Mode** (with the **Floating Status Stage**), or ask Purrcy to build interactive **Mini-Apps** synced across every **Paired Device**.

### Bring your own models

Purrcy connects directly from your **Host Node** to the providers you already use — cloud, local, or both:

- **Anthropic** — Claude models with prompt caching and strong tool use
- **OpenAI** — GPT and reasoning models with vision and structured outputs
- **Google Gemini** — Fast multimodal models with generous context windows
- **OpenRouter** — Switch across frontier and open-weight models through one provider key
- **Local Ollama** — Run completely offline on your own Linux GPU or CPU

## Try it in under 5 minutes

Start on your Linux desktop over `localhost` with zero tunnel setup (or follow along with the [3-minute Quick Start video](https://youtu.be/ghNirvE0A70)):

1. **Install Purrcy** *(requires Linux and Python 3.12+)*:

   ```bash
   uv tool install purrcy
   ```

   *(Using pipx? Run `pipx install purrcy` instead.)*

2. **Install and start the Host Node service**:

   ```bash
   purrcy service install
   ```

   *(No `systemd --user`? Run `purrcy start` in the foreground.)*

3. **Generate a one-time Pairing Code**:

   ```bash
   purrcy pair
   ```

4. **Pair and connect a model**:
   Open [https://app.purrcy.ai](https://app.purrcy.ai), enter your **Pairing Code**, and add a provider key (**Anthropic**, **OpenAI**, **Google Gemini**, **OpenRouter**) or connect local **Ollama** in the **Settings Drawer**.

### Pair your phone & explore the docs

Ready to reach your **Host Node** away from your desk or try the opt-in Android app?

- **Linux Quick Start & Tailscale Serve phone pairing:** [purrcy.ai/docs/quick-start/linux](https://purrcy.ai/docs/quick-start/linux)
- **Android Paired Device Preview (signed APK & permissions):** [purrcy.ai/docs/quick-start/android](https://purrcy.ai/docs/quick-start/android)
- **Full documentation — Learn, Guides & Reference:** [purrcy.ai/docs/](https://purrcy.ai/docs/)

## Repository layout

| Path | Description |
| :--- | :--- |
| [`backend/`](./backend/) | Python Linux **Host Node** (`purrcy` on PyPI) |
| [`web-client/`](./web-client/) | Nuxt 4 Web/PWA **Paired Device** hosted at [app.purrcy.ai](https://app.purrcy.ai) |
| [`android/`](./android/) | Opt-in Android **Paired Device** preview (Kotlin / Gradle) |
| [`website/`](./website/) | Combined landing and documentation site at [purrcy.ai](https://purrcy.ai) |
| [`docs/adr/`](./docs/adr/) | Architecture Decision Records alongside [`GLOSSARY.md`](./GLOSSARY.md) |

## Contributing

Contributions are welcome! Before opening a pull request:

- Read [`CONTRIBUTING.md`](./CONTRIBUTING.md) for local dev setup, our transparent and human-owned AI-assisted PR policy, and v1 non-goals.
- Use canonical vocabulary from [`GLOSSARY.md`](./GLOSSARY.md) and check existing architecture decisions in [`docs/adr/`](./docs/adr/).
- Follow our [Code of Conduct](./CODE_OF_CONDUCT.md) (Contributor Covenant v2.1).

## Security

Please **do not** report security vulnerabilities through public GitHub issues. Report them privately via [GitHub Security Advisories](https://github.com/m-anwr/purrcy/security/advisories/new).

See [`SECURITY.md`](./SECURITY.md) for supported versions, disclosure expectations, and Purrcy's plain-English threat model.

## License & Brand

Purrcy's source code is licensed under the [Apache License, Version 2.0](./LICENSE) (Copyright 2026 [Mohamed Anwer](https://anwr.dev)).

**Brand & Mascot Notice:** As detailed in [`NOTICE`](./NOTICE), the `"Purrcy"` name, brand identity, and feline mascot artwork (`web-client/public/mascot/` and `web-client/public/icons/`) remain **all rights reserved**. If you distribute a fork or derivative product, you must rename it and replace the Purrcy mascot and icon artwork.
