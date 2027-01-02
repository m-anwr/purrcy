# Purrcy Host Node

**Purrcy** is a proactive, private AI companion that runs continuously on your workstation (**Host Node** — Linux, Apple Silicon macOS, or Windows via WSL2; primary CI target is Linux) and pairs with the Web/PWA client at [app.purrcy.ai](https://app.purrcy.ai) or the opt-in Android **Paired Device** preview.

- **Website & Docs:** [purrcy.ai](https://purrcy.ai) · [purrcy.ai/docs/](https://purrcy.ai/docs/)
- **Source Code:** [github.com/m-anwr/purrcy](https://github.com/m-anwr/purrcy)
- **Web/PWA Client:** [app.purrcy.ai](https://app.purrcy.ai)

## Quick Start

1. Install the **Host Node** CLI *(requires Python 3.12+ on Linux, Apple Silicon macOS, or Windows via WSL2)*:

   ```bash
   uv tool install purrcy
   ```

   *(Or with pipx: `pipx install purrcy`.)*

2. Install and start the user background service (`systemd --user` on Linux, `launchd` on macOS):

   ```bash
   purrcy service install
   ```

   *(On WSL2 or minimal Linux setups without `systemd --user`, run `purrcy start` in the foreground.)*

3. Generate a one-time **Pairing Code**:

   ```bash
   purrcy pair
   ```

4. Open [app.purrcy.ai](https://app.purrcy.ai), enter the **Pairing Code**, and add your preferred LLM provider key (Anthropic, OpenAI, Google Gemini, OpenRouter) or connect local Ollama in the **Settings Drawer**.

For remote phone pairing (Tailscale Serve), WSL2/headless encrypted vault setup, browser automation, **Routines**, **Skills**, and **MCP Servers**, see the full documentation at [purrcy.ai/docs/](https://purrcy.ai/docs/).

## License

Licensed under the [Apache License, Version 2.0](https://github.com/m-anwr/purrcy/blob/master/LICENSE). The "Purrcy" name and mascot artwork remain all rights reserved (see [NOTICE](https://github.com/m-anwr/purrcy/blob/master/NOTICE)).
