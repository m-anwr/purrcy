"""Integration tests for moving an active foreground Turn to a background Agent Task."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMStreamItem, LLMTextDelta, LLMToolCall
from purrcy.secrets import InMemorySecretStore


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.2, 0.3, 0.4, 0.5] for _ in texts]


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
    allowlist_prefixes: list[str] | None = None,
    approval_timeout_seconds: float = 300.0,
    extra_env: dict[str, str] | None = None,
) -> HostNodeDeps:
    env: dict[str, str] = {"PURRCY_HOME": str(home)}
    if working_dir is not None:
        env["PURRCY_TOOLS_DEFAULT_WORKING_DIR"] = str(working_dir)
    if allowlist_prefixes:
        env["PURRCY_TOOLS_SHELL_ALLOWLIST_PREFIXES"] = ",".join(allowlist_prefixes)
    if extra_env:
        env.update(extra_env)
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
    ws: Any, predicate: Callable[[dict[str, Any]], bool], limit: int = 80
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for _ in range(limit):
        event = cast(dict[str, Any], ws.receive_json())
        events.append(event)
        if predicate(event):
            return events
    raise AssertionError(f"Condition not met after {limit} events; saw: {events}")


class _GatedThinkingLLMRouter:
    """Blocks the first prompt before emitting any token.delta until released."""

    def __init__(self) -> None:
        self.first_call_entered = threading.Event()
        self.release_first_call = threading.Event()
        self.first_prompt_call_count = 0
        self.calls: list[list[dict[str, Any]]] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return '{"facts": []}'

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
        self.calls.append([dict(m) for m in messages])
        last_user = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        if "[Background Task Completion Update]" in last_user:
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Your background analysis finished: found 3 key modules.")
            return

        if "Analyze the repository" in last_user:
            self.first_prompt_call_count += 1
            self.first_call_entered.set()
            while not self.release_first_call.is_set():
                await asyncio.sleep(0.01)
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Deep analysis complete: found 3 key modules.")
            return

        yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
        yield LLMTextDelta(delta=f"Quick reply to: {last_user}")


def test_move_to_background_during_thinking_unlocks_composer_and_delivers_followup(
    tmp_path: Path,
) -> None:
    """Promoting a thinking Turn creates an Agent Task without restarting and unlocks chat."""
    router = _GatedThinkingLLMRouter()
    app = create_app(deps=_deps(tmp_path / "home", router))

    with TestClient(app) as client:
        token = _pair_device(client, app, "Desktop")
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            snap = ws.receive_json()
            assert snap["type"] == "session.snapshot"

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-bg-think-1",
                    "text": "Analyze the repository architecture thoroughly",
                }
            )
            start_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "status.update" and ev.get("mascot_state") == "thinking"
                ),
            )
            turn_id = str(
                next(ev["turn_id"] for ev in start_events if ev.get("type") == "status.update")
            )

            assert router.first_call_entered.wait(timeout=3.0)

            # Promote the active thinking Turn to the background before any token.delta
            ws.send_json({"type": "turn.background", "turn_id": turn_id})

            promo_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and ev.get("turn_id") == turn_id
                ),
            )
            bg_started = next(
                (
                    ev["task"]
                    for ev in promo_events
                    if ev.get("type") == "background.updated"
                    and ev["task"].get("origin_turn_id") == turn_id
                ),
                None,
            )
            assert bg_started is not None
            task_id = str(bg_started["task_id"])
            assert bg_started["kind"] == "agent"
            assert bg_started["status"] == "running"

            ack_msg = next(
                ev
                for ev in promo_events
                if ev.get("type") == "timeline.message"
                and ev.get("role") == "assistant"
                and ev.get("turn_id") == turn_id
            )
            assert "background" in str(ack_msg["content"]).lower()

            # Foreground Turn trace is marked 'backgrounded'
            trace_resp = client.get(f"/api/turns/{turn_id}/trace", headers=headers)
            assert trace_resp.status_code == 200
            assert trace_resp.json()["status"] == "backgrounded"

            # Composer is immediately unlocked: send an unrelated foreground Turn right away
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-fg-concurrent",
                    "text": "What is 2 + 2?",
                }
            )
            fg_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "Quick reply to: What is 2 + 2?" in str(ev.get("content", ""))
                ),
            )
            assert any(ev.get("type") == "token.delta" for ev in fg_events)

            # Release the promoted LLM call — it must finish without restarting
            router.release_first_call.set()

            followup_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "found 3 key modules" in str(ev.get("content", ""))
                ),
            )
            assert any(
                ev.get("type") == "background.updated"
                and ev["task"].get("task_id") == task_id
                and ev["task"].get("status") == "completed"
                for ev in followup_events
            )

            # Verify no restart happened (LLM called once for the original prompt)
            assert router.first_prompt_call_count == 1

            # Verify Background Task trace recorded the result
            bg_trace = client.get(f"/api/background-tasks/{task_id}", headers=headers)
            assert bg_trace.status_code == 200
            body = bg_trace.json()
            assert body["status"] == "completed"
            assert body["origin_turn_id"] == turn_id
            assert "found 3 key modules" in str(body["output_text"])


class _StreamingThenGatedLLMRouter:
    """Emits a first token.delta immediately, then blocks until released."""

    def __init__(self) -> None:
        self.release_rest = threading.Event()

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return '{"facts": []}'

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
        yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
        yield LLMTextDelta(delta="Hello ")
        while not self.release_rest.is_set():
            await asyncio.sleep(0.01)
        yield LLMTextDelta(delta="world!")


def test_move_to_background_rejected_after_first_token_delta(tmp_path: Path) -> None:
    """Once token.delta streaming starts, turn.background is safely ignored."""
    router = _StreamingThenGatedLLMRouter()
    app = create_app(deps=_deps(tmp_path / "home", router))

    with TestClient(app) as client:
        token = _pair_device(client, app, "Desktop")
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            assert ws.receive_json()["type"] == "session.snapshot"

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-after-delta",
                    "text": "Say hello",
                }
            )
            delta_events = _recv_until(ws, lambda ev: ev.get("type") == "token.delta")
            turn_id = str(
                next(ev["turn_id"] for ev in delta_events if ev.get("type") == "token.delta")
            )

            # Attempt to background after streaming has already begun
            ws.send_json({"type": "turn.background", "turn_id": turn_id})
            router.release_rest.set()

            finish_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and ev.get("turn_id") == turn_id
                ),
            )
            assert not any(ev.get("type") == "background.updated" for ev in finish_events)
            final_msg = next(ev for ev in finish_events if ev.get("type") == "timeline.message")
            assert final_msg["content"] == "Hello world!"

            trace_resp = client.get(f"/api/turns/{turn_id}/trace", headers=headers)
            assert trace_resp.status_code == 200
            assert trace_resp.json()["status"] == "completed"

            bg_list = client.get("/api/background-tasks", headers=headers)
            assert bg_list.status_code == 200
            assert bg_list.json()["total"] == 0


class _MidToolRunLLMRouter:
    """Step 1 invokes a gated shell_run; Step 2 summarizes tool output; Follow-up synthesizes."""

    def __init__(self, command: str) -> None:
        self._command = command
        self.second_step_messages: list[dict[str, Any]] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return '{"facts": []}'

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
        last_user = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        if "[Background Task Completion Update]" in last_user:
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Tool task done: TOOL_PAYLOAD_OK.")
            return

        has_tool_result = any(m.get("role") == "tool" for m in messages)
        if not has_tool_result:
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMToolCall(
                call_id="call_shell_1",
                name="shell_run",
                arguments=json.dumps({"command": self._command}),
            )
            return

        self.second_step_messages = [dict(m) for m in messages]
        tool_out = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "tool"),
            "",
        )
        yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
        yield LLMTextDelta(delta=f"Observed tool output: {tool_out.strip()}")


def test_move_to_background_during_tool_run_preserves_in_flight_tool_and_history(
    tmp_path: Path,
) -> None:
    """Promoting mid-Tool Run keeps the subprocess running and preserves message history."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    started_file = workspace / "started.txt"
    release_file = workspace / "release.txt"
    runs_file = workspace / "runs.log"

    # Script appends 1 line per invocation, signals readiness, and waits for release_file
    script = workspace / "slow_tool.py"
    script.write_text(
        "import pathlib, time\n"
        f"with open({str(runs_file)!r}, 'a', encoding='utf-8') as f:\n"
        "    f.write('run\\n')\n"
        f"pathlib.Path({str(started_file)!r}).write_text('ready', encoding='utf-8')\n"
        f"while not pathlib.Path({str(release_file)!r}).exists():\n"
        "    time.sleep(0.02)\n"
        "print('TOOL_PAYLOAD_OK')\n",
        encoding="utf-8",
    )
    command = f"python3 {script}"
    router = _MidToolRunLLMRouter(command=command)
    app = create_app(
        deps=_deps(
            tmp_path / "home",
            router,
            working_dir=workspace,
            allowlist_prefixes=["python3"],
        )
    )

    with TestClient(app) as client:
        token = _pair_device(client, app, "Desktop")
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            assert ws.receive_json()["type"] == "session.snapshot"

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-mid-tool",
                    "text": "Run the diagnostic script",
                }
            )
            exec_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "status.update" and ev.get("mascot_state") == "executing"
                ),
            )
            turn_id = str(
                next(ev["turn_id"] for ev in exec_events if ev.get("type") == "status.update")
            )

            # Wait until the subprocess is actively executing
            deadline = time.monotonic() + 3.0
            while not started_file.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert started_file.exists()

            # Promote while shell_run is mid-flight
            ws.send_json({"type": "turn.background", "turn_id": turn_id})
            promo_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and ev.get("turn_id") == turn_id
                ),
            )
            bg_started = next(
                ev["task"]
                for ev in promo_events
                if ev.get("type") == "background.updated"
                and ev["task"].get("origin_turn_id") == turn_id
            )
            task_id = str(bg_started["task_id"])

            # Release the in-flight subprocess
            release_file.write_text("go", encoding="utf-8")

            followup_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "TOOL_PAYLOAD_OK" in str(ev.get("content", ""))
                ),
            )
            assert any(
                ev.get("type") == "background.updated"
                and ev["task"].get("task_id") == task_id
                and ev["task"].get("status") == "completed"
                for ev in followup_events
            )

            # Subprocess executed exactly once (never restarted!)
            assert runs_file.read_text(encoding="utf-8").splitlines() == ["run"]

            # Accumulated message history (original user prompt + tool call + tool result) preserved
            assert any(
                m.get("role") == "tool" and "TOOL_PAYLOAD_OK" in str(m.get("content", ""))
                for m in router.second_step_messages
            )

            bg_trace = client.get(f"/api/background-tasks/{task_id}", headers=headers)
            assert bg_trace.status_code == 200
            body = bg_trace.json()
            assert body["status"] == "completed"
            assert any(tr["tool_name"] == "shell_run" for tr in body["tool_runs"])


