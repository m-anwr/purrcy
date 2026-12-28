"""Fast and slow tests for Tier 2 semantic memory, extraction queue, and Memory REST API."""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

import pytest
from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMStreamItem, LLMTextDelta
from purrcy.secrets import InMemorySecretStore
from purrcy.tier2_memory import (
    EXTRACTION_SYSTEM_PROMPT,
    VALID_CATEGORIES,
    FastEmbedEmbedder,
    QdrantTier2MemoryStore,
    scrub_memory_text,
)


class DeterministicHashEmbedder:
    """Fast deterministic embedder using hashed token bag-of-words vectors."""

    def __init__(self, *, model_name: str = "fake/hash-v1", dim: int = 32) -> None:
        self.model_name = model_name
        self.dimension = dim
        self.embed_calls: int = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls += 1
        vectors: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dimension
            tokens = re.findall(r"[a-z0-9]+", text.lower())
            if not tokens:
                vec[0] = 1.0
            else:
                for tok in tokens:
                    idx = sum(ord(ch) * (i + 1) for i, ch in enumerate(tok)) % self.dimension
                    vec[idx] += 1.0
                norm = math.sqrt(sum(v * v for v in vec)) or 1.0
                vec = [v / norm for v in vec]
            vectors.append(vec)
        return vectors


def test_scrub_memory_text_blocks_secrets_and_counts_redactions() -> None:
    scrubbed, count = scrub_memory_text(
        "My OpenAI key is sk-proj-abcdef1234567890xyz and GitHub token "
        "ghp_1234567890abcdefghij123456"
    )
    assert "sk-proj-" not in scrubbed
    assert "ghp_" not in scrubbed
    assert "[REDACTED]" in scrubbed
    assert count >= 2

    pw_scrubbed, pw_count = scrub_memory_text("Database password is SuperSecretPassword99!")
    assert "SuperSecretPassword99!" not in pw_scrubbed
    assert pw_count >= 1

    clean_text, clean_count = scrub_memory_text("User prefers Arch Linux and Neovim.")
    assert clean_text == "User prefers Arch Linux and Neovim."
    assert clean_count == 0


def test_extraction_prompt_defines_categories_and_person_splitting() -> None:
    """Regression: the first mention of the user's manager was stored only as a `fact`
    (turn_404570776bb04690) because the prompt never defined the categories or told the
    extractor to split people out of event turns. Real-model behavior is verified by
    replaying recorded Turns against the live extraction model; this test pins the
    prompt guidance that drives it.
    """
    prompt = EXTRACTION_SYSTEM_PROMPT
    for category in sorted(VALID_CATEGORIES):
        assert re.search(rf'"{category}":\s+\S', prompt), f"missing definition for {category}"
    lower = prompt.lower()
    assert 'add a "person" entry' in lower
    assert "identified by role" in lower
    assert "one entry = one subject" in lower


