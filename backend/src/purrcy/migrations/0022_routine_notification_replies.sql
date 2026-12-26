-- Durable per-(routine, notification_key) cooldown tracking for unattended Routine replies (ADR-0020).
CREATE TABLE routine_notification_replies (
    routine_id TEXT NOT NULL,
    notification_key TEXT NOT NULL,
    replied_at TEXT NOT NULL,
    PRIMARY KEY (routine_id, notification_key)
);