class _MidApprovalLLMRouter:
    """Step 1 calls file_write (triggers Approval Gate); Step 2 confirms; Follow-up reports."""

    def __init__(self, target_path: Path) -> None:
        self._target_path = target_path
        self.write_tool_call_count = 0

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return '{"facts": []}'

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
        last_user = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        if "[Background Task Completion Update]" in last_user:
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Finished writing promoted.txt in the background.")
            return

        if "Quick ping" in last_user:
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Pong!")
            return

        has_tool_result = any(m.get("role") == "tool" for m in messages)
        if not has_tool_result:
            self.write_tool_call_count += 1
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMToolCall(
                call_id="call_write_1",
                name="file_write",
                arguments=json.dumps(
                    {
                        "path": str(self._target_path),
                        "content": "written-after-promotion",
                    }
                ),
            )
            return

        yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
        yield LLMTextDelta(delta="Wrote promoted.txt successfully.")


def test_move_to_background_during_approval_gate_promotes_gate_without_expiry(
    tmp_path: Path,
) -> None:
    """Promoting a Turn paused on an Approval Gate moves the gate to background without expiry."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "promoted.txt"
    router = _MidApprovalLLMRouter(target_path=target)
    # Short foreground expiry (0.35s) to prove promotion clears the expiry timer
    app = create_app(
        deps=_deps(
            tmp_path / "home",
            router,
            working_dir=workspace,
            approval_timeout_seconds=0.35,
        )
    )

    with TestClient(app) as client:
        token = _pair_device(client, app, "Desktop")
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            assert ws.receive_json()["type"] == "session.snapshot"

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-mid-approval",
                    "text": "Create promoted.txt in workspace",
                }
            )
            gate_events = _recv_until(ws, lambda ev: ev.get("type") == "approval.request")
            fg_gate = next(ev for ev in gate_events if ev.get("type") == "approval.request")
            approval_id = str(fg_gate["approval_id"])
            turn_id = str(fg_gate["turn_id"])
            assert fg_gate["source"] == "turn"
            assert fg_gate["expires_at"] is not None

            # Promote the Turn while paused on the foreground Approval Gate
            ws.send_json({"type": "turn.background", "turn_id": turn_id})
            promo_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and ev.get("turn_id") == turn_id
                ),
            )
            bg_started = next(
                ev["task"]
                for ev in promo_events
                if ev.get("type") == "background.updated"
                and ev["task"].get("origin_turn_id") == turn_id
            )
            task_id = str(bg_started["task_id"])
            assert bg_started["status"] == "awaiting_approval"

            promoted_gate = next(
                ev
                for ev in promo_events
                if ev.get("type") == "approval.request" and ev.get("approval_id") == approval_id
            )
            assert promoted_gate["source"] == "background_task"
            assert promoted_gate["background_task_id"] == task_id
            assert promoted_gate["background_task_title"]
            assert promoted_gate["expires_at"] is None

            # Wait past the original 0.35s foreground expiry; gate must remain pending
            time.sleep(0.5)

            # Foreground chat works while the promoted background gate is still waiting
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-quick-ping",
                    "text": "Quick ping",
                }
            )
            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and ev.get("content") == "Pong!"
                ),
            )

            # Reconnect snapshot still includes the waiting background gate with expires_at=None
            with client.websocket_connect(
                "/ws/agent", headers={"Origin": "http://localhost:3000"}
            ) as ws2:
                ws2.send_json({"type": "auth.hello", "token": token})
                snap2 = ws2.receive_json()
                assert snap2["type"] == "session.snapshot"
                assert any(
                    g["approval_id"] == approval_id
                    and g["source"] == "background_task"
                    and g["background_task_id"] == task_id
                    and g["expires_at"] is None
                    for g in snap2["pending_approvals"]
                )

            # Approve the promoted gate — waiting file_write resumes without restarting
            ws.send_json(
                {
                    "type": "approval.respond",
                    "approval_id": approval_id,
                    "decision": "approve",
                }
            )
            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "promoted.txt" in str(ev.get("content", ""))
                ),
            )

            assert target.read_text(encoding="utf-8") == "written-after-promotion"
            assert router.write_tool_call_count == 1

            bg_trace = client.get(f"/api/background-tasks/{task_id}", headers=headers)
            assert bg_trace.status_code == 200
            assert bg_trace.json()["status"] == "completed"


def test_cancelling_promoted_background_task_preserves_backgrounded_turn_status(
    tmp_path: Path,
) -> None:
    """Cancelling a promoted Agent Task marks the task cancelled without emitting turn.error."""
    router = _GatedThinkingLLMRouter()
    app = create_app(deps=_deps(tmp_path / "home", router))

    with TestClient(app) as client:
        token = _pair_device(client, app, "Desktop")
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            assert ws.receive_json()["type"] == "session.snapshot"

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-bg-cancel",
                    "text": "Analyze the repository for cancel test",
                }
            )
            start_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "status.update" and ev.get("mascot_state") == "thinking"
                ),
            )
            turn_id = str(
                next(ev["turn_id"] for ev in start_events if ev.get("type") == "status.update")
            )
            assert router.first_call_entered.wait(timeout=3.0)

            ws.send_json({"type": "turn.background", "turn_id": turn_id})
            promo_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and ev.get("turn_id") == turn_id
                ),
            )
            task_id = str(
                next(
                    ev["task"]["task_id"]
                    for ev in promo_events
                    if ev.get("type") == "background.updated"
                    and ev["task"].get("origin_turn_id") == turn_id
                )
            )

            # Cancel the promoted background task
            ws.send_json({"type": "background.cancel", "task_id": task_id})
            cancel_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "background.updated"
                    and ev["task"].get("task_id") == task_id
                    and ev["task"].get("status") == "cancelled"
                ),
            )
            assert not any(ev.get("type") == "turn.error" for ev in cancel_events)

            trace_resp = client.get(f"/api/turns/{turn_id}/trace", headers=headers)
            assert trace_resp.status_code == 200
            assert trace_resp.json()["status"] == "backgrounded"

            bg_trace = client.get(f"/api/background-tasks/{task_id}", headers=headers)
            assert bg_trace.status_code == 200
            assert bg_trace.json()["status"] == "cancelled"


class _SpawnThenGatedThinkingLLMRouter:
    """Spawns a shell task on Turn 1, blocks Turn 2 during thinking, and handles follow-ups."""

    def __init__(self, shell_command: str) -> None:
        self._shell_command = shell_command
        self.thinking_entered = threading.Event()
        self.release_thinking = threading.Event()

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return '{"facts": []}'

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
        last_user = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        if "[Background Task Completion Update]" in last_user:
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            if "QUEUED_SHELL_DONE" in last_user:
                yield LLMTextDelta(delta="Follow-up drained: QUEUED_SHELL_DONE.")
            else:
                yield LLMTextDelta(delta="Follow-up drained: promoted turn finished.")
            return

        if "Start gated shell" in last_user:
            has_tool_result = any(m.get("role") == "tool" for m in messages)
            if not has_tool_result:
                yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
                yield LLMToolCall(
                    call_id="call_bg_shell_1",
                    name="background_shell_spawn",
                    arguments=json.dumps(
                        {"title": "Gated shell job", "command": self._shell_command}
                    ),
                )
                return
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Started Gated shell job in background.")
            return

        if "Deep foreground research" in last_user:
            self.thinking_entered.set()
            while not self.release_thinking.is_set():
                await asyncio.sleep(0.01)
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Deep research complete.")
            return

        yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
        yield LLMTextDelta(delta=f"Echo: {last_user}")


def test_move_to_background_drains_queued_reactive_followup_immediately(
    tmp_path: Path,
) -> None:
    """Promoting a foreground Turn drains any completion notifications queued while it ran."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    release_flag = workspace / "release_shell.flag"
    script = workspace / "gated_shell.py"
    script.write_text(
        "import pathlib, time\n"
        f"while not pathlib.Path({str(release_flag)!r}).exists():\n"
        "    time.sleep(0.02)\n"
        "print('QUEUED_SHELL_DONE')\n",
        encoding="utf-8",
    )
    router = _SpawnThenGatedThinkingLLMRouter(shell_command=f"python3 {script}")
    app = create_app(
        deps=_deps(
            tmp_path / "home",
            router,
            working_dir=workspace,
            allowlist_prefixes=["python3"],
        )
    )

    with TestClient(app) as client:
        token = _pair_device(client, app, "Desktop")

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            assert ws.receive_json()["type"] == "session.snapshot"

            # Turn 1: spawn a Shell Task that waits on release_flag
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-spawn-shell",
                    "text": "Start gated shell",
                }
            )
            spawn_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "Started Gated shell job" in str(ev.get("content", ""))
                ),
            )
            shell_task_id = str(
                next(
                    ev["task"]["task_id"]
                    for ev in spawn_events
                    if ev.get("type") == "background.updated" and ev["task"].get("kind") == "shell"
                )
            )

            # Turn 2: start a slow foreground Turn that blocks in thinking
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-fg-blocker",
                    "text": "Deep foreground research",
                }
            )
            fg_start = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "status.update" and ev.get("mascot_state") == "thinking"
                ),
            )
            fg_turn_id = str(
                next(ev["turn_id"] for ev in fg_start if ev.get("type") == "status.update")
            )
            assert router.thinking_entered.wait(timeout=3.0)

            # Finish the Shell Task while Turn 2 is occupying the foreground slot
            release_flag.write_text("go", encoding="utf-8")
            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "background.updated"
                    and ev["task"].get("task_id") == shell_task_id
                    and ev["task"].get("status") == "completed"
                ),
            )

            # Move Turn 2 to background while its LLM call remains blocked
            ws.send_json({"type": "turn.background", "turn_id": fg_turn_id})

            # The queued reactive follow-up for the finished Shell Task must drain immediately
            # without needing any new user prompt or waiting for Turn 2 to finish.
            followup_received = threading.Event()
            seen_events: list[dict[str, Any]] = []

            def _wait_followup() -> None:
                try:
                    seen_events.extend(
                        _recv_until(
                            ws,
                            lambda ev: (
                                ev.get("type") == "timeline.message"
                                and ev.get("role") == "assistant"
                                and "Follow-up drained: QUEUED_SHELL_DONE."
                                in str(ev.get("content", ""))
                            ),
                        )
                    )
                    followup_received.set()
                except Exception:
                    pass

            reader = threading.Thread(target=_wait_followup, daemon=True)
            reader.start()
            got_followup = followup_received.wait(timeout=3.0)
            router.release_thinking.set()
            if not got_followup:
                # Unblock websocket reader if it stalled
                ws.close()
            reader.join(timeout=2.0)
            assert got_followup, (
                "Queued reactive follow-up stalled after Move to background; "
                f"saw events: {seen_events}"
            )


