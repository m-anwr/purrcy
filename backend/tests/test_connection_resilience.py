"""Tests for Host Node connection resilience: keepalives, disconnect survival, and replay."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.secrets import InMemorySecretStore


class _GatedFakeLLMRouter:
    def __init__(
        self,
        chunks: list[str],
        gate: asyncio.Event | None = None,
        done: asyncio.Event | None = None,
    ) -> None:
        self.chunks = chunks
        self.gate = gate
        self.done = done
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        self.calls.append((role, messages))
        return "".join(self.chunks)

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        self.calls.append((role, messages))
        for idx, chunk in enumerate(self.chunks):
            yield chunk
            if idx == 0 and self.gate is not None:
                await self.gate.wait()
        if self.done is not None:
            self.done.set()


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


def _deps(home: Path, llm_router: _GatedFakeLLMRouter) -> HostNodeDeps:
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


def _wait_until(predicate: Callable[[], bool], timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for condition")


class TestConnectionResilienceAndReplay:
    def test_inflight_turn_completes_across_client_disconnect_and_replays_via_after_seq(
        self, tmp_path: Path
    ) -> None:
        gate = asyncio.Event()
        fake_llm = _GatedFakeLLMRouter(chunks=["Part 1 ", "Part 2"], gate=gate)
        app = create_app(deps=_deps(tmp_path / "home", fake_llm))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Phone")
            headers = {"Authorization": f"Bearer {token}"}

            # Client starts a Turn, receives seq=1 + first delta, then drops its connection
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                assert ws.receive_json()["type"] == "session.snapshot"

                ws.send_json(
                    {"type": "prompt.send", "client_msg_id": "drop-1", "text": "Survive drop"}
                )
                events = _recv_until(ws, lambda e: e["type"] == "token.delta")
                user_msg = next(
                    e for e in events if e["type"] == "timeline.message" and e["role"] == "user"
                )
                assert user_msg["seq"] == 1

            # Zero clients connected: release the gate and let the Turn complete on Host Node
            gate.set()
            _wait_until(
                lambda: (
                    client.get("/api/timeline?after_seq=1", headers=headers).json()["latest_seq"]
                    == 2
                )
            )

            # Client reconnects: snapshot reports latest_seq=2, turn_id=None
            with client.websocket_connect("/ws/agent") as ws_reconnected:
                ws_reconnected.send_json({"type": "auth.hello", "token": token})
                snap = ws_reconnected.receive_json()
                assert snap["type"] == "session.snapshot"
                assert snap["latest_seq"] == 2
                assert snap["turn_id"] is None

            # REST after_seq=1 replays only the missed assistant message
            replay = client.get("/api/timeline?after_seq=1", headers=headers)
            assert replay.status_code == 200
            body = replay.json()
            assert body["latest_seq"] == 2
            assert len(body["messages"]) == 1
            assert body["messages"][0]["seq"] == 2
            assert body["messages"][0]["role"] == "assistant"
            assert body["messages"][0]["content"] == "Part 1 Part 2"

    def test_reconnect_mid_turn_receives_snapshot_ping_pong_and_finishes_stream(
        self, tmp_path: Path
    ) -> None:
        gate = asyncio.Event()
        fake_llm = _GatedFakeLLMRouter(chunks=["Alpha ", "Beta"], gate=gate)
        app = create_app(deps=_deps(tmp_path / "home", fake_llm))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Laptop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()
                ws.send_json(
                    {"type": "prompt.send", "client_msg_id": "mid-1", "text": "Keep going"}
                )
                events = _recv_until(ws, lambda e: e["type"] == "token.delta")
                turn_id = next(e["turn_id"] for e in events if e["type"] == "status.update")

            # Reconnect while Turn is still in-flight
            with client.websocket_connect("/ws/agent") as ws2:
                ws2.send_json({"type": "auth.hello", "token": token})
                snap = ws2.receive_json()
                assert snap["type"] == "session.snapshot"
                assert snap["latest_seq"] == 1
                assert snap["turn_id"] == turn_id
                assert snap["mascot_state"] == "thinking"
                assert snap["buffered_text"] == "Alpha "

                # Ping/pong works while Turn is active
                ws2.send_json({"type": "ping", "ts": 987654})
                pong = ws2.receive_json()
                assert pong == {"type": "pong", "ts": 987654}

                # Release gate and observe remaining delta + final persisted assistant message
                gate.set()
                done_events = _recv_until(
                    ws2,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                assert any(e["type"] == "token.delta" and e["delta"] == "Beta" for e in done_events)
                final_msg = done_events[-1]
                assert final_msg["seq"] == 2
                assert final_msg["content"] == "Alpha Beta"

    def test_retry_same_client_msg_id_after_disconnect_does_not_duplicate_turn(
        self, tmp_path: Path
    ) -> None:
        gate = asyncio.Event()
        fake_llm = _GatedFakeLLMRouter(chunks=["Done ", "once."], gate=gate)
        app = create_app(deps=_deps(tmp_path / "home", fake_llm))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Tablet")
            headers = {"Authorization": f"Bearer {token}"}

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()
                ws.send_json(
                    {"type": "prompt.send", "client_msg_id": "idem-drop", "text": "Only once"}
                )
                _recv_until(ws, lambda e: e["type"] == "token.delta")

            gate.set()
            _wait_until(
                lambda: (
                    client.get("/api/timeline?after_seq=1", headers=headers).json()["latest_seq"]
                    == 2
                )
            )

            # Reconnect and re-send the exact same client_msg_id (fallback safety net)
            with client.websocket_connect("/ws/agent") as ws2:
                ws2.send_json({"type": "auth.hello", "token": token})
                snap = ws2.receive_json()
                assert snap["latest_seq"] == 2

                ws2.send_json(
                    {"type": "prompt.send", "client_msg_id": "idem-drop", "text": "Only once"}
                )
                replayed = _recv_until(
                    ws2,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                assert [m["seq"] for m in replayed if m["type"] == "timeline.message"] == [1, 2]
                chat_calls = [call for call in fake_llm.calls if call[0] == "chat"]
                assert len(chat_calls) == 1

            timeline = client.get("/api/timeline", headers=headers).json()
            assert timeline["latest_seq"] == 2
            assert len(timeline["messages"]) == 2
