# Caption Stored Beside Full Message Content

**Companion Mode** needs a short **Caption** for its **Response Box** while **Chat Mode**, the **Timeline** and future model context still need the complete assistant reply. An assistant message therefore keeps its full markdown in `content` and stores an optional plain-text `caption` beside it. The model signals a caption by wrapping the first block of a long answer in `<caption>...</caption>`; the **Host Node** extracts that block into `caption`, strips it from `content`, and suppresses it from `token.delta` frames so streaming clients never see the marker. Messages without a caption fall back to `content` in both modes, which keeps old messages and models that ignore the instruction working. Summarizing with a second model call or truncating the stored content were rejected because they either add latency/cost or lose the full reply.

## Consequences

- `caption` is nullable and additive on **Timeline** items and `timeline.message` events; existing clients ignore it.
- Model context, memory extraction and the **Rolling Summary** only ever read `content`, so a caption never duplicates text in later **Turns**.
- Streaming a captioned reply shows nothing until the `<caption>` block closes, then streams the full reply normally.
