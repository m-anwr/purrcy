"""Tests for Tier 1 dynamic context budget, prompt ordering, and 10-turn Rolling Summary."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import (
    LLMStepMetadata,
    LLMStreamItem,
    LLMTextDelta,
    LLMToolCall,
)
from purrcy.memory import resolve_max_input_tokens
from purrcy.secrets import InMemorySecretStore
from purrcy.timestamps import TIMESTAMP_PREFIX_RE, strip_leading_timestamp


class _CapturingLLMRouter:
    """Fake ToolCapableLLMRouter that captures prompt messages and supports summarization calls."""

    def __init__(
        self,
        *,
        stream_steps: list[list[LLMStreamItem]] | None = None,
        summary_replies: list[str] | None = None,
        default_reply: str = "Acknowledged.",
    ) -> None:
        self._stream_steps = list(stream_steps or [])
        self._summary_replies = list(summary_replies or [])
        self._default_reply = default_reply
        self.chat_calls: list[list[dict[str, Any]]] = []
        self.complete_calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        self.complete_calls.append((role, list(messages)))
        if role == "memory_extraction":
            return '{"operations": []}'
        if self._summary_replies:
            return self._summary_replies.pop(0)
        return "Condensed rolling summary of the conversation."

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
        if self._stream_steps:
            step = self._stream_steps.pop(0)
            for item in step:
                yield item
            return
        yield LLMTextDelta(delta=self._default_reply)
        yield LLMStepMetadata(model_provider="openai", model_id="openai/gpt-4o")


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _FakeTunnelProvider:
    public_url: str | None = None

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def ready(self) -> bool:
        return True


def _deps(
    home: Path,
    llm_router: Any,
    *,
    working_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> HostNodeDeps:
    env: dict[str, str] = {"PURRCY_HOME": str(home)}
    if working_dir is not None:
        env["PURRCY_TOOLS_DEFAULT_WORKING_DIR"] = str(working_dir)
    if extra_env:
        env.update(extra_env)
    return HostNodeDeps(
        llm_router=llm_router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=_FakeTunnelProvider(),
        env=env,
    )


def _pair_device(client: Any, app: Any, name: str = "Test Browser") -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": name})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _recv_until(
    ws: Any, predicate: Callable[[dict[str, Any]], bool], limit: int = 40
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _ in range(limit):
        event = cast(dict[str, Any], ws.receive_json())
        events.append(event)
        if predicate(event):
            return events
    raise AssertionError(f"Condition not met after {limit} events; saw: {events}")


def _send_turn(ws: Any, client_msg_id: str, text: str) -> dict[str, Any]:
    ws.send_json({"type": "prompt.send", "client_msg_id": client_msg_id, "text": text})
    events = _recv_until(
        ws,
        lambda ev: ev.get("type") == "timeline.message" and ev.get("role") == "assistant",
    )
    return events[-1]


def test_resolve_max_input_tokens_uses_litellm_registry_and_32k_fallback() -> None:
    assert resolve_max_input_tokens("openai/gpt-4o") >= 128_000
    assert resolve_max_input_tokens("custom/unknown-local-model-xyz") == 32_000
    assert resolve_max_input_tokens("") == 32_000
    assert resolve_max_input_tokens(None) == 32_000


def test_tier1_truncates_at_clean_turn_boundaries_and_retains_minimum_recent_turns(
    tmp_path: Path,
) -> None:
    router = _CapturingLLMRouter(default_reply="Short reply.")
    # Unknown custom model -> 32k context -> ~13k-16k Tier 1 budget; create 6 large turns
    # (~3,500 tokens each) so oldest turns truncate strictly at Turn boundaries.
    app = create_app(
        deps=_deps(
            tmp_path,
            router,
            extra_env={"PURRCY_LLM_DEFAULT_CHAT_MODEL": "custom/unknown-model"},
        )
    )

    with TestClient(app) as client:
        token = _pair_device(client, app)
        db_path = app.state.paths.db_file

        # Seed 6 completed historical Turns directly in SQLite (~3,500 tokens each)
        big_chunk = "alpha beta gamma delta " * 700  # ~2,800 words / ~3,500 tokens
        with sqlite3.connect(db_path) as conn:
            for idx in range(1, 7):
                turn_id = f"turn_seed_{idx}"
                ts = f"2026-12-14T10:00:0{idx}Z"
                conn.execute(
                    "INSERT INTO turns (turn_id, status, started_at, completed_at) "
                    "VALUES (?, 'completed', ?, ?)",
                    (turn_id, ts, ts),
                )
                conn.execute(
                    """
                    INSERT INTO timeline_messages
                        (message_id, turn_id, role, content, client_msg_id, created_at)
                    VALUES (?, ?, 'user', ?, ?, ?)
                    """,
                    (f"msg_u_{idx}", turn_id, f"TURN_{idx}_USER {big_chunk}", f"cid_{idx}", ts),
                )
                conn.execute(
                    """
                    INSERT INTO timeline_messages
                        (message_id, turn_id, role, content, client_msg_id, created_at)
                    VALUES (?, ?, 'assistant', ?, NULL, ?)
                    """,
                    (f"msg_a_{idx}", turn_id, f"TURN_{idx}_ASSISTANT ok", ts),
                )
            conn.commit()

        with client.websocket_connect("/ws/agent") as ws:
            assert client.portal is not None
            ws.send_json({"type": "auth.hello", "token": token})
            _recv_until(ws, lambda ev: ev.get("type") == "session.snapshot")
            assistant_msg = _send_turn(ws, "cid_live_1", "What were we just discussing?")

        assert len(router.chat_calls) == 1
        sent_messages = router.chat_calls[0]

        # Historical user/assistant messages (excluding system messages and active user prompt)
        non_system = [m for m in sent_messages if m["role"] != "system"]
        assert non_system[-1]["role"] == "user"
        assert TIMESTAMP_PREFIX_RE.match(non_system[-1]["content"])
        assert strip_leading_timestamp(non_system[-1]["content"]) == "What were we just discussing?"
        historical = non_system[:-1]

        # Must be even number of messages (strictly user+assistant Turn pairs, never mid-Turn)
        assert len(historical) % 2 == 0
        included_turn_count = len(historical) // 2
        # Always retains at least 2 recent Turns, and truncated oldest Turns (strictly < 6)
        assert 2 <= included_turn_count < 6

        # Verify pairs are strictly chronological user -> assistant from the newest turns
        expected_indices = list(range(7 - included_turn_count, 7))
        for pair_idx, turn_num in enumerate(expected_indices):
            user_msg = historical[pair_idx * 2]
            asst_msg = historical[pair_idx * 2 + 1]
            assert user_msg["role"] == "user"
            assert TIMESTAMP_PREFIX_RE.match(user_msg["content"])
            assert strip_leading_timestamp(user_msg["content"]).startswith(f"TURN_{turn_num}_USER ")
            assert asst_msg["role"] == "assistant"
            assert TIMESTAMP_PREFIX_RE.match(asst_msg["content"])
            assert strip_leading_timestamp(asst_msg["content"]) == f"TURN_{turn_num}_ASSISTANT ok"

        # Verify Turn Trace records Tier 1 context counts
        trace_resp = client.get(
            f"/api/turns/{assistant_msg['turn_id']}/trace",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert trace_resp.status_code == 200
        memory_trace = trace_resp.json()["memory_trace"]
        assert memory_trace is not None
        assert memory_trace["tier1_turn_count"] == included_turn_count
        assert memory_trace["rolling_summary_included"] is False
        assert memory_trace["model_max_input_tokens"] == 32_000


def test_tier1_excludes_historical_tool_runs_and_preserves_cache_friendly_prompt_order(
    tmp_path: Path,
) -> None:
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    (work_dir / "notes.txt").write_text("hello from file\n", encoding="utf-8")

    router = _CapturingLLMRouter(
        stream_steps=[
            # Turn 1 step 1: invoke file_read
            [
                LLMToolCall(
                    call_id="call_read_1",
                    name="file_read",
                    arguments=json.dumps({"path": "notes.txt"}),
                ),
                LLMStepMetadata(model_provider="openai", model_id="openai/gpt-4o"),
            ],
            # Turn 1 step 2: final answer
            [
                LLMTextDelta(delta="The file says hello."),
                LLMStepMetadata(model_provider="openai", model_id="openai/gpt-4o"),
            ],
            # Turn 2 step 1: follow-up answer
            [
                LLMTextDelta(delta="Got it!"),
                LLMStepMetadata(model_provider="openai", model_id="openai/gpt-4o"),
            ],
        ]
    )
    app = create_app(deps=_deps(tmp_path, router, working_dir=work_dir))

    with TestClient(app) as client:
        token = _pair_device(client, app)
        db_path = app.state.paths.db_file

        # Seed an existing Rolling Summary to verify prompt ordering
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                """
                INSERT INTO rolling_summary
                    (id, summary_text, last_summarized_turn_seq, updated_at)
                VALUES (
                    1,
                    'Earlier we set up the workspace and checked notes.',
                    0,
                    '2026-12-14T09:00:00Z'
                )
                """
            )
            conn.commit()

        with client.websocket_connect("/ws/agent") as ws:
            assert client.portal is not None
            ws.send_json({"type": "auth.hello", "token": token})
            _recv_until(ws, lambda ev: ev.get("type") == "session.snapshot")

            # Turn 1 executes a tool
            _send_turn(ws, "cid_tool_1", "Read notes.txt")
            # Turn 2 is a follow-up; it should NOT see Turn 1's tool_calls or tool result messages
            turn2_msg = _send_turn(ws, "cid_followup_2", "Thanks!")

        # Turn 1 had 2 LLM calls (step 1 + step 2 with live tool loop), Turn 2 had 1 LLM call
        assert len(router.chat_calls) == 3

        # During Turn 1 step 2, the active Turn DID carry its live tool-call loop messages
        turn1_step2_roles = [m["role"] for m in router.chat_calls[1]]
        assert "tool" in turn1_step2_roles

        # During Turn 2, historical Tool Runs are excluded and cache-friendly order is preserved:
        # System Persona -> Rolling Summary -> Tier 1 Verbatim Turns -> Active User Prompt
        turn2_messages = router.chat_calls[2]
        assert all(m["role"] != "tool" for m in turn2_messages)
        assert all("tool_calls" not in m for m in turn2_messages)

        assert turn2_messages[0]["role"] == "system"
        assert "Purrcy" in turn2_messages[0]["content"]
        assert turn2_messages[1]["role"] == "system"
        assert "Earlier we set up the workspace and checked notes." in turn2_messages[1]["content"]
        assert turn2_messages[2]["role"] == "user"
        assert TIMESTAMP_PREFIX_RE.match(turn2_messages[2]["content"])
        assert strip_leading_timestamp(turn2_messages[2]["content"]) == "Read notes.txt"
        assert turn2_messages[3]["role"] == "assistant"
        assert TIMESTAMP_PREFIX_RE.match(turn2_messages[3]["content"])
        assert strip_leading_timestamp(turn2_messages[3]["content"]) == "The file says hello."
        assert turn2_messages[4]["role"] == "user"
        assert TIMESTAMP_PREFIX_RE.match(turn2_messages[4]["content"])
        assert strip_leading_timestamp(turn2_messages[4]["content"]) == "Thanks!"

        # Verify Turn Trace records rolling_summary_included=True
        trace_resp = client.get(
            f"/api/turns/{turn2_msg['turn_id']}/trace",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert trace_resp.status_code == 200
        memory_trace = trace_resp.json()["memory_trace"]
        assert memory_trace["rolling_summary_included"] is True
        assert memory_trace["tier1_turn_count"] == 1


def test_rolling_summary_triggers_every_10_completed_turns_archives_chunks_and_supports_reset(
    tmp_path: Path,
) -> None:
    router = _CapturingLLMRouter(
        summary_replies=[
            "Summary after turns 1-10: discussed Linux setup and Rust projects.",
            "Summary after turns 1-20: expanded into Nuxt PWA and deployment.",
        ],
        default_reply="Sure thing.",
    )
    app = create_app(deps=_deps(tmp_path, router))

    with TestClient(app) as client:
        token = _pair_device(client, app)
        headers = {"Authorization": f"Bearer {token}"}

        # Auth is required on summary endpoints
        assert client.get("/api/memories/summary").status_code == 401
        assert client.delete("/api/memories/summary").status_code == 401

        # Initial empty state
        initial = client.get("/api/memories/summary", headers=headers)
        assert initial.status_code == 200
        assert initial.json()["summary_text"] == ""
        assert initial.json()["last_summarized_turn_seq"] == 0
        assert initial.json()["chunk_count"] == 0

        with client.websocket_connect("/ws/agent") as ws:
            assert client.portal is not None
            ws.send_json({"type": "auth.hello", "token": token})
            _recv_until(ws, lambda ev: ev.get("type") == "session.snapshot")

            # Complete 9 turns -> should NOT trigger summarization yet
            for i in range(1, 10):
                _send_turn(ws, f"cid_t_{i}", f"Turn {i} user prompt")

            # Drain any pending background checks
            client.portal.call(app.state.rolling_summary.drain)
            assert [c for c in router.complete_calls if c[0] == "summarization"] == []

            # Complete the 10th turn -> triggers background summarization using `summarization` role
            turn10_msg = _send_turn(ws, "cid_t_10", "Turn 10 user prompt")
            client.portal.call(app.state.rolling_summary.drain)

            summary_calls = [c for c in router.complete_calls if c[0] == "summarization"]
            assert len(summary_calls) == 1
            role, summary_messages = summary_calls[0]
            assert role == "summarization"
            joined_prompt = "\n".join(str(m.get("content", "")) for m in summary_messages)
            assert "Turn 1 user prompt" in joined_prompt
            assert "Turn 10 user prompt" in joined_prompt

            # Verify GET /api/memories/summary reflects the new Rolling Summary & watermark
            after_10 = client.get("/api/memories/summary", headers=headers)
            assert after_10.status_code == 200
            body_10 = after_10.json()
            assert body_10["summary_text"] == (
                "Summary after turns 1-10: discussed Linux setup and Rust projects."
            )
            assert body_10["last_summarized_turn_seq"] == turn10_msg["seq"]
            assert body_10["chunk_count"] == 1
            assert body_10["updated_at"] is not None

            # Verify chunk was archived in summary_chunks table
            with sqlite3.connect(app.state.paths.db_file) as conn:
                chunk_rows = conn.execute(
                    "SELECT from_seq, to_seq, summary_text FROM summary_chunks ORDER BY to_seq ASC"
                ).fetchall()
            assert len(chunk_rows) == 1
            assert chunk_rows[0][1] == turn10_msg["seq"]
            assert chunk_rows[0][2] == body_10["summary_text"]

            # Complete turns 11-20 -> folds previous Rolling Summary with new 10-turn chunk
            turn20_msg: dict[str, Any] = {}
            for i in range(11, 21):
                turn20_msg = _send_turn(ws, f"cid_t_{i}", f"Turn {i} user prompt")
            client.portal.call(app.state.rolling_summary.drain)

            summary_calls = [c for c in router.complete_calls if c[0] == "summarization"]
            assert len(summary_calls) == 2
            role_2, summary_messages_2 = summary_calls[1]
            assert role_2 == "summarization"
            joined_prompt_2 = "\n".join(str(m.get("content", "")) for m in summary_messages_2)
            expected_prev = "Summary after turns 1-10: discussed Linux setup and Rust projects."
            assert expected_prev in joined_prompt_2
            assert "Turn 11 user prompt" in joined_prompt_2
            assert "Turn 20 user prompt" in joined_prompt_2

            after_20 = client.get("/api/memories/summary", headers=headers)
            assert after_20.status_code == 200
            body_20 = after_20.json()
            assert body_20["summary_text"] == (
                "Summary after turns 1-20: expanded into Nuxt PWA and deployment."
            )
            assert body_20["last_summarized_turn_seq"] == turn20_msg["seq"]
            assert body_20["chunk_count"] == 2

            # Reset Rolling Summary via DELETE /api/memories/summary
            reset_resp = client.delete("/api/memories/summary", headers=headers)
            assert reset_resp.status_code == 200
            reset_body = reset_resp.json()
            assert reset_body["summary_text"] == ""
            assert reset_body["last_summarized_turn_seq"] == turn20_msg["seq"]
            assert reset_body["chunk_count"] == 2

            # Subsequent GET confirms empty summary, and next Turn does not inject old summary
            after_reset = client.get("/api/memories/summary", headers=headers)
            assert after_reset.status_code == 200
            assert after_reset.json()["summary_text"] == ""

            _send_turn(ws, "cid_t_21", "Fresh start after reset")
            client.portal.call(app.state.rolling_summary.drain)
            summary_calls = [c for c in router.complete_calls if c[0] == "summarization"]
            assert len(summary_calls) == 2  # Did not re-summarize old turns
            last_chat_prompt = "\n".join(str(m.get("content", "")) for m in router.chat_calls[-1])
            assert "Summary after turns 1-20" not in last_chat_prompt


def test_prompt_assembly_preserves_cache_friendly_order_with_tier2_slot(tmp_path: Path) -> None:
    router = _CapturingLLMRouter(default_reply="Ok.")
    app = create_app(deps=_deps(tmp_path, router))

    with TestClient(app) as client:
        assert client.portal is not None
        token = _pair_device(client, app)
        db_path = app.state.paths.db_file
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                """
                INSERT INTO rolling_summary (id, summary_text, last_summarized_turn_seq, updated_at)
                VALUES (1, 'Summary block text.', 0, '2026-12-14T09:00:00Z')
                """
            )
            conn.execute(
                "INSERT INTO turns (turn_id, status, started_at, completed_at) "
                "VALUES ('turn_prev', 'completed', '2026-12-14T09:01:00Z', '2026-12-14T09:01:02Z')"
            )
            conn.execute(
                "INSERT INTO timeline_messages "
                "(message_id, turn_id, role, content, client_msg_id, created_at) "
                "VALUES (?, 'turn_prev', 'user', 'Previous question', 'cid_p1', ?)",
                ("m_u1", "2026-12-14T09:01:00Z"),
            )
            conn.execute(
                "INSERT INTO timeline_messages "
                "(message_id, turn_id, role, content, client_msg_id, created_at) "
                "VALUES (?, 'turn_prev', 'assistant', 'Previous answer', NULL, ?)",
                ("m_a1", "2026-12-14T09:01:02Z"),
            )
            conn.execute(
                "INSERT INTO turns (turn_id, status, started_at) "
                "VALUES ('turn_curr', 'running', '2026-12-14T09:02:00Z')"
            )
            conn.execute(
                "INSERT INTO timeline_messages "
                "(message_id, turn_id, role, content, client_msg_id, created_at) "
                "VALUES (?, 'turn_curr', 'user', 'Current question', 'cid_c1', ?)",
                ("m_u2", "2026-12-14T09:02:00Z"),
            )
            conn.commit()

        from purrcy.memory import Tier1ContextAssembler
        from purrcy.tools import TOOL_SCHEMAS

        assembler = Tier1ContextAssembler(db=app.state.db, config=app.state.config)
        result = client.portal.call(
            lambda: assembler.assemble(
                active_turn_id="turn_curr",
                system_prompt="System Persona & Rules",
                tool_schemas=TOOL_SCHEMAS,
                tier2_memories=["- [preference, 2026-12-14] Uses Neovim"],
            )
        )
        assert token  # paired
        msgs = result.messages
        assert [m["role"] for m in msgs] == [
            "system",
            "system",
            "system",
            "user",
            "assistant",
            "user",
        ]
        assert msgs[0]["content"] == "System Persona & Rules"
        assert "Summary block text." in msgs[1]["content"]
        assert "Uses Neovim" in msgs[2]["content"]
        assert TIMESTAMP_PREFIX_RE.match(msgs[3]["content"])
        assert strip_leading_timestamp(msgs[3]["content"]) == "Previous question"
        assert TIMESTAMP_PREFIX_RE.match(msgs[4]["content"])
        assert strip_leading_timestamp(msgs[4]["content"]) == "Previous answer"
        assert TIMESTAMP_PREFIX_RE.match(msgs[5]["content"])
        assert strip_leading_timestamp(msgs[5]["content"]) == "Current question"


def test_rolling_summary_enforces_token_bound_on_oversized_llm_output(tmp_path: Path) -> None:
    oversized = "detailed narrative sentence about ongoing work " * 400
    router = _CapturingLLMRouter(summary_replies=[oversized], default_reply="Ok.")
    app = create_app(deps=_deps(tmp_path, router))

    with TestClient(app) as client:
        assert client.portal is not None
        token = _pair_device(client, app)
        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _recv_until(ws, lambda ev: ev.get("type") == "session.snapshot")
            for i in range(1, 11):
                _send_turn(ws, f"cid_bound_{i}", f"Turn {i}")
            client.portal.call(app.state.rolling_summary.drain)

        resp = client.get(
            "/api/memories/summary",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        summary_text = resp.json()["summary_text"]
        assert summary_text.endswith("…")

        from purrcy.memory import SUMMARY_TARGET_MAX_TOKENS, estimate_tokens

        assert estimate_tokens(summary_text) <= SUMMARY_TARGET_MAX_TOKENS + 2


def test_tier1_context_preserves_all_assistant_messages_of_split_turn(tmp_path: Path) -> None:
    """When a prior Turn split into pre-gate and post-gate assistant bubbles, Tier 1 context
    must preserve both assistant messages in chronological order."""
    router = _CapturingLLMRouter(default_reply="Got it.")
    app = create_app(deps=_deps(tmp_path, router))

    with TestClient(app) as client:
        assert client.portal is not None
        _pair_device(client, app)

        async def _seed_split_turn() -> None:
            db = app.state.db
            await db.connection.execute(
                "INSERT INTO turns (turn_id, status, started_at, completed_at) "
                "VALUES ('turn_split', 'completed', '2026-12-15T12:41:00Z', '2026-12-15T12:47:00Z')"
            )
            await db.connection.execute(
                "INSERT INTO timeline_messages "
                "(message_id, turn_id, role, content, client_msg_id, created_at) "
                "VALUES ('m_u1', 'turn_split', 'user', 'Launch timer', 'c_u1', "
                "'2026-12-15T12:41:00Z')"
            )
            await db.connection.execute(
                "INSERT INTO timeline_messages "
                "(message_id, turn_id, role, content, client_msg_id, created_at) "
                "VALUES ('m_a1', 'turn_split', 'assistant', 'Launching now.', NULL, "
                "'2026-12-15T12:41:01Z')"
            )
            await db.connection.execute(
                "INSERT INTO timeline_messages "
                "(message_id, turn_id, role, content, client_msg_id, created_at) "
                "VALUES ('m_a2', 'turn_split', 'assistant', 'Approval expired.', NULL, "
                "'2026-12-15T12:47:00Z')"
            )
            await db.connection.execute(
                "INSERT INTO turns (turn_id, status, started_at) "
                "VALUES ('turn_next', 'running', '2026-12-15T12:48:00Z')"
            )
            await db.connection.execute(
                "INSERT INTO timeline_messages "
                "(message_id, turn_id, role, content, client_msg_id, created_at) "
                "VALUES ('m_u2', 'turn_next', 'user', 'Try again', 'c_u2', '2026-12-15T12:48:00Z')"
            )
            await db.connection.commit()

        client.portal.call(_seed_split_turn)
        from purrcy.memory import Tier1ContextAssembler

        assembler = Tier1ContextAssembler(app.state.db, app.state.config)
        result = client.portal.call(
            lambda: assembler.assemble(
                active_turn_id="turn_next",
                system_prompt="System",
                tool_schemas=[],
            )
        )
        asst_msgs = [m["content"] for m in result.messages if m["role"] == "assistant"]
        assert len(asst_msgs) == 1
        segments = asst_msgs[0].split("\n\n")
        assert len(segments) == 2
        assert all(TIMESTAMP_PREFIX_RE.match(seg) for seg in segments)
        assert [strip_leading_timestamp(seg) for seg in segments] == [
            "Launching now.",
            "Approval expired.",
        ]
