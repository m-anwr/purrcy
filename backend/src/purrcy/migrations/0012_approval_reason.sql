-- Store the Approval Judge's one-line reason on judge-decided Tool Runs (ADR-0011).
ALTER TABLE tool_runs ADD COLUMN approval_reason TEXT;