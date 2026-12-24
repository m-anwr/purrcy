-- Native Reminders & Proactive Attention Layer (ADR-0017)
CREATE TABLE reminders (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'dismissed')),
    remind_at TEXT,
    snoozed_until TEXT,
    recurrence TEXT CHECK (recurrence IS NULL OR recurrence IN ('daily', 'weekly', 'monthly')),
    priority TEXT NOT NULL DEFAULT 'urgent' CHECK (priority IN ('urgent', 'normal')),
    source TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user', 'assistant', 'routine')),
    source_ref TEXT,
    last_fired_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE INDEX reminders_open_due
    ON reminders(COALESCE(snoozed_until, remind_at))
    WHERE status = 'open' AND COALESCE(snoozed_until, remind_at) IS NOT NULL;

CREATE UNIQUE INDEX reminders_source_ref_unique
    ON reminders(source_ref)
    WHERE source_ref IS NOT NULL;

ALTER TABLE timeline_messages ADD COLUMN reminder_cards_json TEXT;
