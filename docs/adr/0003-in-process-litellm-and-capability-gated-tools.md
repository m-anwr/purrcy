# In-process LiteLLM Router, capability-tiered Approval Gate, and Turn Trace separation

> The Approval Gate policy in this ADR is amended by [ADR-0011](./0011-autonomy-levels-and-layered-approval-policy.md) (Autonomy Levels, path zones, grants, and the Approval Judge). The capability tiers below remain the base layer; the Router and Turn Trace decisions are unchanged.

The FastAPI **Host Node** embeds the LiteLLM Python SDK (`litellm.Router` + `acompletion`) directly in-process rather than running a separate LiteLLM Proxy daemon, injecting provider API keys from `SecretStore` at runtime and rebuilding the `Router` when settings or keys change. Local tool execution uses a default-safe capability-tier **Approval Gate** policy—read-only inspection tools run autonomously while filesystem writes and arbitrary shell commands pause for explicit user confirmation (with an optional user-configured safe-command allowlist)—instead of a command denylist. To honor clean historical **Timeline** bubbles while keeping failures easy to diagnose for both the user and Purrcy itself, every **Turn** persists a separate **Turn Trace** (model/fallback metadata, errors, and ordered **Tool Runs**) exposed over REST and readable by Purrcy via a read-only `turn_trace_read` tool.

## Considered Options

- **Standalone LiteLLM Proxy server**: Rejected because it adds a second local daemon, port, and secret-sync boundary on a single-user workstation with no multi-tenant benefit.
- **Chat slash commands (`/model`) or natural-language model switching**: Deferred in v1; selecting provider → model in the Settings UI is deterministic, avoids polluting **Timeline** history, and leaves room for per-role model routing (`chat`, `utility`, `summarization`, `memory_extraction`) as a future Settings expansion.
- **Denylist-based shell auto-approval**: Rejected because command denylists (`rm`, `sudo`, etc.) are trivially bypassed on bare-metal Linux; default-safe capability tiers protect the host without slowing down read-only context gathering.
- **Approve-everything tool policy**: Rejected because prompting on every `file_read` or `file_list` creates unnecessary friction during routine assistance.
- **Backend-only logs with no Turn Trace API or self-inspection**: Rejected because users need easy troubleshooting from web/mobile clients and Purrcy needs structured access to recent failures to explain or fix them.

## Consequences

- Model routing is stored as an extensible role map (`chat` required; optional per-role overrides inherit from `chat` when unset) plus an ordered fallback chain, keeping v1 UI simple while supporting per-aspect models later without schema breakage.
- Pending **Approval Gates** resolve sequentially one-by-one (matching the single `pending_approval` slot in `session.snapshot`), feed user rejections back to the LLM so the **Turn** can recover gracefully, and auto-expire after 5 minutes so the serialized **Turn** queue cannot wedge.
- Historical **Timeline** bubbles stay strictly free of tool logs while `GET /api/turns/{turn_id}/trace`, structured **Host Node** JSON logs, and `turn_trace_read` provide full observability.