@pytest.mark.asyncio
async def test_qdrant_store_crud_soft_invalidation_and_secret_scrubbing(tmp_path: Path) -> None:
    embedder = DeterministicHashEmbedder()
    store = QdrantTier2MemoryStore(qdrant_dir=tmp_path / "qdrant", embedder=embedder)
    await store.open()
    try:
        entry, redactions = await store.add_entry(
            text="User prefers dark mode and Neovim.",
            category="preference",
            source_turn_id="turn_001",
        )
        assert entry is not None
        assert redactions == 0
        assert entry.active is True
        assert entry.category == "preference"
        assert entry.source_turn_id == "turn_001"
        assert entry.invalidated_at is None
        assert entry.invalidated_reason is None

        # Secret scrubbing prevents raw API keys from being persisted
        secret_entry, secret_redactions = await store.add_entry(
            text="Deploy key is sk-proj-secretvalue1234567890 for staging",
            category="project",
            source_turn_id="turn_002",
        )
        assert secret_redactions >= 1
        assert secret_entry is not None
        assert "sk-proj-secretvalue1234567890" not in secret_entry.text

        # Pure-secret entry is dropped completely
        dropped, dropped_redactions = await store.add_entry(
            text="sk-proj-onlysecretvalue1234567890",
            category="fact",
            source_turn_id="turn_003",
        )
        assert dropped is None
        assert dropped_redactions >= 1

        # Search finds active entry
        hits = await store.search("dark mode Neovim", limit=8, score_threshold=0.35)
        assert any(h.id == entry.id for h in hits)
        assert all(h.active for h in hits)

        # Update re-embeds and updates text
        updated, upd_redactions = await store.update_entry(
            entry.id,
            text="User switched to Helix editor and dark mode.",
            category="preference",
        )
        assert updated is not None
        assert upd_redactions == 0
        assert updated.text == "User switched to Helix editor and dark mode."
        assert updated.updated_at >= entry.updated_at

        # Soft-invalidation hides from default search & list, but visible with include_invalidated
        invalidated = await store.invalidate_entry(entry.id, reason="User asked to forget editor")
        assert invalidated is not None
        assert invalidated.active is False
        assert invalidated.invalidated_at is not None
        assert invalidated.invalidated_reason == "User asked to forget editor"

        active_hits = await store.search("Helix editor dark mode", limit=8, score_threshold=0.35)
        assert all(h.id != entry.id for h in active_hits)

        active_list, active_total = await store.list_entries(include_invalidated=False)
        assert active_total == len(active_list)
        assert all(item.id != entry.id for item in active_list)

        all_list, all_total = await store.list_entries(include_invalidated=True)
        assert all_total == len(all_list)
        found = next(item for item in all_list if item.id == entry.id)
        assert found.active is False
        assert found.invalidated_reason == "User asked to forget editor"
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_qdrant_store_reindexes_on_embedding_model_or_dimension_change(
    tmp_path: Path,
) -> None:
    qdrant_dir = tmp_path / "qdrant"
    embedder_v1 = DeterministicHashEmbedder(model_name="fake/model-v1", dim=16)
    store_v1 = QdrantTier2MemoryStore(qdrant_dir=qdrant_dir, embedder=embedder_v1)
    await store_v1.open()
    try:
        e1, _ = await store_v1.add_entry(
            text="User lives in Helsinki.",
            category="fact",
            source_turn_id="turn_a",
        )
        e2, _ = await store_v1.add_entry(
            text="User used to use Vim.",
            category="preference",
            source_turn_id="turn_b",
        )
        assert e1 is not None and e2 is not None
        await store_v1.invalidate_entry(e2.id, reason="Switched editor")
    finally:
        await store_v1.close()

    # Re-open with a different model and vector dimension -> triggers automatic re-index
    embedder_v2 = DeterministicHashEmbedder(model_name="openai/text-embedding-3-small", dim=64)
    store_v2 = QdrantTier2MemoryStore(qdrant_dir=qdrant_dir, embedder=embedder_v2)
    await store_v2.open()
    try:
        reindexed = await store_v2.ensure_embedding_index()
        assert reindexed is True

        # Second check should be a no-op
        reindexed_again = await store_v2.ensure_embedding_index()
        assert reindexed_again is False

        # Both active and invalidated entries survived re-index with exact IDs and payloads
        all_entries, total_entries = await store_v2.list_entries(include_invalidated=True)
        assert total_entries == len(all_entries)
        by_id = {item.id: item for item in all_entries}
        assert e1.id in by_id
        assert by_id[e1.id].text == "User lives in Helsinki."
        assert by_id[e1.id].active is True
        assert e2.id in by_id
        assert by_id[e2.id].active is False
        assert by_id[e2.id].invalidated_reason == "Switched editor"

        # Search works at the new 64-dim vector size
        hits = await store_v2.search("Helsinki", limit=5, score_threshold=0.35)
        assert any(h.id == e1.id for h in hits)
    finally:
        await store_v2.close()


