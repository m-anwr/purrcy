# Sandboxed Pinnable Mini-Apps with Host-Synced Scoped State

Purrcy supports **Mini-Apps**—self-contained interactive HTML/CSS/JS tools built and iterated on via conversation—rendered inside an opaque-origin `<iframe sandbox="allow-scripts">` (no `allow-same-origin`, no Host cookies or auth tokens) with a strict Content Security Policy blocking all external network fetches (`default-src 'none'; connect-src 'none'`). Each **Mini-App** persists its HTML source, one previous-version snapshot (for 1-click undo), and a scoped JSON state blob on the **Host Node** synced across all **Paired Devices**. Inside the sandbox, an injected `window.purrcy` `postMessage` helper (`loadState` / `saveState` / `onStateChange`) talks only to the parent web-client host bridge; **Mini-Apps** cannot call arbitrary **Host Node** APIs, trigger **Turns**, or invoke **Extensions**, while Purrcy's own **Host Node** tools can read and patch a **Mini-App**'s state or update its code in place.

## Considered Options

- **Store Mini-App state only in browser `localStorage`**: Rejected. Opaque-origin sandboxed iframes cannot access `localStorage`, and client-only storage would not sync between the laptop web-client and installed Android Chrome PWA or allow Purrcy to read/patch state from the **Timeline**.
- **Allow external CDN scripts or network `fetch()` inside Mini-Apps**: Rejected. LLM-generated code running with user data should have zero data-exfiltration surface; self-contained inline HTML/CSS/JS also loads instantly and works reliably offline and on mobile.
- **Give Mini-Apps direct access to Host Node tools or Extensions**: Rejected. Expanding the sandbox bridge into an RPC surface for workstation tools or **Extensions** would create a prompt-injection and confused-deputy boundary; conversational **Turns** remain the single authorized path for tool execution.
- **Separate "Canvas" and "Pinned App" concepts**: Rejected. One unified **Mini-App** primitive where `pinned` is a simple boolean flag keeps the mental model, storage, and UI clean.

## Consequences

- **State & code live together on the Host Node**: Editing a **Mini-App** in place updates `html` while preserving `state_json` and saving `previous_html` so a broken LLM edit is reversible in one click.
- **Live cross-device sync**: Updating state via `window.purrcy.saveState()` or via Purrcy's `mini_app_patch_state` tool broadcasts a `mini_app.updated` WebSocket event so open viewers on any **Paired Device** receive the new state immediately.
- **Bounded storage**: HTML source is capped at 256 KB and scoped JSON state at 128 KB per **Mini-App** to keep SQLite and WebSocket payloads fast.
