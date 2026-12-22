# Routines

Ask Purrcy in chat to check something on a schedule. For example:

> Every day at 10 a.m. America/New_York, check `events.ics` in my Scratch Directory and tell me only if I have overlapping events.

Purrcy shows the brief, schedule, time zone, and next run before you approve. To make a scheduled check a daily briefing instead, ask Purrcy to report every time. For a heartbeat-style check, say “every 30 minutes” instead of choosing a time of day. Routines run at least 15 minutes apart.

## What a Routine can check

Routines can read public web sources or one text file you explicitly choose from the Scratch Directory. For a calendar export or task list, put the file there and name it in the request. Purrcy reads the latest copy each run; it does not sync the file for you. Find the directory path in **Settings → Autonomy**.

A Routine cannot sign in, read live private calendar or email accounts, send messages, or change files or events. The contents of a selected file are shared with the model that performs the check; don't select a file containing secrets.

## Reports and controls

Reports appear in the shared Timeline and can use your existing Web Push subscription. Quiet Hours, Presence, and notification limits still apply. Attention-only checks stay quiet when nothing changes. Settings distinguishes **Nothing to report** from a failure or a missed run.

Ask Purrcy to list, reschedule, pause, or delete a Routine. **Settings → Autonomy → Routines** lets you check the next run and last result, pause or resume a Routine, or run it now. A Routine never starts a second run while one is active. If the Host Node was unavailable, it can catch up once for a check less than an hour late.