class _ScriptedMemoryLLMRouter:
    """Fake ToolCapableLLMRouter with scripted memory_extraction responses and optional delay."""

    def __init__(
        self,
        *,
        extraction_handler: Callable[[list[dict[str, Any]]], str] | None = None,
        extraction_delay_seconds: float = 0.0,
        fail_first_extraction: bool = False,
        default_reply: str = "Got it!",
    ) -> None:
        self._extraction_handler = extraction_handler
        self._extraction_delay_seconds = extraction_delay_seconds
        self._fail_first_extraction = fail_first_extraction
        self._failed_once = False
        self._default_reply = default_reply
        self.chat_calls: list[list[dict[str, Any]]] = []
        self.extraction_calls: list[list[dict[str, Any]]] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        if role == "memory_extraction":
            self.extraction_calls.append(list(messages))
            if self._extraction_delay_seconds > 0:
                await asyncio.sleep(self._extraction_delay_seconds)
            if self._fail_first_extraction and not self._failed_once:
                self._failed_once = True
                raise RuntimeError("transient extraction failure")
            if self._extraction_handler is not None:
                return self._extraction_handler(messages)
            return json.dumps({"operations": [{"op": "NOOP", "reason": "nothing new"}]})
        return "Summary text."

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        self.chat_calls.append(list(messages))
        yield self._default_reply

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        self.chat_calls.append(list(messages))
        yield LLMTextDelta(delta=self._default_reply)
        yield LLMStepMetadata(model_provider="openai", model_id="openai/gpt-4o")

def _build_deps(home: Path, llm_router: Any, embedder: Any) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=llm_router,
        embedder=embedder,
        secret_store=InMemorySecretStore(),
        env={"PURRCY_HOME": str(home)},
    )


def _pair_device(client: Any, app: Any) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": "Test Device"})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _recv_until(
    ws: Any, predicate: Callable[[dict[str, Any]], bool], limit: int = 40
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _ in range(limit):
        ev = cast(dict[str, Any], ws.receive_json())
        events.append(ev)
        if predicate(ev):
            return events
    raise AssertionError(f"Condition not met within {limit} WS events: {events!r}")


