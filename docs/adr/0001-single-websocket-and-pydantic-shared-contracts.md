# Single WebSocket transport and Pydantic-exported /shared contracts

Purrcy v1 uses a single WebSocket (`/ws/agent`) for all real-time bidirectional traffic (prompt submission, **Status Events**, token streaming, **Approval Gate** prompts/responses, and keepalives) alongside REST for non-streaming **Timeline** history, settings, health, and file uploads, rather than splitting token streaming onto SSE. All wire models are authored in Pydantic v2 on the **Host Node** and exported deterministically into `/shared/openapi.json` (with WebSocket discriminated-union schemas attached under `components.schemas`) plus `/shared/ws-events.schema.json`, allowing `/web-client` to generate TypeScript types via `@hey-api/openapi-ts` and future `purrcy-android` to generate Kotlin models from the same artifacts.

## Considered Options

- **Dual SSE + WebSocket** (sketched in `docs/requirements.md`): Rejected because splitting token streaming and **Status Events** across two connections introduces cross-channel ordering races around **Floating Status Stage** dismissal, doubles auth and reconnect/watchdog logic, and adds connection overhead over Cloudflare Tunnel.
- **Spec-first TypeSpec (`.tsp`) in `/shared/`**: Rejected because adding a separate schema DSL and Python codegen step trades away FastAPI's native Pydantic ergonomics for a single-user repo with one Python backend.
- **Separate OpenAPI + AsyncAPI 3.x + Modelina**: Rejected to avoid maintaining two spec formats and two codegen toolchains for a single WebSocket endpoint.

## Consequences

- Client and server share one ordered event stream per connection, so the first `token.delta` deterministically triggers the `completed` (1.2s) **Floating Status Stage** dismissal.
- A single **Turn** may emit intermediate assistant `timeline.message` events (with `is_final: false`) when buffered text is finalized before an **Approval Gate** opens; clients only clear active **Turn** state when a final (`is_final: true`) assistant `timeline.message` arrives.
- A CI/export check must verify that committed `/shared/` schemas stay in sync with the backend Pydantic v2 models.
