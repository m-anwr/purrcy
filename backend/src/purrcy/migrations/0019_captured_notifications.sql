-- Bounded buffer for Captured Notifications ingested from paired Android devices (ADR-0019).
CREATE TABLE captured_notifications (
    id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL,
    package_name TEXT NOT NULL,
    app_label TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    posted_at TEXT NOT NULL,
    notification_key TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    UNIQUE(device_id, notification_key, posted_at)
);

CREATE INDEX idx_captured_notifications_device_posted
    ON captured_notifications(device_id, posted_at DESC);