class _TimerThenGatedFollowupLLMRouter:
    """Starts a timer, blocks a later foreground Turn, then records reactive prompts."""

    def __init__(self) -> None:
        self.deep_entered = threading.Event()
        self.release_deep = threading.Event()
        self.reactive_prompts: list[str] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return '{"facts": []}'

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
        last_user = next(
            (str(m.get("content", "")) for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        if "[Background Task Completion Update]" in last_user:
            self.reactive_prompts.append(last_user)
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Still waiting on the kettle reminder.")
            return
        if "Start kettle timer" in last_user:
            has_tool_result = any(m.get("role") == "tool" for m in messages)
            if not has_tool_result:
                yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
                yield LLMToolCall(
                    call_id="call_kettle_timer",
                    name="background_shell_spawn",
                    arguments=json.dumps(
                        {
                            "title": "Kettle reminder (2 min)",
                            "command": "sleep 30",
                        }
                    ),
                )
                return
            yield LLMTextDelta(delta="Timer is running.")
            return
        if "Deep foreground research" in last_user:
            self.deep_entered.set()
            while not self.release_deep.is_set():
                await asyncio.sleep(0.01)
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Deep research complete.")
            return
        yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
        yield LLMTextDelta(delta=f"Echo: {last_user}")


def test_followup_prompt_marks_promoted_reply_and_lists_still_running_tasks(
    tmp_path: Path,
) -> None:
    """Follow-up context must not confuse a backgrounded reply with the user's timer finishing."""
    router = _TimerThenGatedFollowupLLMRouter()
    app = create_app(
        deps=_deps(
            tmp_path / "home",
            router,
            allowlist_prefixes=["sleep"],
        )
    )

    with TestClient(app) as client:
        token = _pair_device(client, app, "Desktop")

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            assert ws.receive_json()["type"] == "session.snapshot"

            # Turn 1: spawn a running Shell Task (auto-ends Turn with fixed confirmation)
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-kettle-timer",
                    "text": "Start kettle timer",
                }
            )
            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "Started Kettle reminder (2 min) in the background."
                    in str(ev.get("content", ""))
                ),
            )

            # Turn 2: a new foreground Turn that blocks in thinking before any text
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-deep-research",
                    "text": "Deep foreground research",
                }
            )
            start_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "status.update" and ev.get("mascot_state") == "thinking"
                ),
            )
            turn2_id = str(
                next(ev["turn_id"] for ev in start_events if ev.get("type") == "status.update")
            )
            assert router.deep_entered.wait(timeout=3.0)

            # Move Turn 2 to the background; its reply finishes the promoted Agent Task
            ws.send_json({"type": "turn.background", "turn_id": turn2_id})
            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and ev.get("turn_id") == turn2_id
                    and "background" in str(ev.get("content", "")).lower()
                ),
            )
            router.release_deep.set()

            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "Still waiting on the kettle reminder." in str(ev.get("content", ""))
                ),
            )

    assert router.reactive_prompts, "Expected a reactive follow-up prompt"
    prompt = router.reactive_prompts[-1]
    # The promoted task is labeled as the earlier reply continuing, not a finished request
    assert "moved to the background" in prompt
    assert "does NOT mean the user's original request" in prompt
    # The still-running Shell Task is listed with its elapsed time
    assert "Still running Background Tasks (NOT finished yet):" in prompt
    assert "Kettle reminder (2 min)" in prompt
    assert "status=running" in prompt
    assert "elapsed " in prompt


