-- Track target Paired Device ID for Device Tool runs in Turn Traces (ADR-0019).
ALTER TABLE tool_runs ADD COLUMN device_id TEXT;
