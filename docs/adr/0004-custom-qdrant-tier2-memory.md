# Custom embedded Qdrant, local fastembed, and single-pass LiteLLM extraction for Tier 2 memory

Purrcy v1 implements Tier 2 long-term semantic memory as a lightweight custom module (~150–250 LOC) behind a narrow `Tier2MemoryStore` protocol, backed by in-process embedded Qdrant (`AsyncQdrantClient(path=...)`), local CPU `fastembed` (`BAAI/bge-small-en-v1.5`, 384-dim) as the default pinned embedder, and a single-pass structured LiteLLM extraction call (`ADD` / `UPDATE` / `INVALIDATE` / `NOOP`) running on an out-of-band `asyncio.Queue`. Every retrieval and extraction decision is recorded in the **Turn Trace** alongside soft-invalidated **Memory Entries** so memory behavior remains fully inspectable and debuggable without cluttering historical **Timeline** bubbles.

## Considered Options

- **Mem0 (OSS v3)**: Rejected because OSS v3 removed semantic `UPDATE`/`DELETE` in favor of ADD-only + MD5 exact-string deduplication (causing stale facts to accumulate alongside updated ones), ships PostHog telemetry by default, and wraps the exact two libraries (`qdrant-client` + `litellm`) Purrcy already owns directly.
- **Letta (ex-MemGPT)**: Rejected because it is a full stateful agent runtime backed by Postgres + `pgvector` (no Qdrant support) with a TypeScript-only Agent SDK, conflicting with Purrcy's single-process FastAPI + LiteLLM **Host Node**.
- **Zep / Graphiti**: Rejected for v1 because Zep CE is archived, Graphiti requires a graph database (no Qdrant support), and `add_episode` executes 5+ LLM calls (>5–10s), violating Purrcy's `<5s` extraction target and overlapping with deferred Tier 3 graph memory.
- **API-only embeddings tied to the active chat provider**: Rejected because Anthropic provides no embeddings API and switching chat models would cause vector-dimension mismatches against existing Qdrant collections.

## Consequences

- **True semantic updates & soft invalidation in 1 LLM call**: Passing top-8 nearest active **Memory Entries** (with IDs) into a single structured `litellm.acompletion` call resolves additions, updates, and contradictions in ~1–2.5s (well under the `<5s` acceptance target) while preserving `invalidated_at` / `invalidated_reason` for auditability.
- **Zero-config multi-provider safety**: Local `fastembed` works out-of-the-box for all users (including Anthropic-only setups) at ~5–15ms CPU latency and zero embedding API cost; switching to a custom LiteLLM `aembedding` model is an explicit config change that triggers a collection re-index.
- **Debuggable memory decisions**: Every **Turn Trace** records which **Memory Entries** (and scores) were injected into the prompt and which `ADD` / `UPDATE` / `INVALIDATE` / `NOOP` operations the background extractor chose, inspectable via `GET /api/turns/{turn_id}/trace`, **Host Node** logs, and `turn_trace_read`.
- **Clean migration seam**: Because `AsyncQdrantClient(path=...)` shares an identical API with Qdrant server and sits behind `Tier2MemoryStore`, scaling beyond embedded Qdrant's ~20,000-point threshold or swapping backends later requires no orchestrator changes.
