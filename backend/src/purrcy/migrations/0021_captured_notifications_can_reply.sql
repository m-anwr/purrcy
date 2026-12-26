-- Track whether a Captured Notification exposes a live free-form RemoteInput reply action (ADR-0020).
ALTER TABLE captured_notifications
    ADD COLUMN can_reply INTEGER NOT NULL DEFAULT 0;
