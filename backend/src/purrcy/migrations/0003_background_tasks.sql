-- Background Tasks persistence, nullable tool_runs links, and 'backgrounded' Turn status

CREATE TABLE turns_new (
    turn_id TEXT PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('running', 'completed', 'cancelled', 'error', 'backgrounded')),
    started_at TEXT NOT NULL,
    completed_at TEXT,
    model_provider TEXT,
    model_id TEXT,
    fallback_used INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    latency_ms INTEGER,
    error_code TEXT,
    error_message TEXT,
    memory_trace_json TEXT
);

INSERT INTO turns_new (
    turn_id, status, started_at, completed_at, model_provider, model_id,
    fallback_used, prompt_tokens, completion_tokens, latency_ms,
    error_code, error_message, memory_trace_json
)
SELECT
    turn_id, status, started_at, completed_at, model_provider, model_id,
    fallback_used, prompt_tokens, completion_tokens, latency_ms,
    error_code, error_message, memory_trace_json
FROM turns;

DROP TABLE turns;
ALTER TABLE turns_new RENAME TO turns;

CREATE TABLE IF NOT EXISTS background_tasks (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('agent', 'shell')),
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN (
            'queued',
            'running',
            'awaiting_approval',
            'completed',
            'failed',
            'cancelled',
            'timed_out',
            'interrupted'
        )
    ),
    origin_turn_id TEXT REFERENCES turns(turn_id) ON DELETE SET NULL,
    brief_or_command TEXT NOT NULL,
    working_dir TEXT,
    timeout_seconds REAL,
    model_used TEXT,
    result_summary TEXT,
    output_text TEXT,
    exit_code INTEGER,
    error_message TEXT,
    notification_delivered_at TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT
);

CREATE TABLE tool_runs_new (
    tool_run_id TEXT PRIMARY KEY,
    turn_id TEXT REFERENCES turns(turn_id) ON DELETE CASCADE,
    background_task_id TEXT REFERENCES background_tasks(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    tool_name TEXT NOT NULL,
    args_json TEXT NOT NULL,
    approval_status TEXT NOT NULL CHECK (approval_status IN ('auto', 'approved', 'rejected', 'expired')),
    approval_id TEXT,
    exit_code INTEGER,
    duration_ms INTEGER,
    output_text TEXT,
    truncated INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

INSERT INTO tool_runs_new (
    tool_run_id, turn_id, background_task_id, ordinal, tool_name, args_json,
    approval_status, approval_id, exit_code, duration_ms,
    output_text, truncated, created_at
)
SELECT
    tool_run_id, turn_id, NULL, ordinal, tool_name, args_json,
    approval_status, approval_id, exit_code, duration_ms,
    output_text, truncated, created_at
FROM tool_runs;

DROP TABLE tool_runs;
ALTER TABLE tool_runs_new RENAME TO tool_runs;

CREATE INDEX IF NOT EXISTS idx_background_tasks_status ON background_tasks(status);
CREATE INDEX IF NOT EXISTS idx_background_tasks_created_at ON background_tasks(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tool_runs_turn_id ON tool_runs(turn_id);
CREATE INDEX IF NOT EXISTS idx_tool_runs_background_task_id ON tool_runs(background_task_id);
