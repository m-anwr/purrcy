-- Saved Places (Host Setting) and Context Signal triggers on Reminders (ADR-0024).
CREATE TABLE saved_places (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    latitude REAL NOT NULL,
    longitude REAL NOT NULL,
    radius_meters INTEGER NOT NULL DEFAULT 150,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

ALTER TABLE reminders ADD COLUMN context_signal_type TEXT;
ALTER TABLE reminders ADD COLUMN context_signal_target TEXT;
CREATE INDEX idx_reminders_context_signal
    ON reminders (status, context_signal_type, context_signal_target);