class _SpawnWithTextThenGatedRouter:
    """Spawns a Shell Task alongside text, then blocks the confirmation step."""

    def __init__(self) -> None:
        self.second_step_entered = threading.Event()
        self.release_second_step = threading.Event()

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return '{"facts": []}'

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
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        if not has_tool_result:
            yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
            yield LLMTextDelta(delta="Getting that timer running. ")
            yield LLMToolCall(
                call_id="call_text_spawn",
                name="background_shell_spawn",
                arguments=json.dumps({"title": "Kettle reminder", "command": "sleep 30"}),
            )
            return
        self.second_step_entered.set()
        while not self.release_second_step.is_set():
            await asyncio.sleep(0.01)
        yield LLMStepMetadata(model_provider="fake", model_id="fake-chat")
        yield LLMTextDelta(delta="All set, I'll remind you.")


def test_move_to_background_rejected_after_turn_spawned_background_task(
    tmp_path: Path,
) -> None:
    """A Turn that already spawned its own Background Task cannot be moved to background."""
    router = _SpawnWithTextThenGatedRouter()
    app = create_app(
        deps=_deps(
            tmp_path / "home",
            router,
            allowlist_prefixes=["sleep"],
        )
    )

    with TestClient(app) as client:
        token = _pair_device(client, app, "Desktop")

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            assert ws.receive_json()["type"] == "session.snapshot"

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-spawn-then-move",
                    "text": "Set a kettle timer",
                }
            )
            start_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "status.update" and ev.get("mascot_state") == "thinking"
                ),
            )
            turn_id = str(
                next(ev["turn_id"] for ev in start_events if ev.get("type") == "status.update")
            )
            assert router.second_step_entered.wait(timeout=3.0)

            portal = client.portal
            assert portal is not None
            moved = portal.call(lambda: app.state.turns.background_turn(turn_id))
            assert moved is False

            router.release_second_step.set()
            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "All set, I'll remind you." in str(ev.get("content", ""))
                ),
            )

    conn = sqlite3.connect(tmp_path / "home" / "purrcy.db")
    kind_counts = dict(
        conn.execute("SELECT kind, COUNT(*) FROM background_tasks GROUP BY kind").fetchall()
    )
    turn_status = conn.execute("SELECT status FROM turns WHERE turn_id = ?", (turn_id,)).fetchone()[
        0
    ]
    conn.close()
    assert kind_counts == {"shell": 1}
    assert turn_status == "completed"