def _send_turn(
    ws: Any, client_msg_id: str, text: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ws.send_json({"type": "prompt.send", "client_msg_id": client_msg_id, "text": text})
    events = _recv_until(
        ws,
        lambda ev: ev.get("type") == "timeline.message" and ev.get("role") == "assistant",
    )
    return events, events[-1]


def test_turn_retrieval_async_extraction_trace_and_memory_rest_api(tmp_path: Path) -> None:
    def _extract(messages: list[dict[str, Any]]) -> str:
        user_msg = str(messages[-1].get("content", ""))
        if "I run Arch Linux" in user_msg:
            return json.dumps(
                {
                    "operations": [
                        {
                            "op": "ADD",
                            "text": (
                                "User runs Arch Linux with Hyprland and secret "
                                "sk-proj-abcdef1234567890"
                            ),
                            "category": "fact",
                            "reason": "User stated their Linux setup",
                        }
                    ]
                }
            )
        return json.dumps({"operations": [{"op": "NOOP", "reason": "no new facts"}]})

    router = _ScriptedMemoryLLMRouter(extraction_handler=_extract, fail_first_extraction=True)
    embedder = DeterministicHashEmbedder()
    app = create_app(deps=_build_deps(tmp_path / "home", router, embedder))

    with TestClient(app) as raw_client:
        client: Any = cast(Any, raw_client)
        token = _pair_device(client, app)
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent") as ws:
            assert client.portal is not None
            ws.send_json({"type": "auth.hello", "token": token})
            _recv_until(ws, lambda ev: ev.get("type") == "session.snapshot")

            # Turn 1: emits initial Thinking ("Searching context..."), retries once, scrubs secret
            events1, asst1 = _send_turn(
                ws, "cid_m_1", "I run Arch Linux with Hyprland on my desktop."
            )
            status_events = [e for e in events1 if e.get("type") == "status.update"]
            assert any(
                e["mascot_state"] == "thinking" and e["stage_text"] == "Searching context..."
                for e in status_events
            )
            client.portal.call(app.state.tier2_extractor.drain, 5.0)

            # Inspect Turn 1 trace -> extraction completed with 1 ADD and 1 scrubber redaction
            trace1_resp = client.get(f"/api/turns/{asst1['turn_id']}/trace", headers=headers)
            assert trace1_resp.status_code == 200
            trace1 = trace1_resp.json()
            mem_trace1 = trace1["memory_trace"]
            assert mem_trace1["extraction"]["status"] == "completed"
            assert mem_trace1["extraction"]["scrubber_redactions"] >= 1
            assert len(mem_trace1["extraction"]["operations"]) == 1
            op1 = mem_trace1["extraction"]["operations"][0]
            assert op1["op"] == "ADD"
            assert op1["target_id"] is not None
            assert "sk-proj-" not in op1["text"]
            memory_id = op1["target_id"]

            # Trivial turn is skipped without calling memory_extraction
            prev_extraction_count = len(router.extraction_calls)
            _, asst_trivial = _send_turn(ws, "cid_m_trivial", "ok")
            client.portal.call(app.state.tier2_extractor.drain, 5.0)
            assert len(router.extraction_calls) == prev_extraction_count
            trivial_trace = client.get(
                f"/api/turns/{asst_trivial['turn_id']}/trace", headers=headers
            ).json()
            assert trivial_trace["memory_trace"]["extraction"]["status"] == "skipped"

            # Turn 2: retrieves the stored Arch Linux memory and injects into prompt + trace
            _, asst2 = _send_turn(ws, "cid_m_2", "What Linux setup do I use with Hyprland?")
            client.portal.call(app.state.tier2_extractor.drain, 5.0)
            prompt2 = "\n".join(str(m.get("content", "")) for m in router.chat_calls[-1])
            assert "Arch Linux with Hyprland" in prompt2
            trace2 = client.get(f"/api/turns/{asst2['turn_id']}/trace", headers=headers).json()
            retrieved = trace2["memory_trace"]["retrieved_memories"]
            assert any(r["id"] == memory_id and r["score"] >= 0.35 for r in retrieved)

        # REST API: GET /api/memories (search + category)
        list_resp = client.get("/api/memories?q=Hyprland&category=fact", headers=headers)
        assert list_resp.status_code == 200
        items = list_resp.json()["entries"]
        assert len(items) == 1
        assert items[0]["id"] == memory_id
        assert "sk-proj-" not in items[0]["text"]

        # REST API: PATCH /api/memories/{id}
        patch_resp = client.patch(
            f"/api/memories/{memory_id}",
            headers=headers,
            json={"text": "User runs Arch Linux with Hyprland and Waybar.", "category": "project"},
        )
        assert patch_resp.status_code == 200
        patched = patch_resp.json()
        assert patched["text"] == "User runs Arch Linux with Hyprland and Waybar."
        assert patched["category"] == "project"

        # REST API: DELETE /api/memories/{id} (soft-invalidation)
        del_resp = client.delete(
            f"/api/memories/{memory_id}?reason=Outdated+setup",
            headers=headers,
        )
        assert del_resp.status_code == 200
        deleted = del_resp.json()
        assert deleted["active"] is False
        assert deleted["invalidated_reason"] == "Outdated setup"
        assert deleted["invalidated_at"] is not None

        # Active list excludes it; include_invalidated=true shows it
        active_resp = client.get("/api/memories", headers=headers)
        assert active_resp.json()["entries"] == []

        with_inv = client.get("/api/memories?include_invalidated=true", headers=headers)
        assert len(with_inv.json()["entries"]) == 1
        assert with_inv.json()["entries"][0]["invalidated_reason"] == "Outdated setup"


@pytest.mark.slow
def test_real_fastembed_semantic_recall_lifecycle_and_drain_cap(tmp_path: Path) -> None:
    """Real fastembed (BAAI/bge-small-en-v1.5) + embedded Qdrant integration test."""
    cache_dir = Path(
        os.environ.get("FASTEMBED_CACHE_PATH")
        or str(Path.home() / ".cache" / "purrcy" / "fastembed")
    )
    embedder = FastEmbedEmbedder(cache_dir=cache_dir)

    stored_ids: dict[str, str] = {}

    def _lifecycle_extractor(messages: list[dict[str, Any]]) -> str:
        prompt = str(messages[-1].get("content", ""))
        # Parse existing candidate IDs from the prompt
        id_matches = re.findall(r"id=([0-9a-f\-]+)\s*\|\s*category=\w+\s*\|\s*text=(.+)", prompt)
        for cid, ctext in id_matches:
            if "coffee" in ctext.lower() or "espresso" in ctext.lower():
                stored_ids["coffee"] = cid
            if "vim" in ctext.lower():
                stored_ids["editor"] = cid

        turn_section = prompt.split("Completed Turn:", 1)[-1]
        if "Ethiopian pour-over" in turn_section:
            return json.dumps(
                {
                    "operations": [
                        {
                            "op": "ADD",
                            "text": (
                                "User loves dark roast Ethiopian pour-over coffee in the morning."
                            ),
                            "category": "preference",
                            "reason": "Stated morning coffee preference",
                        },
                        {
                            "op": "ADD",
                            "text": "User edits code in Vim.",
                            "category": "preference",
                            "reason": "Stated editor preference",
                        },
                    ]
                }
            )
        if "switched to espresso" in turn_section and "coffee" in stored_ids:
            return json.dumps(
                {
                    "operations": [
                        {
                            "op": "UPDATE",
                            "target_id": stored_ids["coffee"],
                            "text": "User now prefers double espresso in the morning.",
                            "category": "preference",
                            "reason": "Updated coffee preference",
                        }
                    ]
                }
            )
        if "Forget that I use Vim" in turn_section and "editor" in stored_ids:
            return json.dumps(
                {
                    "operations": [
                        {
                            "op": "INVALIDATE",
                            "target_id": stored_ids["editor"],
                            "reason": "User asked to forget Vim preference",
                        }
                    ]
                }
            )
        return json.dumps({"operations": [{"op": "NOOP", "reason": "No memory update needed"}]})

    router = _ScriptedMemoryLLMRouter(extraction_handler=_lifecycle_extractor)
    app = create_app(deps=_build_deps(tmp_path / "home_real", router, embedder))

    with TestClient(app) as raw_client:
        client: Any = cast(Any, raw_client)
        token = _pair_device(client, app)
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent") as ws:
            assert client.portal is not None
            ws.send_json({"type": "auth.hello", "token": token})
            _recv_until(ws, lambda ev: ev.get("type") == "session.snapshot")

            # Warm up once before timing extraction so model download isn't counted against <5s
            client.portal.call(embedder.warmup)

            # 1. ADD two memories and assert <5s extraction completion
            t0 = time.monotonic()
            _send_turn(
                ws,
                "slow_1",
                "I love dark roast Ethiopian pour-over coffee in the morning, "
                "and I edit code in Vim.",
            )
            client.portal.call(app.state.tier2_extractor.drain, 5.0)
            elapsed = time.monotonic() - t0
            assert elapsed < 5.0

            # 2. True semantic recall (no overlapping keywords with "pour-over coffee")
            _, asst2 = _send_turn(ws, "slow_2", "What morning beverage do I enjoy?")
            client.portal.call(app.state.tier2_extractor.drain, 5.0)
            trace2 = client.get(f"/api/turns/{asst2['turn_id']}/trace", headers=headers).json()
            retrieved2 = trace2["memory_trace"]["retrieved_memories"]
            assert any("pour-over coffee" in r["text"] and r["score"] >= 0.35 for r in retrieved2)

            # 3. UPDATE coffee preference
            _send_turn(ws, "slow_3", "Actually I switched to espresso every morning.")
            client.portal.call(app.state.tier2_extractor.drain, 5.0)

            # 4. INVALIDATE Vim preference
            _send_turn(ws, "slow_4", "Forget that I use Vim.")
            client.portal.call(app.state.tier2_extractor.drain, 5.0)

            # Verify final memory states
            active_entries = client.get("/api/memories", headers=headers).json()["entries"]
            assert any("double espresso" in e["text"] for e in active_entries)
            assert all("Vim" not in e["text"] for e in active_entries)

            all_entries = client.get(
                "/api/memories?include_invalidated=true", headers=headers
            ).json()["entries"]
            vim_entry = next(e for e in all_entries if "Vim" in e["text"])
            assert vim_entry["active"] is False
            assert "forget" in (vim_entry["invalidated_reason"] or "").lower()

    # 5. Verify 1.5s read-your-writes drain cap under an injected 3-second extractor delay
    slow_router = _ScriptedMemoryLLMRouter(extraction_delay_seconds=3.0)
    app_cap = create_app(deps=_build_deps(tmp_path / "home_cap", slow_router, embedder))
    with TestClient(app_cap) as raw_client:
        client = cast(Any, raw_client)
        token = _pair_device(client, app_cap)
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _recv_until(ws, lambda ev: ev.get("type") == "session.snapshot")

            # Turn 1 completes and enqueues a 3-second extraction job
            _send_turn(ws, "cap_1", "Remember that I enjoy hiking in the Alps.")

            # Immediate follow-up Turn 2 must wait up to the 1.5s cap, NOT 3.0s
            t_start = time.monotonic()
            _, asst_cap2 = _send_turn(ws, "cap_2", "Where do I enjoy hiking?")
            t_elapsed = time.monotonic() - t_start

            assert 1.3 <= t_elapsed < 2.6
            trace_cap2 = client.get(
                f"/api/turns/{asst_cap2['turn_id']}/trace", headers=headers
            ).json()
            assert trace_cap2["memory_trace"]["drain_timed_out"] is True
            assert trace_cap2["memory_trace"]["drain_waited_ms"] >= 1400


@pytest.mark.asyncio
async def test_reindex_failure_preserves_existing_entries(tmp_path: Path) -> None:
    qdrant_dir = tmp_path / "qdrant_safe"
    embedder_v1 = DeterministicHashEmbedder(model_name="fake/model-v1", dim=16)
    store_v1 = QdrantTier2MemoryStore(qdrant_dir=qdrant_dir, embedder=embedder_v1)
    await store_v1.open()
    try:
        e1, _ = await store_v1.add_entry(
            text="User keeps backups on Borg.",
            category="fact",
            source_turn_id="turn_safe",
        )
        assert e1 is not None
    finally:
        await store_v1.close()

    class _FailingEmbedder:
        model_name = "openai/text-embedding-3-small"
        dimension = 64

        async def embed(self, texts: list[str]) -> list[list[float]]:
            raise RuntimeError("embedding provider unavailable")

    store_v2 = QdrantTier2MemoryStore(qdrant_dir=qdrant_dir, embedder=_FailingEmbedder())
    await store_v2.open()
    try:
        with pytest.raises(RuntimeError, match="embedding provider unavailable"):
            await store_v2.ensure_embedding_index()
    finally:
        await store_v2.close()

    # Re-open with original embedder -> entry must still be intact
    store_verify = QdrantTier2MemoryStore(qdrant_dir=qdrant_dir, embedder=embedder_v1)
    await store_verify.open()
    try:
        entries, total = await store_verify.list_entries(include_invalidated=True)
        assert total == 1
        assert len(entries) == 1
        assert entries[0].id == e1.id
        assert entries[0].text == "User keeps backups on Borg."
    finally:
        await store_verify.close()


def test_failed_turn_does_not_leave_extraction_pending(tmp_path: Path) -> None:
    class _FailingChatRouter:
        async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
            return '{"operations": []}'

        async def stream_complete(
            self, role: str, messages: list[dict[str, Any]]
        ) -> AsyncIterator[str]:
            raise RuntimeError("upstream LLM failure")
            yield ""  # pragma: no cover

    app = create_app(
        deps=_build_deps(
            tmp_path / "home_err",
            _FailingChatRouter(),
            DeterministicHashEmbedder(),
        )
    )
    with TestClient(app) as raw_client:
        client: Any = cast(Any, raw_client)
        token = _pair_device(client, app)
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _recv_until(ws, lambda ev: ev.get("type") == "session.snapshot")
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "cid_err_1",
                    "text": "Trigger a chat failure please.",
                }
            )
            events = _recv_until(ws, lambda ev: ev.get("type") == "turn.error")
            turn_id = events[-1]["turn_id"]

        trace = client.get(f"/api/turns/{turn_id}/trace", headers=headers).json()
        assert trace["status"] == "error"
        assert trace["memory_trace"] is not None
        assert "extraction" not in trace["memory_trace"]


