-- Alarm Reminders & Escalation (ADR-0023)
ALTER TABLE reminders
    ADD COLUMN alert_mode TEXT NOT NULL DEFAULT 'notification'
    CHECK (alert_mode IN ('notification', 'alarm'));

ALTER TABLE reminders
    ADD COLUMN escalate_every_minutes INTEGER NOT NULL DEFAULT 5
    CHECK (escalate_every_minutes >= 1 AND escalate_every_minutes <= 60);

ALTER TABLE reminders
    ADD COLUMN max_escalation_minutes INTEGER NOT NULL DEFAULT 60
    CHECK (max_escalation_minutes >= 5 AND max_escalation_minutes <= 240);

ALTER TABLE reminders
    ADD COLUMN escalation_started_at TEXT;

ALTER TABLE reminders
    ADD COLUMN escalation_count INTEGER NOT NULL DEFAULT 0;
