"""Integration tests for the shared Approval Gate queue across /ws/agent and ApprovalCoordinator."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStreamItem, LLMTextDelta, LLMToolCall
from purrcy.secrets import InMemorySecretStore


class _ScriptedToolLLMRouter:
    def __init__(self, steps: list[list[LLMStreamItem]]) -> None:
        self._steps = list(steps)

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return ""

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        yield ""

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        if not self._steps:
            yield LLMTextDelta(delta="Done.")
            return
        step = self._steps.pop(0)
        for item in step:
            yield item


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
    approval_timeout_seconds: float = 300.0,
) -> HostNodeDeps:
    env: dict[str, str] = {"PURRCY_HOME": str(home)}
    if working_dir is not None:
        env["PURRCY_TOOLS_DEFAULT_WORKING_DIR"] = str(working_dir)
    return HostNodeDeps(
        llm_router=llm_router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=_FakeTunnelProvider(),
        env=env,
        approval_timeout_seconds=approval_timeout_seconds,
    )


def _pair_device(client: Any, app: Any, name: str) -> str:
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


class TestSharedApprovalGateQueue:
    def test_foreground_gate_populates_pending_approvals_with_source_and_expiry(
        self, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_w1",
                        name="file_write",
                        arguments=json.dumps({"path": "out.txt", "content": "hello"}),
                    )
                ],
                [LLMTextDelta(delta="Done.")],
            ]
        )
        app = create_app(
            deps=_deps(tmp_path / "home", llm, working_dir=workdir, approval_timeout_seconds=120.0)
        )

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token1 = _pair_device(client, app, "Laptop")
            token2 = _pair_device(client, app, "Phone")

            with client.websocket_connect("/ws/agent") as ws1:
                ws1.send_json({"type": "auth.hello", "token": token1})
                snap1 = ws1.receive_json()
                assert snap1["type"] == "session.snapshot"
                assert snap1["pending_approvals"] == []

                ws1.send_json({"type": "prompt.send", "client_msg_id": "q-1", "text": "Write file"})
                events = _recv_until(ws1, lambda e: e["type"] == "approval.request")
                req = events[-1]
                assert req["source"] == "turn"
                assert req["turn_id"] is not None
                assert req["background_task_id"] is None
                assert req["background_task_title"] is None
                assert isinstance(req["expires_at"], str)
                datetime.fromisoformat(req["expires_at"])

                with client.websocket_connect("/ws/agent") as ws2:
                    ws2.send_json({"type": "auth.hello", "token": token2})
                    snap2 = ws2.receive_json()
                    assert snap2["type"] == "session.snapshot"
                    assert len(snap2["pending_approvals"]) == 1
                    queued = snap2["pending_approvals"][0]
                    assert queued["approval_id"] == req["approval_id"]
                    assert queued["source"] == "turn"
                    assert queued["expires_at"] == req["expires_at"]

                    ws2.send_json(
                        {
                            "type": "approval.respond",
                            "approval_id": req["approval_id"],
                            "decision": "approve",
                        }
                    )

                    rest1 = _recv_until(
                        ws1,
                        lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                    )
                    rest2 = _recv_until(
                        ws2,
                        lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                    )
                    resolved1 = next(e for e in rest1 if e["type"] == "approval.resolved")
                    resolved2 = next(e for e in rest2 if e["type"] == "approval.resolved")
                    assert resolved1["decision"] == "approve"
                    assert resolved1["source"] == "turn"
                    assert resolved2["approval_id"] == req["approval_id"]

    def test_queue_ordering_foreground_precedence_no_bg_expiry_and_multi_device_resolution(
        self, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_fg",
                        name="file_write",
                        arguments=json.dumps({"path": "fg.txt", "content": "fg"}),
                    )
                ],
                [LLMTextDelta(delta="Foreground done.")],
            ]
        )
        app = create_app(
            deps=_deps(tmp_path / "home", llm, working_dir=workdir, approval_timeout_seconds=120.0)
        )

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            portal = raw_client.portal
            assert portal is not None
            token1 = _pair_device(client, app, "Laptop")
            token2 = _pair_device(client, app, "Phone")

            with client.websocket_connect("/ws/agent") as ws1:
                ws1.send_json({"type": "auth.hello", "token": token1})
                ws1.receive_json()  # initial snapshot

                # Enqueue two background task Approval Gates (FIFO: B1 then B2)
                bg1_future = portal.start_task_soon(
                    lambda: app.state.approvals.request_approval(
                        source="background_task",
                        background_task_id="bg_1",
                        background_task_title="Run test suite",
                        tool_name="shell_run",
                        args={"command": "pytest"},
                    )
                )
                req_b1 = _recv_until(ws1, lambda e: e["type"] == "approval.request")[-1]
                assert req_b1["source"] == "background_task"
                assert req_b1["turn_id"] is None
                assert req_b1["background_task_id"] == "bg_1"
                assert req_b1["background_task_title"] == "Run test suite"
                assert req_b1["expires_at"] is None

                bg2_future = portal.start_task_soon(
                    lambda: app.state.approvals.request_approval(
                        source="background_task",
                        background_task_id="bg_2",
                        background_task_title="Deploy docs",
                        tool_name="file_write",
                        args={"path": "docs.md", "content": "hi"},
                    )
                )
                req_b2 = _recv_until(ws1, lambda e: e["type"] == "approval.request")[-1]
                assert req_b2["background_task_id"] == "bg_2"
                assert req_b2["expires_at"] is None

                # Reconnect while foreground is idle: snapshot hydrates background gates in FIFO
                with client.websocket_connect("/ws/agent") as ws_idle:
                    ws_idle.send_json({"type": "auth.hello", "token": token2})
                    idle_snap = ws_idle.receive_json()
                    assert idle_snap["turn_id"] is None
                    assert [g["approval_id"] for g in idle_snap["pending_approvals"]] == [
                        req_b1["approval_id"],
                        req_b2["approval_id"],
                    ]

                # Now start a foreground Turn that triggers an Approval Gate (F1)
                ws1.send_json({"type": "prompt.send", "client_msg_id": "q-2", "text": "Write fg"})
                req_f1 = _recv_until(ws1, lambda e: e["type"] == "approval.request")[-1]
                assert req_f1["source"] == "turn"
                assert req_f1["expires_at"] is not None

                # Reconnect on second device: foreground F1 MUST precede B1, B2
                with client.websocket_connect("/ws/agent") as ws2:
                    ws2.send_json({"type": "auth.hello", "token": token2})
                    snap2 = ws2.receive_json()
                    assert [g["approval_id"] for g in snap2["pending_approvals"]] == [
                        req_f1["approval_id"],
                        req_b1["approval_id"],
                        req_b2["approval_id"],
                    ]

                    # Resolve B2 out of order from ws2 (Phone) -> broadcast to ws1 and ws2
                    ws2.send_json(
                        {
                            "type": "approval.respond",
                            "approval_id": req_b2["approval_id"],
                            "decision": "approve",
                        }
                    )
                    res_b2_ws1 = _recv_until(
                        ws1,
                        lambda e: (
                            e["type"] == "approval.resolved"
                            and e["approval_id"] == req_b2["approval_id"]
                        ),
                    )[-1]
                    res_b2_ws2 = _recv_until(
                        ws2,
                        lambda e: (
                            e["type"] == "approval.resolved"
                            and e["approval_id"] == req_b2["approval_id"]
                        ),
                    )[-1]
                    assert res_b2_ws1["decision"] == "approve"
                    assert res_b2_ws1["source"] == "background_task"
                    assert res_b2_ws1["background_task_id"] == "bg_2"
                    assert res_b2_ws1["background_task_title"] == "Deploy docs"
                    assert res_b2_ws2 == res_b2_ws1
                    assert bg2_future.result(timeout=5.0) == (req_b2["approval_id"], "approve")

                    # Reject B1 from ws1 (Laptop)
                    ws1.send_json(
                        {
                            "type": "approval.respond",
                            "approval_id": req_b1["approval_id"],
                            "decision": "reject",
                        }
                    )
                    res_b1_ws2 = _recv_until(
                        ws2,
                        lambda e: (
                            e["type"] == "approval.resolved"
                            and e["approval_id"] == req_b1["approval_id"]
                        ),
                    )[-1]
                    assert res_b1_ws2["decision"] == "reject"
                    assert res_b1_ws2["background_task_id"] == "bg_1"
                    assert bg1_future.result(timeout=5.0) == (req_b1["approval_id"], "reject")

                    # Approve F1 from ws2 -> completes foreground Turn
                    ws2.send_json(
                        {
                            "type": "approval.respond",
                            "approval_id": req_f1["approval_id"],
                            "decision": "approve",
                        }
                    )
                    _recv_until(
                        ws1,
                        lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                    )

    def test_foreground_gate_expires_while_background_gate_waits_indefinitely(
        self, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_exp",
                        name="shell_run",
                        # `echo` is a built-in safe command (auto-approved); use a
                        # non-safe command so the foreground gate actually opens.
                        arguments=json.dumps({"command": "touch gate_expiry_probe.txt"}),
                    )
                ],
                [LLMTextDelta(delta="Timed out.")],
            ]
        )
        app = create_app(
            deps=_deps(tmp_path / "home", llm, working_dir=workdir, approval_timeout_seconds=0.15)
        )

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            portal = raw_client.portal
            assert portal is not None
            token = _pair_device(client, app, "Laptop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                bg_future = portal.start_task_soon(
                    lambda: app.state.approvals.request_approval(
                        source="background_task",
                        background_task_id="bg_wait",
                        background_task_title="Long build",
                        tool_name="shell_run",
                        args={"command": "make all"},
                    )
                )
                req_bg = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                assert req_bg["expires_at"] is None

                ws.send_json({"type": "prompt.send", "client_msg_id": "q-exp", "text": "Echo"})
                events = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                resolved_fg = next(e for e in events if e["type"] == "approval.resolved")
                assert resolved_fg["source"] == "turn"
                assert resolved_fg["decision"] == "expired"

                # Background gate must still be pending (did NOT auto-expire)
                assert not bg_future.done()
                with client.websocket_connect("/ws/agent") as ws2:
                    ws2.send_json({"type": "auth.hello", "token": token})
                    snap = ws2.receive_json()
                    assert [g["approval_id"] for g in snap["pending_approvals"]] == [
                        req_bg["approval_id"]
                    ]

                # Cleanly resolve background gate
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req_bg["approval_id"],
                        "decision": "approve",
                    }
                )
                assert bg_future.result(timeout=5.0) == (req_bg["approval_id"], "approve")

    def test_promote_to_background_drops_foreground_expiry_without_cancelling_future(
        self, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(steps=[])
        app = create_app(
            deps=_deps(tmp_path / "home", llm, working_dir=workdir, approval_timeout_seconds=0.2)
        )

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            portal = raw_client.portal
            assert portal is not None
            token = _pair_device(client, app, "Laptop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                gate_future = portal.start_task_soon(
                    lambda: app.state.approvals.request_approval(
                        source="turn",
                        turn_id="turn_promo",
                        tool_name="file_write",
                        args={"path": "a.txt", "content": "x"},
                        timeout_seconds=0.2,
                    )
                )
                req1 = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                assert req1["source"] == "turn"
                assert req1["expires_at"] is not None

                promoted = portal.call(
                    lambda: app.state.approvals.promote_to_background(
                        req1["approval_id"],
                        background_task_id="bg_promoted",
                        background_task_title="Moved task",
                    )
                )
                assert promoted is not None
                assert promoted.source == "background_task"
                assert promoted.expires_at is None

                req2 = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                assert req2["approval_id"] == req1["approval_id"]
                assert req2["source"] == "background_task"
                assert req2["background_task_id"] == "bg_promoted"
                assert req2["background_task_title"] == "Moved task"
                assert req2["expires_at"] is None

                # Wait past the original 0.2s foreground timeout — must NOT expire
                import time

                time.sleep(0.35)
                assert not gate_future.done()

                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req1["approval_id"],
                        "decision": "approve",
                    }
                )
                assert gate_future.result(timeout=5.0) == (req1["approval_id"], "approve")
