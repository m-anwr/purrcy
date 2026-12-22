# Routines

Ask Purrcy in chat to check something on a schedule. For example:

> Every day at 10 a.m. America/New_York, check `events.ics` in my Scratch Directory and tell me only if I have overlapping events.

Purrcy shows the brief, schedule, time zone, and next run before you approve. To make a scheduled check a daily briefing instead, ask Purrcy to report every time. For a heartbeat-style check, say “every 30 minutes” instead of choosing a time of day. Routines run at least 15 minutes apart.

## What a Routine can check

Use chat to choose one source mode:

- **Google Workspace:** Ask to check Gmail, Google Calendar, Google Tasks, Drive, or other Workspace data. Purrcy discovers available commands dynamically from the installed `gwscli` and exposes only commands it marks read-only (`readOnlyHint: true`). It cannot send email, change events, complete tasks, or run shell commands. Run `gwscli auth status` to check authorization; use `gwscli auth login` if a source needs access.
- **Scratch file:** Name one text, Markdown, ICS, CSV, or JSON file in the Scratch Directory. For a calendar export or task list, put it there first. Purrcy reads the latest copy each run; it does not sync the file for you. Find the directory path in **Settings → Autonomy**.
- **Public web:** With neither of those selected, a Routine can use `web_search` and `web_fetch`.

Workspace and Scratch-file Routines do not get public web tools, and workspace Routines do not get shell or file tools. This keeps untrusted public content away from private mail and calendar data. The contents of a selected file or Workspace response are given to the model that performs the check; don't select a file containing secrets.

## Reports and controls

Reports appear in the shared Timeline and can use your existing Web Push subscription. Quiet Hours, Presence, and notification limits still apply. Attention-only checks stay quiet when nothing changes. Settings distinguishes **Nothing to report** from a failure or a missed run.

Ask Purrcy to list, reschedule, pause, or delete a Routine. **Settings → Autonomy → Routines** lets you check the next run and last result, pause or resume a Routine, or run it now. A Routine never starts a second run while one is active. If the Host Node was unavailable, it can catch up once for a check less than an hour late.
