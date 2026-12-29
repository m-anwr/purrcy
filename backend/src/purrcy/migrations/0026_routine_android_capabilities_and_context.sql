-- Routine-scoped Android capabilities, opt-in personal context, and optional device targeting (ADR-0025).
ALTER TABLE routines ADD COLUMN allowed_android_capabilities_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE routines ADD COLUMN allow_memory_context INTEGER NOT NULL DEFAULT 0;
ALTER TABLE routines ADD COLUMN device_id TEXT;
