-- Sandboxed Pinnable Mini-Apps (ADR-0018)
CREATE TABLE mini_apps (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    icon TEXT NOT NULL DEFAULT 'sparkles',
    html TEXT NOT NULL,
    previous_html TEXT,
    state_json TEXT NOT NULL DEFAULT '{}',
    pinned INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX mini_apps_pinned_updated ON mini_apps(pinned DESC, updated_at DESC);

ALTER TABLE timeline_messages ADD COLUMN mini_app_cards_json TEXT;
