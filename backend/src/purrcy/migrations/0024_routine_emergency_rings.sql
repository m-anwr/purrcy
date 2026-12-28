-- Durable per-routine cooldown tracking for unattended emergency alarm rings (ADR-0024).
CREATE TABLE routine_emergency_rings (
    routine_id TEXT PRIMARY KEY,
    rang_at TEXT NOT NULL
);
