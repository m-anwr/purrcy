"""Tests for Timeline REST pagination, streaming Turns, idempotency, cancellation, and broadcast."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

import pytest
from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps, LLMRouter
from purrcy.llm import LiteLLMRouter
from purrcy.secrets import InMemorySecretStore


class FakeLLMRouter:
    """Deterministic controllable fake LLMRouter for streaming Turn tests."""

    def __init__(
        self,
        chunks: list[str] | None = None,
        gate: asyncio.Event | None = None,
        first_chunk_sent: asyncio.Event | None = None,
        error: Exception | None = None,
    ) -> None:
        self.chunks = ["Hello ", "from ", "Purrcy!"] if chunks is None else chunks
        self.gate = gate
        self.first_chunk_sent = first_chunk_sent
        self.error = error
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        self.calls.append((role, messages))
        if self.error is not None:
            raise self.error
        return "".join(self.chunks)

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        self.calls.append((role, messages))
        if self.error is not None:
            raise self.error
        for idx, chunk in enumerate(self.chunks):
            yield chunk
            if idx == 0 and self.first_chunk_sent is not None:
                self.first_chunk_sent.set()
            if idx == 0 and self.gate is not None:
                await self.gate.wait()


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


def _deps(home: Path, llm_router: FakeLLMRouter) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=llm_router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=_FakeTunnelProvider(),
        env={"PURRCY_HOME": str(home)},
    )


def _pair_device(client: Any, app: Any, name: str) -> str:
    code = app.state.auth.create_pairing_code().code
    resp = client.post("/api/auth/pair", json={"code": code, "device_name": name})
    assert resp.status_code == 200
    return str(resp.json()["access_token"])


def _recv_until(
    ws: Any, predicate: Callable[[dict[str, Any]], bool], limit: int = 20
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _ in range(limit):
        event = cast(dict[str, Any], ws.receive_json())
        events.append(event)
        if predicate(event):
            return events
    raise AssertionError(f"Condition not met after {limit} events; saw: {events}")


class TestStreamingTurnsAndTimeline:
    def test_streaming_turn_persists_timeline_and_paginates_via_rest(self, tmp_path: Path) -> None:
        fake_llm = FakeLLMRouter(chunks=["Meow, ", "world!"])
        app = create_app(deps=_deps(tmp_path / "home", fake_llm))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                snapshot = ws.receive_json()
                assert snapshot["type"] == "session.snapshot"
                assert snapshot["latest_seq"] == 0
                assert snapshot["turn_id"] is None

                ws.send_json({"type": "prompt.send", "client_msg_id": "msg-1", "text": "Say hello"})
                events = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )

                types = [e["type"] for e in events]
                assert "timeline.message" in types
                assert "status.update" in types
                assert types.count("token.delta") == 2

                user_msg = next(
                    e for e in events if e["type"] == "timeline.message" and e["role"] == "user"
                )
                status_ev = next(e for e in events if e["type"] == "status.update")
                deltas = [e["delta"] for e in events if e["type"] == "token.delta"]
                assistant_msg = next(
                    e
                    for e in events
                    if e["type"] == "timeline.message" and e["role"] == "assistant"
                )

                assert user_msg["seq"] == 1
                assert user_msg["client_msg_id"] == "msg-1"
                assert user_msg["content"] == "Say hello"
                assert status_ev["mascot_state"] == "thinking"
                assert deltas == ["Meow, ", "world!"]
                assert assistant_msg["seq"] == 2
                assert assistant_msg["content"] == "Meow, world!"

            # REST pagination: full list
            headers = {"Authorization": f"Bearer {token}"}
            resp = client.get("/api/timeline", headers=headers)
            assert resp.status_code == 200
            body = resp.json()
            assert body["latest_seq"] == 2
            assert body["has_more"] is False
            assert [m["seq"] for m in body["messages"]] == [1, 2]

            # REST pagination: after_seq=1
            after_resp = client.get("/api/timeline?after_seq=1", headers=headers)
            assert after_resp.status_code == 200
            after_body = after_resp.json()
            assert [m["seq"] for m in after_body["messages"]] == [2]
            assert after_body["has_more"] is False

            # REST pagination: limit=1 returns latest 1 with has_more=True
            limited = client.get("/api/timeline?limit=1", headers=headers)
            assert limited.status_code == 200
            limited_body = limited.json()
            assert [m["seq"] for m in limited_body["messages"]] == [2]
            assert limited_body["has_more"] is True

            # REST pagination: before_seq=2 returns seq=1
            before_resp = client.get("/api/timeline?before_seq=2&limit=10", headers=headers)
            assert before_resp.status_code == 200
            assert [m["seq"] for m in before_resp.json()["messages"]] == [1]

    def test_caption_block_is_split_persisted_and_filtered_from_stream(self, tmp_path: Path) -> None:
        fake_llm = FakeLLMRouter(
            chunks=["<cap", "tion>Short plan</caption>\n\n", "## Day 1", "\nRest"]
        )
        app = create_app(deps=_deps(tmp_path / "home", fake_llm))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()
                ws.send_json({"type": "prompt.send", "client_msg_id": "msg-cap", "text": "Plan"})
                events = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                deltas = [e["delta"] for e in events if e["type"] == "token.delta"]
                assert "".join(deltas) == "## Day 1\nRest"
                assert all("<caption" not in d and "Short plan" not in d for d in deltas)
                assistant_msg = next(
                    e
                    for e in events
                    if e["type"] == "timeline.message" and e["role"] == "assistant"
                )
                assert assistant_msg["content"] == "## Day 1\nRest"
                assert assistant_msg["caption"] == "Short plan"

            headers = {"Authorization": f"Bearer {token}"}
            body = client.get("/api/timeline", headers=headers).json()
            assistant = next(m for m in body["messages"] if m["role"] == "assistant")
            assert assistant["content"] == "## Day 1\nRest"
            assert assistant["caption"] == "Short plan"

    def test_client_msg_id_idempotency_avoids_duplicate_turn(self, tmp_path: Path) -> None:
        fake_llm = FakeLLMRouter(chunks=["Once only."])
        app = create_app(deps=_deps(tmp_path / "home", fake_llm))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Laptop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {"type": "prompt.send", "client_msg_id": "idem-42", "text": "Hello once"}
                )
                _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                assert len([c for c in fake_llm.calls if c[0] == "chat"]) == 1

                # Re-send the exact same client_msg_id
                ws.send_json(
                    {"type": "prompt.send", "client_msg_id": "idem-42", "text": "Hello once"}
                )
                replayed = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                assert [m["seq"] for m in replayed if m["type"] == "timeline.message"] == [1, 2]
                assert len([c for c in fake_llm.calls if c[0] == "chat"]) == 1

            resp = client.get("/api/timeline", headers={"Authorization": f"Bearer {token}"})
            assert resp.json()["latest_seq"] == 2
            assert len(resp.json()["messages"]) == 2

    def test_serialized_turns_reject_concurrent_prompt_and_support_cancel(
        self, tmp_path: Path
    ) -> None:
        gate = asyncio.Event()
        first_chunk_sent = asyncio.Event()
        fake_llm = FakeLLMRouter(
            chunks=["Starting...", " never reached"],
            gate=gate,
            first_chunk_sent=first_chunk_sent,
        )
        app = create_app(deps=_deps(tmp_path / "home", fake_llm))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Phone")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "m1", "text": "Long task"})
                events = _recv_until(ws, lambda e: e["type"] == "token.delta")
                turn_id = next(e["turn_id"] for e in events if e["type"] == "status.update")

                # Second prompt while first Turn is still running -> rejected with turn_in_progress
                ws.send_json(
                    {"type": "prompt.send", "client_msg_id": "m2", "text": "Concurrent task"}
                )
                busy_ev = ws.receive_json()
                assert busy_ev["type"] == "turn.error"
                assert busy_ev["code"] == "turn_in_progress"
                assert busy_ev["retryable"] is True

                # Cancel the active Turn
                ws.send_json({"type": "turn.cancel", "turn_id": turn_id})
                cancel_ev = ws.receive_json()
                assert cancel_ev["type"] == "turn.error"
                assert cancel_ev["turn_id"] == turn_id
                assert cancel_ev["code"] == "turn_cancelled"
                assert cancel_ev["retryable"] is False

    def test_multi_client_broadcast_and_mid_turn_session_snapshot(self, tmp_path: Path) -> None:
        gate = asyncio.Event()
        fake_llm = FakeLLMRouter(chunks=["Part 1 ", "Part 2"], gate=gate)
        app = create_app(deps=_deps(tmp_path / "home", fake_llm))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token_a = _pair_device(client, app, "Desktop")
            token_b = _pair_device(client, app, "Phone")
            token_c = _pair_device(client, app, "Tablet")

            with (
                client.websocket_connect("/ws/agent") as ws_a,
                client.websocket_connect("/ws/agent") as ws_b,
            ):
                ws_a.send_json({"type": "auth.hello", "token": token_a})
                ws_b.send_json({"type": "auth.hello", "token": token_b})
                assert ws_a.receive_json()["type"] == "session.snapshot"
                assert ws_b.receive_json()["type"] == "session.snapshot"

                # Device A submits prompt; both A and B receive live frames
                ws_a.send_json(
                    {"type": "prompt.send", "client_msg_id": "multi-1", "text": "Sync test"}
                )
                a_events = _recv_until(ws_a, lambda e: e["type"] == "token.delta")
                b_events = _recv_until(ws_b, lambda e: e["type"] == "token.delta")
                turn_id = next(e["turn_id"] for e in a_events if e["type"] == "status.update")
                assert any(e["type"] == "token.delta" and e["delta"] == "Part 1 " for e in b_events)

                # Device C joins mid-Turn and immediately gets active Turn state + buffered_text
                with client.websocket_connect("/ws/agent") as ws_c:
                    ws_c.send_json({"type": "auth.hello", "token": token_c})
                    snap_c = ws_c.receive_json()
                    assert snap_c["type"] == "session.snapshot"
                    assert snap_c["latest_seq"] == 1
                    assert snap_c["turn_id"] == turn_id
                    assert snap_c["mascot_state"] == "thinking"
                    assert snap_c["buffered_text"] == "Part 1 "

                    # Release gate; all 3 devices receive remaining delta & final message
                    gate.set()
                    for sock in (ws_a, ws_b, ws_c):
                        done_events = _recv_until(
                            sock,
                            lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                        )
                        final_msg = done_events[-1]
                        assert final_msg["seq"] == 2
                        assert final_msg["content"] == "Part 1 Part 2"

    def test_llm_error_emits_turn_error_and_allows_subsequent_turn(self, tmp_path: Path) -> None:
        fake_llm = FakeLLMRouter(error=RuntimeError("Upstream provider unavailable"))
        app = create_app(deps=_deps(tmp_path / "home", fake_llm))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "err-1", "text": "Fail once"})
                events = _recv_until(ws, lambda e: e["type"] == "turn.error")
                err = events[-1]
                assert err["code"] == "llm_error"
                assert err["retryable"] is True
                assert "Upstream provider unavailable" in err["message"]

                # Recover and run a second Turn cleanly
                fake_llm.error = None
                fake_llm.chunks = ["Recovered!"]
                ws.send_json({"type": "prompt.send", "client_msg_id": "ok-2", "text": "Try again"})
                ok_events = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                assert ok_events[-1]["content"] == "Recovered!"

    async def test_litellm_router_satisfies_protocol_and_fails_loudly_without_model(
        self, tmp_path: Path
    ) -> None:
        router = LiteLLMRouter(env={"PURRCY_HOME": str(tmp_path / "home")})
        assert isinstance(router, LLMRouter)
        with pytest.raises(RuntimeError, match="No LLM model is configured"):
            async for _ in router.stream_complete("chat", [{"role": "user", "content": "hi"}]):
                pass
