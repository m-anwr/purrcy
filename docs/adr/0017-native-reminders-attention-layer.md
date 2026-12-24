# Native Reminders as a Tool-Agnostic Attention Layer

Purrcy adds a native, Host-owned **Reminder** primitive—covering timed one-offs, simple recurrences (`daily`, `weekly`, `monthly`), and undated open loops—that fires deterministically on the **Host Node** with zero LLM cost and delivers alerts via real-time WebSocket and Web Push **Notifications**. External task, calendar, and note stores remain user-managed through **Extensions** (preserving [ADR-0015](./0015-tool-agnostic-routines-and-scoped-pre-approval.md)), while **Routines** can opt in at creation/edit time to an idempotent `reminder_upsert` tool so any external store can schedule exact-time Purrcy nudges.

## Considered Options

- **Reuse Routines for one-off and recurring reminders**: Rejected. **Routines** spin up an LLM **Agent Task** on a cron schedule, adding token cost, latency, and non-determinism for simple time-based alerts; one-off reminders and undated open loops also do not fit a recurring cron-job abstraction.
- **Store reminders as Memory Entries**: Rejected. **Memory Entries** are durable atomic facts retrieved semantically during a **Turn**; they have no scheduled firing semantics, snooze state, recurrence advancement, or deterministic push delivery.
- **Hardcode two-way sync with Google Tasks / Google Calendar in the Host Node**: Rejected under [ADR-0015](./0015-tool-agnostic-routines-and-scoped-pre-approval.md). Baking a specific vendor's task/calendar API into the **Host Node** breaks tool-agnosticism and forces schema/UI churn whenever the user switches tools.
- **Give all Routines unconditional write access to Reminders**: Rejected. Unattended **Routines** ingest untrusted external data (emails, web pages); gating `reminder_upsert` behind explicit per-Routine opt-in at the `routine_create` / `routine_edit` **Approval Gate** and blocking it once a run ingests **Untrusted Web Content** prevents prompt-injected reminder spam.

## Consequences

- **Notification contract expansion**: **Notification** in `GLOSSARY.md` (and [ADR-0014](./0014-web-push-hints-and-presence-suppression.md)) now points at **Reminder** state in addition to **Timeline** and **Approval Gate** state, while keeping fire-and-forget delivery (no delayed push queue for **Quiet Hours**).
- **Urgency split**: Explicit user-timed **Reminders** are urgent (bypassing **Quiet Hours** and the hourly push cap); Routine-synced / low-priority **Reminders** respect both and surface silently in the **Reminders Drawer** and top-bar badge if suppressed.
- **No Approval Gate for interactive turns**: Interactive `reminder_*` tools mutate only Purrcy's own SQLite state and are one-click reversible via inline **Timeline** cards, so they run without opening an **Approval Gate**.
- **Single-record recurrence**: Completing or dismissing a recurring **Reminder** advances `remind_at` to the next future occurrence (never backfilling multiple missed fires while offline); snoozing delays only the current firing without drifting the recurring cadence.