class _AutoEndProbeRouter:
    """Spawns a Shell Task with no text; fails loudly if a confirmation step is requested."""

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return '{"facts": []}'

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
        self.calls += 1
        if self.calls > 1:
            raise AssertionError("Turn should end after a spawn-only tool step")
        yield LLMToolCall(
            call_id="call_auto_end",
            name="background_shell_spawn",
            arguments=json.dumps({"title": "Kettle reminder (2 min)", "command": "sleep 30"}),
        )


def test_spawn_only_turn_ends_immediately_with_fixed_confirmation(tmp_path: Path) -> None:
    """A Turn whose only action is spawning a Background Task skips the extra LLM step."""
    router = _AutoEndProbeRouter()
    app = create_app(
        deps=_deps(
            tmp_path / "home",
            router,
            allowlist_prefixes=["sleep"],
        )
    )

    with TestClient(app) as client:
        token = _pair_device(client, app, "Desktop")

        with client.websocket_connect(
            "/ws/agent", headers={"Origin": "http://localhost:3000"}
        ) as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            assert ws.receive_json()["type"] == "session.snapshot"

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg-auto-end",
                    "text": "Remind me in 2 minutes about the kettle",
                }
            )
            events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message"
                    and ev.get("role") == "assistant"
                    and "Started Kettle reminder (2 min) in the background."
                    in str(ev.get("content", ""))
                ),
            )
            ack = next(
                ev
                for ev in events
                if ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
            )
            assert ack["content"] == (
                "Started Kettle reminder (2 min) in the background. "
                "I'll message you when it's done."
            )
            assert any(
                ev.get("type") == "background.updated" and ev["task"].get("status") == "running"
                for ev in events
            )

    assert router.calls == 1
