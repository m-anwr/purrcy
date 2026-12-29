# Routines

Ask Purrcy in chat to check something on a schedule or when an event occurs. For example:

> Every day at 10 a.m. America/New_York, check `events.ics` in my Scratch Directory and tell me only if I have overlapping events.

Before creating or editing a **Routine**, Purrcy opens an **Approval Gate** card showing the brief, trigger/schedule, time zone, next-run preview, and every pre-approved grant—including `allowed_commands`, `allowed_mcp_servers`, `allowed_android_capabilities`, `allow_memory_context`, pinned `device_id`, **Reminder** / **Alarm Reminder** / emergency ring opt-ins, and notification auto-reply rules. To make a scheduled check a daily briefing instead, ask Purrcy to report every time (`report_mode: "always"`). For a heartbeat-style check, say “every 30 minutes” instead of choosing a time of day. Scheduled **Routines** run at least 15 minutes apart.

## Triggers

Each **Routine** uses one trigger mode:

- **Schedule:** `cron` (with an IANA time zone) or `interval_minutes` (minimum 15 minutes).
- **Android & Host events (ADR-0020 / ADR-0024):**
  - `notification_trigger` — fires on a matching **Captured Notification** from an allowlisted Android app.
  - `sms_trigger` — fires on an incoming Android SMS (optionally filtered by sender).
  - `missed_call_trigger` — fires on an Android missed call (optionally filtered by number).
  - `context_signal_trigger` — fires on a trusted OS or sensor **Context Signal** (such as entering or leaving a **Saved Place**, connecting a Bluetooth device, or call state transitions).
  - `watched_folder_trigger` — fires when a file appears in a watched folder on the **Host Node**.

## What a Routine can use

**Routines** are tool-agnostic and read-focused. They never pause for runtime approval and cannot write files or drive the browser. Depending on what you approve at its **Approval Gate**, a **Routine** can use:

- **Files and Skills:** `file_read` (subject to credential and protected-path blocks) and `skill_load` with your installed **Skills**.
- **Public web:** `web_search` and `web_fetch`.
- **Pre-approved shell commands (`allowed_commands`):** Built-in safe workstation commands plus any command prefixes listed in that **Routine**'s `allowed_commands`. Grants are scoped to that **Routine** alone—unrelated global **Standing Approvals** are not inherited, and ADR-0011's destructive-command hard floor always applies.
- **Pre-approved MCP servers (`allowed_mcp_servers`):** Any tool marked `readOnlyHint: true` from enabled **MCP Servers** listed in that **Routine**'s `allowed_mcp_servers`.
- **Scoped Android capabilities (`allowed_android_capabilities`) and `device_id`:** **Routines** default to `[]` (no implicit Android tool access). To read from your phone during a run, the **Routine** must explicitly declare the needed capabilities at its **Approval Gate**:
  - `notifications` → `captured_notifications_list`, `captured_notifications_search`
  - `device_status` → `android_device_status`
  - `location` → `android_get_location`
  - `calendar` → `android_read_calendar`
  - `contacts` → `android_read_contacts`
  - `sms` → `android_read_sms`
  - `call_log` → `android_read_call_log`

  Event-triggered **Routines** still receive their triggering event payload automatically without extra capability grants. In multi-device setups, an optional `device_id` pins the **Routine**'s Android **Device Tool** calls to one **Paired Device** (when omitted, Purrcy auto-targets when a single Android **Paired Device** is paired).
- **Opt-in personal context (`allow_memory_context`):** Defaults to `false`. When enabled at the **Approval Gate**, the **Host Node** injects the current **Rolling Summary** plus a compact recent **Timeline** digest into the run and exposes read-only `memory_search` for active **Memory Entries**. **Routines** can never write or delete **Memory Entries**.
- **Reminders and scoped actions:** **Routines** can inspect open **Reminders** via `reminder_list`. With explicit opt-in at the **Approval Gate**, a **Routine** can also create or update idempotent **Reminders** (`allow_reminders`), schedule escalating **Alarm Reminders** (`allow_alarm_reminders`), trigger a bounded immediate alarm ring (`allow_emergency_ring`), or send scoped notification replies (`allowed_reply_rules`).
- **Carry-over state (`carry_over`):** Each **Routine** can persist a bounded `carry_over` note (up to 2,000 characters) between runs so attention-only sweeps remember what they already reported and avoid duplicate nudges.

## Quarantined Reader and Untrusted External Content

Tool-fetched **Untrusted External Content** in **Routines**—`captured_notifications_list`/`search`, `android_read_sms`, externally-organized `android_read_calendar` events, and `web_fetch`—passes through the **Host Node**'s locked-down, tool-less **Quarantined Reader** before entering the main **Routine** context. The **Quarantined Reader** extracts strict structured JSON facts and flags suspected prompt injection, while the **Host Node** attaches verified metadata (such as `notification_id`, `app_label`, sender, timestamps, or URL) outside the LLM pass.

- **Clean runs preserve full freedom:** When every item is clean and validates, the run is **not** marked tainted—so the **Routine** keeps full freedom across all of its pre-approved tools (`shell_run`, `file_read`, **MCP Servers**, `reminder_upsert`, and `web_*`) in any order.
- **Fail-closed taint:** If any item is flagged for suspected prompt injection, or if the **Quarantined Reader** times out, errors, or returns invalid JSON, the suspicious item is redacted/dropped and the run immediately fails closed (`web_tainted = true`), blocking `shell_run`, `file_read`, **MCP Servers**, `reminder_upsert`, and `web_*` for the remainder of that run.
- **Single-purpose event triggers:** Event-triggered **Routines** (`notification_trigger`, `sms_trigger`, `watched_folder_trigger`) continue receiving their verbatim triggering payload directly on the existing tainted-start path without an extra reader pass.

## Best-effort offline sweeps

If a pinned or auto-targeted Android **Paired Device** is offline or unreachable during a multi-source sweep, live Android **Device Tools** return a structured offline error after timeout. Rather than failing the whole run, the **Routine** performs a best-effort partial sweep across reachable **Host Node** sources—such as local mail, **Reminders**, cached **Captured Notifications**, and opt-in personal context—and mentions the unreachable phone only when relevant.

## Reports and controls

Reports appear in the shared **Timeline** and can use your existing **Push Subscription**. **Quiet Hours**, **Presence**, and **Notification** limits still apply. Attention-only checks stay quiet when nothing changes. Settings distinguishes **Nothing to report** from a failure or a missed run.

Ask Purrcy to list, edit, reschedule, pause, or delete a **Routine**. **Settings → Autonomy → Routines** shows each **Routine**'s trigger, pre-approved commands and **MCP Servers**, scoped Android capabilities, personal context access, pinned `device_id`, alert and auto-reply badges, next run, and last result, and lets you pause, resume, delete, or run it now. A **Routine** never starts a second run while one is active. If the **Host Node** was unavailable, a scheduled check can catch up once if it is less than an hour late.
