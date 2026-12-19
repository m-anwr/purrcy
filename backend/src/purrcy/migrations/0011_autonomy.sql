-- Record how each Tool Run's Approval Gate was decided (ADR-0011).
-- NULL on legacy rows; new rows derive user/rule, later slices add grant/judge origins.
ALTER TABLE tool_runs ADD COLUMN approval_origin TEXT;