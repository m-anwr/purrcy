"""Integration tests for Background Task inspection, cancellation, traces, and Purrcy tools."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, cast

from starlette.testclient import TestClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStreamItem, LLMTextDelta, LLMToolCall
from purrcy.secrets import InMemorySecretStore


class _ScriptedToolLLMRouter:
    """Deterministic fake ToolCapableLLMRouter driven by scripted per-step responses."""

    def __init__(self, steps: list[list[LLMStreamItem]]) -> None:
        self._steps = list(steps)
        self.recorded_messages: list[list[dict[str, Any]]] = []
        self.recorded_tools: list[list[dict[str, Any]]] = []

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
        self.recorded_messages.append([dict(m) for m in messages])
        self.recorded_tools.append(list(tools))
        if not self._steps:
            yield LLMTextDelta(delta="Done.")
            return
        step = self._steps.pop(0)
        for item in step:
            yield item


class _GatedToolLLMRouter:
    """Fake ToolCapableLLMRouter that pauses a foreground Turn on an asyncio.Event."""

    def __init__(self, gate: asyncio.Event) -> None:
        self._gate = gate
        self.entered = asyncio.Event()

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
        self.entered.set()
        await self._gate.wait()
        yield LLMTextDelta(delta="Foreground turn completed cleanly.")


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


def _pid_alive(pid: int) -> bool:
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        with contextlib.suppress(OSError):
            stat_text = stat_path.read_text(encoding="utf-8", errors="ignore")
            rparen = stat_text.rfind(")")
            if rparen != -1:
                fields = stat_text[rparen + 2 :].split()
                if fields and fields[0] == "Z":
                    return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def test_rest_list_and_sanitized_background_task_trace(tmp_path: Path) -> None:
    """REST endpoints list Background Tasks and return full sanitized diagnostic traces."""
    home = tmp_path / "home"
    work = tmp_path / "work"
    work.mkdir()

    secret_api_key = "sk-proj-supersecretkey1234567890"
    secret_bearer = "Bearer eyJhbGciOiJIUzI1NiJ9.supersecrettoken"
    secret_gh = "ghp_1234567890abcdefghijklmnop"

    router = _ScriptedToolLLMRouter(
        steps=[
            [
                LLMToolCall(
                    call_id="call_secret_bg",
                    name="background_shell_spawn",
                    arguments=json.dumps(
                        {
                            "title": f"Deploy with {secret_api_key}",
                            # `echo` alone is a built-in safe command (auto-approved);
                            # wrap it in `sh -c` so the spawn opens an Approval Gate
                            # while still emitting the secrets for redaction checks.
                            "command": (
                                f"sh -c 'echo \"token={secret_api_key} "
                                f"{secret_bearer} {secret_gh}\"'"
                            ),
                        }
                    ),
                )
            ],
            [LLMTextDelta(delta="Started the background deploy job.")],
            [LLMTextDelta(delta="The deploy job completed.")],
        ]
    )
    app = create_app(deps=_deps(home, router, working_dir=work))

    with TestClient(app) as client:
        token = _pair_device(client, app, "desktop")
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "c_secret_1",
                    "text": "Run the deploy check",
                }
            )
            approval_events = _recv_until(ws, lambda e: e.get("type") == "approval.request")
            approval_id = str(
                next(e for e in approval_events if e.get("type") == "approval.request")[
                    "approval_id"
                ]
            )
            ws.send_json(
                {
                    "type": "approval.respond",
                    "approval_id": approval_id,
                    "decision": "approve",
                }
            )

            done_events = _recv_until(
                ws,
                lambda e: (
                    e.get("type") == "background.updated"
                    and e.get("task", {}).get("status") == "completed"
                ),
            )
            bg_task = next(
                e["task"]
                for e in done_events
                if e.get("type") == "background.updated"
                and e.get("task", {}).get("status") == "completed"
            )
            task_id = str(bg_task["task_id"])

        # List endpoint returns the task with sanitized title & summary
        list_resp = client.get("/api/background-tasks", headers=headers)
        assert list_resp.status_code == 200
        list_body = list_resp.json()
        assert list_body["total"] >= 1
        assert any(t["task_id"] == task_id for t in list_body["tasks"])
        listed = next(t for t in list_body["tasks"] if t["task_id"] == task_id)
        assert listed["kind"] == "shell"
        assert listed["status"] == "completed"
        assert secret_api_key not in listed["title"]
        assert "[REDACTED]" in listed["title"]

        # Active-only filter excludes completed task
        active_resp = client.get("/api/background-tasks?active_only=true", headers=headers)
        assert active_resp.status_code == 200
        assert all(t["task_id"] != task_id for t in active_resp.json()["tasks"])

        # Detail trace endpoint returns full sanitized trace and ordered Tool Runs
        trace_resp = client.get(f"/api/background-tasks/{task_id}", headers=headers)
        assert trace_resp.status_code == 200
        trace = trace_resp.json()
        assert trace["task_id"] == task_id
        assert trace["kind"] == "shell"
        assert trace["status"] == "completed"
        assert trace["exit_code"] == 0
        assert trace["working_dir"] == str(work.resolve())
        assert trace["created_at"]
        assert trace["started_at"]
        assert trace["completed_at"]

        serialized_trace = json.dumps(trace)
        assert secret_api_key not in serialized_trace
        assert "eyJhbGciOiJIUzI1NiJ9.supersecrettoken" not in serialized_trace
        assert secret_gh not in serialized_trace
        assert "[REDACTED]" in trace["brief_or_command"]
        assert "[REDACTED]" in (trace["output_text"] or "")

        assert len(trace["tool_runs"]) == 1
        tool_run = trace["tool_runs"][0]
        assert tool_run["ordinal"] == 1
        assert tool_run["tool_name"] == "shell_run"
        assert tool_run["approval_status"] == "approved"
        assert secret_api_key not in tool_run["args_json"]
        assert secret_gh not in (tool_run["output_text"] or "")

        # Unknown task returns 404
        missing_resp = client.get("/api/background-tasks/bg_does_not_exist", headers=headers)
        assert missing_resp.status_code == 404


def test_ws_background_cancel_kills_group_and_keeps_foreground_turn(
    tmp_path: Path,
) -> None:
    """WS background.cancel kills the full subprocess group, broadcasts to all devices,
    persists the cancelled trace, and leaves an active foreground Turn unaffected."""
    home = tmp_path / "home"
    work = tmp_path / "work"
    work.mkdir()
    child_pid_file = work / "child.pid"

    fg_gate = asyncio.Event()
    router = _GatedToolLLMRouter(fg_gate)
    app = create_app(deps=_deps(home, router, working_dir=work))

    with TestClient(app) as client:
        token_a = _pair_device(client, app, "desktop")
        token_b = _pair_device(client, app, "phone")
        headers_a = {"Authorization": f"Bearer {token_a}"}

        with (
            client.websocket_connect("/ws/agent") as ws_a,
            client.websocket_connect("/ws/agent") as ws_b,
        ):
            ws_a.send_json({"type": "auth.hello", "token": token_a})
            ws_b.send_json({"type": "auth.hello", "token": token_b})
            _ = ws_a.receive_json()
            _ = ws_b.receive_json()

            # Start a Shell Task that spawns a child sleep process and writes its PID
            cmd = (
                f'python3 -c "import subprocess, pathlib, time; '
                f"p = subprocess.Popen(['sleep', '60']); "
                f"pathlib.Path({str(child_pid_file)!r}).write_text(str(p.pid)); "
                f"print('child_ready', flush=True); time.sleep(60)\""
            )
            spawn_coro = app.state.background_tasks.spawn_shell_task(
                title="Long build with child",
                command=cmd,
                working_dir=str(work),
                timeout_seconds=60.0,
            )
            # Run spawn on the app's event loop via portal or helper
            # Instead, use a quick foreground spawn? Even cleaner: spawn via WS prompt or portal.
            # TestClient runs an anyio portal at client.portal!
            assert client.portal is not None
            snapshot = client.portal.call(lambda: spawn_coro)
            task_id = snapshot.task_id

            # Wait until child PID file is written and verify child is alive
            deadline = time.monotonic() + 5.0
            while not child_pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert child_pid_file.exists(), "Child process never wrote its PID"
            child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            assert _pid_alive(child_pid)

            # Start a foreground Turn that blocks on fg_gate
            ws_a.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "c_fg_active",
                    "text": "Keep thinking while I cancel the build",
                }
            )
            _recv_until(
                ws_a,
                lambda e: e.get("type") == "status.update" and e.get("mascot_state") == "thinking",
            )

            # Cancel the background task via WebSocket from device A
            ws_a.send_json({"type": "background.cancel", "task_id": task_id})

            # Both Paired Devices receive background.updated with status == "cancelled"
            _recv_until(
                ws_a,
                lambda e: (
                    e.get("type") == "background.updated"
                    and e.get("task", {}).get("task_id") == task_id
                    and e.get("task", {}).get("status") == "cancelled"
                ),
            )
            _recv_until(
                ws_b,
                lambda e: (
                    e.get("type") == "background.updated"
                    and e.get("task", {}).get("task_id") == task_id
                    and e.get("task", {}).get("status") == "cancelled"
                ),
            )

            # Child subprocess in the process group must be completely terminated
            kill_deadline = time.monotonic() + 3.0
            while _pid_alive(child_pid) and time.monotonic() < kill_deadline:
                time.sleep(0.05)
            assert not _pid_alive(child_pid), f"Orphan child process {child_pid} still alive!"

            # Release the foreground Turn and confirm it completes unaffected
            client.portal.call(fg_gate.set)
            fg_events = _recv_until(
                ws_a,
                lambda e: e.get("type") == "timeline.message" and e.get("role") == "assistant",
            )
            assistant_msg = next(
                e
                for e in fg_events
                if e.get("type") == "timeline.message" and e.get("role") == "assistant"
            )
            assert "Foreground turn completed cleanly." in assistant_msg["content"]

        # Persisted trace shows status='cancelled'
        trace_resp = client.get(f"/api/background-tasks/{task_id}", headers=headers_a)
        assert trace_resp.status_code == 200
        trace = trace_resp.json()
        assert trace["status"] == "cancelled"
        assert trace["completed_at"] is not None


def test_rest_cancel_background_task_parity_and_idempotency(tmp_path: Path) -> None:
    """POST /api/background-tasks/{task_id}/cancel kills process group, broadcasts update,
    persists cancelled trace, and is idempotent on already-terminal tasks."""
    home = tmp_path / "home"
    work = tmp_path / "work"
    work.mkdir()
    child_pid_file = work / "rest_child.pid"

    router = _ScriptedToolLLMRouter(steps=[])
    app = create_app(deps=_deps(home, router, working_dir=work))

    with TestClient(app) as client:
        token = _pair_device(client, app, "desktop")
        headers = {"Authorization": f"Bearer {token}"}

        # 404 on unknown task
        missing = client.post("/api/background-tasks/bg_missing/cancel", headers=headers)
        assert missing.status_code == 404

        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()

            cmd = (
                f'python3 -c "import subprocess, pathlib, time; '
                f"p = subprocess.Popen(['sleep', '60']); "
                f"pathlib.Path({str(child_pid_file)!r}).write_text(str(p.pid)); "
                f'time.sleep(60)"'
            )
            assert client.portal is not None
            snapshot = client.portal.call(
                lambda: app.state.background_tasks.spawn_shell_task(
                    title="REST cancel test",
                    command=cmd,
                    working_dir=str(work),
                    timeout_seconds=60.0,
                )
            )
            task_id = snapshot.task_id

            deadline = time.monotonic() + 5.0
            while not child_pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            assert _pid_alive(child_pid)

            cancel_resp = client.post(f"/api/background-tasks/{task_id}/cancel", headers=headers)
            assert cancel_resp.status_code == 200
            cancel_body = cancel_resp.json()
            assert cancel_body == {
                "task_id": task_id,
                "cancelled": True,
                "status": "cancelled",
            }

            # WS receives background.updated with status='cancelled'
            _recv_until(
                ws,
                lambda e: (
                    e.get("type") == "background.updated"
                    and e.get("task", {}).get("task_id") == task_id
                    and e.get("task", {}).get("status") == "cancelled"
                ),
            )

            kill_deadline = time.monotonic() + 3.0
            while _pid_alive(child_pid) and time.monotonic() < kill_deadline:
                time.sleep(0.05)
            assert not _pid_alive(child_pid)

            # Second cancel call is idempotent
            repeat_resp = client.post(f"/api/background-tasks/{task_id}/cancel", headers=headers)
            assert repeat_resp.status_code == 200
            assert repeat_resp.json() == {
                "task_id": task_id,
                "cancelled": False,
                "status": "cancelled",
            }


def test_foreground_tools_list_inspect_and_cancel_background_tasks(tmp_path: Path) -> None:
    """Foreground Turns can invoke background_task_list, background_task_inspect, and
    background_task_cancel without Approval Gates, with secret sanitization and process cleanup."""
    home = tmp_path / "home"
    work = tmp_path / "work"
    work.mkdir()
    child_pid_file = work / "tool_child.pid"
    secret_key = "sk-proj-toolsecret1234567890abcd"

    # We'll fill in the actual task_id dynamically via a small callback router
    spawned_task_id: list[str] = []

    class _DynamicToolRouter:
        def __init__(self) -> None:
            self.turn_step = 0
            self.tool_outputs: list[tuple[str, str]] = []
            self.recorded_tool_names: list[list[str]] = []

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
            self.recorded_tool_names.append(
                [str(t["function"]["name"]) for t in tools if "function" in t]
            )
            for msg in messages:
                if msg.get("role") == "tool":
                    entry = (str(msg.get("tool_call_id", "")), str(msg.get("content", "")))
                    if entry not in self.tool_outputs:
                        self.tool_outputs.append(entry)

            self.turn_step += 1
            if self.turn_step == 1:
                yield LLMToolCall(
                    call_id="c_list",
                    name="background_task_list",
                    arguments=json.dumps({"active_only": True}),
                )
            elif self.turn_step == 2:
                yield LLMToolCall(
                    call_id="c_inspect",
                    name="background_task_inspect",
                    arguments=json.dumps({"task_id": spawned_task_id[0]}),
                )
            elif self.turn_step == 3:
                yield LLMTextDelta(delta="Your build task is still running.")
            elif self.turn_step == 4:
                yield LLMToolCall(
                    call_id="c_cancel",
                    name="background_task_cancel",
                    arguments=json.dumps({"task_id": spawned_task_id[0]}),
                )
            elif self.turn_step == 5:
                yield LLMToolCall(
                    call_id="c_cancel_missing",
                    name="background_task_cancel",
                    arguments=json.dumps({"task_id": "bg_unknown_xyz"}),
                )
            else:
                yield LLMTextDelta(delta="Stopped the build task as requested.")

    router = _DynamicToolRouter()
    app = create_app(deps=_deps(home, router, working_dir=work))

    with TestClient(app) as client:
        token = _pair_device(client, app, "desktop")
        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            _ = ws.receive_json()

            cmd = (
                f'python3 -c "import subprocess, pathlib, time; '
                f"p = subprocess.Popen(['sleep', '60']); "
                f"pathlib.Path({str(child_pid_file)!r}).write_text(str(p.pid)); "
                f"print('secret={secret_key}', flush=True); time.sleep(60)\""
            )
            assert client.portal is not None
            snapshot = client.portal.call(
                lambda: app.state.background_tasks.spawn_shell_task(
                    title="Nightly build",
                    command=cmd,
                    working_dir=str(work),
                    timeout_seconds=60.0,
                )
            )
            spawned_task_id.append(snapshot.task_id)

            deadline = time.monotonic() + 5.0
            while not child_pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            child_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            assert _pid_alive(child_pid)

            # Turn 1: list + inspect
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "c_tools_1",
                    "text": "What is running right now?",
                }
            )
            t1_events = _recv_until(
                ws,
                lambda e: e.get("type") == "timeline.message" and e.get("role") == "assistant",
            )
            assert not any(e.get("type") == "approval.request" for e in t1_events)

            # Turn 2: cancel
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "c_tools_2",
                    "text": "Never mind, stop that build",
                }
            )
            t2_events = _recv_until(
                ws,
                lambda e: e.get("type") == "timeline.message" and e.get("role") == "assistant",
            )
            assert not any(e.get("type") == "approval.request" for e in t2_events)

            kill_deadline = time.monotonic() + 3.0
            while _pid_alive(child_pid) and time.monotonic() < kill_deadline:
                time.sleep(0.05)
            assert not _pid_alive(child_pid)

        # Verify schemas exposed to foreground Turn
        assert router.recorded_tool_names
        exposed = set(router.recorded_tool_names[0])
        assert {
            "background_task_list",
            "background_task_inspect",
            "background_task_cancel",
        }.issubset(exposed)

        # Verify tool outputs
        outputs_by_id = dict(router.tool_outputs)
        list_payload = json.loads(outputs_by_id["c_list"])
        assert list_payload["total"] >= 1
        assert list_payload["tasks"][0]["task_id"] == spawned_task_id[0]
        assert isinstance(list_payload["tasks"][0]["elapsed_seconds"], int)

        inspect_payload = json.loads(outputs_by_id["c_inspect"])
        assert inspect_payload["task_id"] == spawned_task_id[0]
        assert secret_key not in outputs_by_id["c_inspect"]
        assert "[REDACTED]" in inspect_payload["brief_or_command"]
        assert len(inspect_payload["tool_runs"]) == 1

        cancel_payload = json.loads(outputs_by_id["c_cancel"])
        assert cancel_payload["task_id"] == spawned_task_id[0]
        assert cancel_payload["cancelled"] is True
        assert cancel_payload["status"] == "cancelled"

        assert "not found" in outputs_by_id["c_cancel_missing"].lower()
