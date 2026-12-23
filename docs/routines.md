# Routines

Ask Purrcy in chat to check something on a schedule. For example:

> Every day at 10 a.m. America/New_York, check `events.ics` in my Scratch Directory and tell me only if I have overlapping events.

Purrcy shows the brief, schedule, time zone, next run, and any pre-approved command prefixes or MCP servers on the **Approval Gate** card before you approve. To make a scheduled check a daily briefing instead, ask Purrcy to report every time. For a heartbeat-style check, say “every 30 minutes” instead of choosing a time of day. Routines run at least 15 minutes apart.

## What a Routine can use

Routines are tool-agnostic and read-focused. They never pause for runtime approval and cannot write files or drive the browser. Each Routine can use:

- **Files and Skills:** `file_read` (subject to credential and protected-path blocks) and `skill_load` with your installed **Skills**.
- **Public web:** `web_search` and `web_fetch`. Once a run reads **Untrusted Web Content**, `shell_run`, `file_read`, and **MCP Server** calls are blocked for the rest of that run so untrusted web text cannot steer local tools.
- **Pre-approved shell commands:** Built-in safe workstation commands plus any command prefixes listed in that Routine's `allowed_commands` (approved when creating or editing the Routine). Grants are scoped to that Routine alone—unrelated global **Standing Approvals** are not inherited, and ADR-0011's destructive-command hard floor always applies.
- **Pre-approved MCP servers:** Any tool marked `readOnlyHint: true` from enabled **MCP Servers** listed in that Routine's `allowed_mcp_servers`.

## Reports and controls

Reports appear in the shared Timeline and can use your existing Web Push subscription. Quiet Hours, Presence, and notification limits still apply. Attention-only checks stay quiet when nothing changes. Settings distinguishes **Nothing to report** from a failure or a missed run.

Ask Purrcy to list, edit, reschedule, pause, or delete a Routine. **Settings → Autonomy → Routines** shows each Routine's pre-approved commands and MCP servers, next run, and last result, and lets you pause, resume, delete, or run it now. A Routine never starts a second run while one is active. If the Host Node was unavailable, it can catch up once for a check less than an hour late.