def test_list_memories_pagination_and_true_total(tmp_path: Path) -> None:
    app = create_app(
        deps=_build_deps(
            tmp_path / "home_page",
            _ScriptedMemoryLLMRouter(),
            DeterministicHashEmbedder(),
        )
    )
    with TestClient(app) as raw_client:
        client: Any = cast(Any, raw_client)
        token = _pair_device(client, app)
        headers = {"Authorization": f"Bearer {token}"}
        store = app.state.tier2_store

        # Seed 5 active entries
        import asyncio

        async def _seed() -> None:
            for idx in range(5):
                await store.add_entry(
                    text=f"User note number {idx} about coffee.",
                    category="fact",
                    source_turn_id=f"turn_{idx}",
                )

        asyncio.run(_seed())

        # Page 1: limit=2, offset=0 -> 2 entries, total=5
        page1 = client.get("/api/memories?limit=2", headers=headers)
        assert page1.status_code == 200
        body1 = page1.json()
        assert body1["total"] == 5
        assert len(body1["entries"]) == 2

        # Page 2: limit=2, offset=2 -> 2 different entries, total=5
        page2 = client.get("/api/memories?limit=2&offset=2", headers=headers)
        assert page2.status_code == 200
        body2 = page2.json()
        assert body2["total"] == 5
        assert len(body2["entries"]) == 2

        # Page 3: limit=2, offset=4 -> 1 remaining entry, total=5
        page3 = client.get("/api/memories?limit=2&offset=4", headers=headers)
        assert page3.status_code == 200
        body3 = page3.json()
        assert body3["total"] == 5
        assert len(body3["entries"]) == 1

        all_ids = [
            e["id"]
            for e in (body1["entries"] + body2["entries"] + body3["entries"])
        ]
        assert len(set(all_ids)) == 5

        # Search also returns true total across pages
        search_p1 = client.get("/api/memories?q=coffee&limit=2&offset=0", headers=headers)
        search_p2 = client.get("/api/memories?q=coffee&limit=2&offset=2", headers=headers)
        assert search_p1.status_code == 200
        assert search_p2.status_code == 200
        assert search_p1.json()["total"] == 5
        assert len(search_p1.json()["entries"]) == 2
        assert search_p2.json()["total"] == 5
        assert len(search_p2.json()["entries"]) == 2
