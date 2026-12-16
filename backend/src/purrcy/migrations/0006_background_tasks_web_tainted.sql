-- Persist per-task web-taint state so reactive follow-up Turns inherit taint from web-tainted Agent Tasks.
ALTER TABLE background_tasks ADD COLUMN web_tainted INTEGER NOT NULL DEFAULT 0;
