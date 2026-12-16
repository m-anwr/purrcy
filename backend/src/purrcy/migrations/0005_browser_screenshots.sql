-- Add on-demand browser screenshot metadata column to tool_runs (never base64 blobs).
ALTER TABLE tool_runs ADD COLUMN screenshot_meta_json TEXT;
