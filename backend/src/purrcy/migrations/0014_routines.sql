CREATE TABLE routines (
    id TEXT PRIMARY KEY,
    definition TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    next_run_at TEXT,
    last_run_at TEXT,
    last_outcome TEXT CHECK (last_outcome IN ('running', 'nothing', 'report', 'failed', 'missed')),
    last_error TEXT,
    consecutive_errors INTEGER NOT NULL DEFAULT 0,
    carry_over TEXT NOT NULL DEFAULT '',
    dedupe_key TEXT
);

CREATE INDEX routines_due ON routines(next_run_at) WHERE enabled = 1;

ALTER TABLE background_tasks ADD COLUMN routine_id TEXT;
ALTER TABLE background_tasks ADD COLUMN routine_report INTEGER NOT NULL DEFAULT 0;
ALTER TABLE background_tasks ADD COLUMN routine_urgency TEXT NOT NULL DEFAULT 'normal';
