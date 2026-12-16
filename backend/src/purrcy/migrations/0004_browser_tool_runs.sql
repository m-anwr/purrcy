-- Add structured browser metadata column to tool_runs for Turn Trace and Background Task drawers.
ALTER TABLE tool_runs ADD COLUMN browser_meta_json TEXT;
