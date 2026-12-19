-- Anonymous web fetch cache and per-domain preferred fetch tier memory.
CREATE TABLE IF NOT EXISTS web_fetch_cache (
    canonical_url TEXT PRIMARY KEY,
    final_url TEXT NOT NULL,
    status TEXT NOT NULL,
    tier INTEGER NOT NULL,
    title TEXT,
    text TEXT NOT NULL,
    hint TEXT,
    needs_handoff INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS web_domain_tier (
    domain TEXT PRIMARY KEY,
    preferred_tier INTEGER NOT NULL DEFAULT 0,
    consecutive_tier3_successes INTEGER NOT NULL DEFAULT 0,
    tier3_blocked_until TEXT,
    updated_at TEXT NOT NULL
);
