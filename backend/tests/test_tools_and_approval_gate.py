"""Tests for local tool runner, capability-tier Approval Gate, and execution guardrails."""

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
from purrcy.llm import LiteLLMRouter, LLMStreamItem, LLMTextDelta, LLMToolCall, RouterConfig
from purrcy.secrets import InMemorySecretStore
from purrcy.tools import DB_OUTPUT_MAX_BYTES, LLM_OUTPUT_MAX_BYTES, MAX_TOOL_ITERATIONS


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
) -> HostNodeDeps:
    env: dict[str, str] = {"PURRCY_HOME": str(home)}
    if working_dir is not None:
        env["PURRCY_TOOLS_DEFAULT_WORKING_DIR"] = str(working_dir)
    if allowlist_prefixes:
        env["PURRCY_TOOLS_SHELL_ALLOWLIST_PREFIXES"] = ",".join(allowlist_prefixes)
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


def _pid_alive(pid: int) -> bool:
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.exists():
        with contextlib.suppress(OSError):
            stat_text = stat_path.read_text(encoding="utf-8")
            rparen = stat_text.rfind(")")
            if rparen != -1:
                state = stat_text[rparen + 2 : rparen + 3]
                if state == "Z":
                    return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class TestReadOnlyToolsAutonomous:
    def test_file_read_file_list_and_turn_trace_read_run_autonomously(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        (workdir / "notes.txt").write_text("line1\nline2\nline3\nline4\n", encoding="utf-8")
        (workdir / "sub").mkdir()
        (workdir / "sub" / "app.py").write_text("print('hi')\n", encoding="utf-8")

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_list",
                        name="file_list",
                        arguments=json.dumps({"path": ".", "glob": "**/*.py"}),
                    ),
                    LLMToolCall(
                        call_id="call_read",
                        name="file_read",
                        arguments=json.dumps({"path": "notes.txt", "start_line": 2, "end_line": 3}),
                    ),
                ],
                [
                    LLMToolCall(
                        call_id="call_trace",
                        name="turn_trace_read",
                        arguments=json.dumps({"limit": 5}),
                    ),
                ],
                [LLMTextDelta(delta="Inspected workspace successfully.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Workstation")

            # Seed an error turn containing a secret-like token and memory_trace to verify
            # turn_trace_read returns memory_trace and scrubs secrets
            async def _seed_secret_turn() -> None:
                await app.state.db.connection.execute(
                    """
                    INSERT INTO turns (
                        turn_id, status, started_at, error_code, error_message, memory_trace_json
                    )
                    VALUES ('turn_prev', 'error', '2026-01-01T00:00:00+00:00', 'llm_error',
                            'Auth failed for sk-supersecretkey1234567890',
                            '{"retrieved": [{"id": "mem_1", "score": 0.82}]}')
                    """
                )
                await app.state.db.connection.commit()

            asyncio.run(_seed_secret_turn())

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()  # session.snapshot

                ws.send_json({"type": "prompt.send", "client_msg_id": "ro-1", "text": "Inspect"})
                events = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )

                # Never prompted for approval
                assert not any(e["type"] == "approval.request" for e in events)
                # Transitioned through Executing Mascot State
                executing_statuses = [
                    e
                    for e in events
                    if e["type"] == "status.update" and e["mascot_state"] == "executing"
                ]
                assert len(executing_statuses) == 3

                assistant = events[-1]
                assert assistant["content"] == "Inspected workspace successfully."

            # Verify tool outputs passed back to LLM
            step2_msgs = llm.recorded_messages[1]
            list_result = next(
                m["content"] for m in step2_msgs if m.get("tool_call_id") == "call_list"
            )
            read_result = next(
                m["content"] for m in step2_msgs if m.get("tool_call_id") == "call_read"
            )
            assert "sub/app.py" in list_result
            assert "2: line2" in read_result
            assert "3: line3" in read_result
            assert "4: line4" not in read_result

            step3_msgs = llm.recorded_messages[2]
            trace_result = next(
                m["content"] for m in step3_msgs if m.get("tool_call_id") == "call_trace"
            )
            assert "sk-supersecretkey1234567890" not in trace_result
            assert "[REDACTED]" in trace_result
            parsed_traces = json.loads(trace_result)["traces"]
            prev_trace = next(t for t in parsed_traces if t["turn_id"] == "turn_prev")
            assert prev_trace["memory_trace"] == {"retrieved": [{"id": "mem_1", "score": 0.82}]}


class TestApprovalGateAndAllowlist:
    def test_file_write_pauses_populates_snapshot_and_executes_on_approve(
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
                        arguments=json.dumps({"path": "out/hello.txt", "content": "Hello Purrcy!"}),
                    )
                ],
                [LLMTextDelta(delta="File written.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token1 = _pair_device(client, app, "Laptop")
            token2 = _pair_device(client, app, "Phone")

            with client.websocket_connect("/ws/agent") as ws1:
                ws1.send_json({"type": "auth.hello", "token": token1})
                ws1.receive_json()

                ws1.send_json({"type": "prompt.send", "client_msg_id": "fw-1", "text": "Write it"})
                events = _recv_until(ws1, lambda e: e["type"] == "approval.request")
                req = events[-1]
                assert req["tool_name"] == "file_write"
                assert "out/hello.txt" in req["action_summary"]
                assert "Hello Purrcy!" in req["detail"]

                alert_status = next(
                    e
                    for e in events
                    if e["type"] == "status.update" and e["mascot_state"] == "alert"
                )
                assert alert_status["stage_text"] == "Needs your approval"

                # A second Paired Device connecting mid-gate sees pending_approvals in snapshot
                with client.websocket_connect("/ws/agent") as ws2:
                    ws2.send_json({"type": "auth.hello", "token": token2})
                    snap2 = ws2.receive_json()
                    assert snap2["type"] == "session.snapshot"
                    assert snap2["mascot_state"] == "alert"
                    assert len(snap2["pending_approvals"]) == 1
                    assert snap2["pending_approvals"][0]["approval_id"] == req["approval_id"]
                    assert snap2["pending_approvals"][0]["tool_name"] == "file_write"

                    # Phone approves first; both devices receive approval.resolved
                    ws2.send_json(
                        {
                            "type": "approval.respond",
                            "approval_id": req["approval_id"],
                            "decision": "approve",
                        }
                    )
                    # Duplicate response from Laptop is ignored
                    ws1.send_json(
                        {
                            "type": "approval.respond",
                            "approval_id": req["approval_id"],
                            "decision": "reject",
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
                    assert resolved2["decision"] == "approve"
                    assert (workdir / "out" / "hello.txt").read_text(
                        encoding="utf-8"
                    ) == "Hello Purrcy!"

    def test_standing_approval_grant_persists_and_auto_approves_next_call(
        self, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_1",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch first.txt"}),
                    ),
                    LLMToolCall(
                        call_id="call_2",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch second.txt"}),
                    ),
                ],
                [LLMTextDelta(delta="Both files created.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "sa-1", "text": "Create"})
                req = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                assert req["standing_grant_label"] == "Always allow `touch`"
                assert req["task_grant_label"] == "Allow for this task"
                turn_id = req["turn_id"]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req["approval_id"],
                        "decision": "approve_standing",
                    }
                )
                _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )

            assert (workdir / "first.txt").exists()
            assert (workdir / "second.txt").exists()

            trace = client.get(
                f"/api/turns/{turn_id}/trace", headers={"Authorization": f"Bearer {token}"}
            ).json()
            origins = [r["approval_origin"] for r in trace["tool_runs"]]
            assert origins == ["user", "standing_approval"]

            standing = client.get(
                "/api/settings/autonomy", headers={"Authorization": f"Bearer {token}"}
            ).json()
            assert {"kind": "shell_prefix", "value": "touch"} in standing["standing_approvals"]

    def test_task_grant_auto_approves_within_turn_but_not_next_turn(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_1",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch a.txt"}),
                    ),
                    LLMToolCall(
                        call_id="call_2",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch b.txt"}),
                    ),
                ],
                [LLMTextDelta(delta="Turn one done.")],
                [
                    LLMToolCall(
                        call_id="call_3",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch c.txt"}),
                    )
                ],
                [LLMTextDelta(delta="Turn two done.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "tg-1", "text": "Create"})
                req = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req["approval_id"],
                        "decision": "approve_task",
                    }
                )
                _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                assert (workdir / "a.txt").exists()
                assert (workdir / "b.txt").exists()

                # Next Turn: the Turn Grant has lapsed, so a new gate opens.
                ws.send_json({"type": "prompt.send", "client_msg_id": "tg-2", "text": "More"})
                req2 = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req2["approval_id"],
                        "decision": "reject",
                    }
                )
                _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
        assert not (workdir / "c.txt").exists()

    def test_auto_level_judge_allows_gated_command_and_records_reason(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        class _JudgeRouter(_ScriptedToolLLMRouter):
            async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
                if role == "approval_judge":
                    return json.dumps({"verdict": "allow", "reason": "Matches the user request."})
                return ""

        llm = _JudgeRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_1",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch judged.txt"}),
                    )
                ],
                [LLMTextDelta(delta="Created without asking.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")
            resp = client.put(
                "/api/settings/autonomy",
                json={"level": "auto"},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "jd-1", "text": "Create"})
                events = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                assert not any(e["type"] == "approval.request" for e in events)
                turn_id = next(e["turn_id"] for e in events if e.get("turn_id"))

            assert (workdir / "judged.txt").exists()
            trace = client.get(
                f"/api/turns/{turn_id}/trace", headers={"Authorization": f"Bearer {token}"}
            ).json()
            run = trace["tool_runs"][0]
            assert run["approval_status"] == "auto"
            assert run["approval_origin"] == "judge"
            assert run["approval_reason"] == "Matches the user request."

    def test_auto_level_judge_ask_still_opens_gate(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        class _AskJudgeRouter(_ScriptedToolLLMRouter):
            async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
                if role == "approval_judge":
                    return json.dumps({"verdict": "ask", "reason": "Unsure."})
                return ""

        llm = _AskJudgeRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_1",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch maybe.txt"}),
                    )
                ],
                [LLMTextDelta(delta="Skipped.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")
            client.put(
                "/api/settings/autonomy",
                json={"level": "auto"},
                headers={"Authorization": f"Bearer {token}"},
            )

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "jd-2", "text": "Create"})
                req = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req["approval_id"],
                        "decision": "reject",
                    }
                )
                _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
        assert not (workdir / "maybe.txt").exists()

    def test_shell_allowlist_careful_gates_chaining(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_safe",
                        name="shell_run",
                        arguments=json.dumps({"command": "echo safe_output"}),
                    ),
                    LLMToolCall(
                        call_id="call_chained",
                        name="shell_run",
                        arguments=json.dumps({"command": "echo safe && echo sneaky"}),
                    ),
                ],
                [LLMTextDelta(delta="All checked.")],
            ]
        )
        app = create_app(
            deps=_deps(
                tmp_path / "home",
                llm,
                working_dir=workdir,
                allowlist_prefixes=["echo"],
            )
        )

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")
            resp = client.put(
                "/api/settings/autonomy",
                json={"level": "careful"},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "al-1", "text": "Run both"})
                # First command auto-runs; second command triggers approval.request
                events = _recv_until(ws, lambda e: e["type"] == "approval.request")
                req = events[-1]
                assert req["tool_name"] == "shell_run"
                assert "&&" in req["detail"]

                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req["approval_id"],
                        "decision": "reject",
                    }
                )
                _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )

            step2_msgs = llm.recorded_messages[1]
            safe_out = next(
                m["content"] for m in step2_msgs if m.get("tool_call_id") == "call_safe"
            )
            chained_out = next(
                m["content"] for m in step2_msgs if m.get("tool_call_id") == "call_chained"
            )
            assert "safe_output" in safe_out
            assert "User rejected this action" in chained_out

    def test_sequential_multi_tool_gating_and_rejection_recovery(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_1",
                        name="file_write",
                        arguments=json.dumps({"path": "first.txt", "content": "one"}),
                    ),
                    LLMToolCall(
                        call_id="call_2",
                        name="file_write",
                        arguments=json.dumps({"path": "second.txt", "content": "two"}),
                    ),
                ],
                [LLMTextDelta(delta="Created first.txt and skipped second.txt.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "seq-1", "text": "Write two"})

                # First approval gate
                ev1 = _recv_until(ws, lambda e: e["type"] == "approval.request")
                req1 = ev1[-1]
                assert "first.txt" in req1["action_summary"]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req1["approval_id"],
                        "decision": "approve",
                    }
                )

                # Second approval gate appears only after first resolves
                ev2 = _recv_until(ws, lambda e: e["type"] == "approval.request")
                assert any(
                    e["type"] == "approval.resolved" and e["approval_id"] == req1["approval_id"]
                    for e in ev2
                )
                req2 = ev2[-1]
                assert "second.txt" in req2["action_summary"]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req2["approval_id"],
                        "decision": "reject",
                    }
                )

                final_events = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                assert final_events[-1]["content"] == "Created first.txt and skipped second.txt."

        assert (workdir / "first.txt").read_text(encoding="utf-8") == "one"
        assert not (workdir / "second.txt").exists()

    def test_approval_gate_expiry_unwedges_turn_queue(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_exp",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch should_not_run"}),
                    )
                ],
                [LLMTextDelta(delta="Approval expired; skipped command.")],
                [LLMTextDelta(delta="Next turn works!")],
            ]
        )
        app = create_app(
            deps=_deps(
                tmp_path / "home",
                llm,
                working_dir=workdir,
                approval_timeout_seconds=0.15,
            )
        )

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "exp-1", "text": "Run"})
                events = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                resolved = next(e for e in events if e["type"] == "approval.resolved")
                assert resolved["decision"] == "expired"
                assert events[-1]["content"] == "Approval expired; skipped command."

                # Subsequent Turn executes cleanly (queue is not wedged)
                ws.send_json({"type": "prompt.send", "client_msg_id": "exp-2", "text": "Next"})
                events2 = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )
                assert events2[-1]["content"] == "Next turn works!"

    def test_turn_cancel_during_approval_gate_broadcasts_approval_resolved(
        self, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_wait",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch never"}),
                    )
                ],
                [LLMTextDelta(delta="Unreachable")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "ca-1", "text": "Gate"})
                req = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                ws.send_json({"type": "turn.cancel", "turn_id": req["turn_id"]})
                rest = _recv_until(ws, lambda e: e["type"] == "turn.error")
                assert any(
                    e["type"] == "approval.resolved"
                    and e["approval_id"] == req["approval_id"]
                    and e["decision"] == "reject"
                    for e in rest
                )
                assert rest[-1]["code"] == "turn_cancelled"

    def test_approval_gate_splits_pre_gate_and_post_expiry_into_separate_timeline_messages(
        self, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMTextDelta(delta="Launching for real this time."),
                    LLMToolCall(
                        call_id="call_timer_1",
                        name="shell_run",
                        arguments=json.dumps({"command": "touch start"}),
                    ),
                ],
                [LLMTextDelta(delta="That didn't go through — approval expired.")],
            ]
        )
        app = create_app(
            deps=_deps(
                tmp_path / "home",
                llm,
                working_dir=workdir,
                approval_timeout_seconds=0.15,
            )
        )

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Mobile")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "split-exp-1",
                        "text": "Yes launch the timer",
                    }
                )
                events = _recv_until(
                    ws,
                    lambda e: (
                        e["type"] == "timeline.message"
                        and e["role"] == "assistant"
                        and e.get("is_final", True) is True
                    ),
                )

                assistant_events = [
                    e
                    for e in events
                    if e["type"] == "timeline.message" and e["role"] == "assistant"
                ]
                assert len(assistant_events) == 2
                assert assistant_events[0]["content"] == "Launching for real this time."
                assert assistant_events[0]["is_final"] is False
                assert (
                    assistant_events[1]["content"] == "That didn't go through — approval expired."
                )
                assert assistant_events[1]["is_final"] is True
                assert assistant_events[0]["turn_id"] == assistant_events[1]["turn_id"]

                # Intermediate message must arrive before approval.request
                first_asst_idx = events.index(assistant_events[0])
                gate_idx = next(i for i, e in enumerate(events) if e["type"] == "approval.request")
                assert first_asst_idx < gate_idx

            # REST /api/timeline returns both assistant messages in order
            resp = client.get(
                "/api/timeline",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200
            asst_msgs = [m for m in resp.json()["messages"] if m["role"] == "assistant"]
            assert [m["content"] for m in asst_msgs] == [
                "Launching for real this time.",
                "That didn't go through — approval expired.",
            ]

    def test_auto_approved_tool_does_not_split_timeline_message(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        (workdir / "note.txt").write_text("hello", encoding="utf-8")

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMTextDelta(delta="Let me check that file."),
                    LLMToolCall(
                        call_id="call_read_1",
                        name="file_read",
                        arguments=json.dumps({"path": "note.txt"}),
                    ),
                ],
                [LLMTextDelta(delta="It says hello.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Mobile")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "no-split-1",
                        "text": "Read note.txt",
                    }
                )
                events = _recv_until(
                    ws,
                    lambda e: (
                        e["type"] == "timeline.message"
                        and e["role"] == "assistant"
                        and e.get("is_final", True) is True
                    ),
                )

                assistant_events = [
                    e
                    for e in events
                    if e["type"] == "timeline.message" and e["role"] == "assistant"
                ]
                assert len(assistant_events) == 1
                assert assistant_events[0]["is_final"] is True
                assert assistant_events[0]["content"] == "Let me check that file.\n\nIt says hello."


class TestExecutionGuardrails:
    def test_shell_timeout_kills_process_group(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        pid_file = workdir / "child.pid"

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_hang",
                        name="shell_run",
                        arguments=json.dumps(
                            {
                                "command": f"sleep 30 & echo $! > {pid_file}; wait",
                                "timeout_seconds": 1,
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="Timed out cleanly.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "to-1", "text": "Hang"})
                req = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req["approval_id"],
                        "decision": "approve",
                    }
                )
                _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )

        # Child process in subprocess group must have been terminated
        if pid_file.exists():
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            time.sleep(0.1)
            assert not _pid_alive(child_pid)

        tool_out = next(
            m["content"] for m in llm.recorded_messages[1] if m.get("tool_call_id") == "call_hang"
        )
        assert "timed out" in tool_out.lower()

    def test_turn_cancel_kills_running_shell_process_group(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        pid_file = workdir / "cancel_child.pid"

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_cancel",
                        name="shell_run",
                        arguments=json.dumps(
                            {
                                "command": f"sleep 30 & echo $! > {pid_file}; wait",
                                "timeout_seconds": 30,
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="Should not reach.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "cn-1", "text": "Cancel me"})
                req = _recv_until(ws, lambda e: e["type"] == "approval.request")[-1]
                turn_id = req["turn_id"]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req["approval_id"],
                        "decision": "approve",
                    }
                )
                # Wait until command is actively executing and has written its child PID
                _recv_until(
                    ws,
                    lambda e: e["type"] == "status.update" and e["mascot_state"] == "executing",
                )
                deadline = time.monotonic() + 3.0
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)

                ws.send_json({"type": "turn.cancel", "turn_id": turn_id})
                cancel_ev = _recv_until(ws, lambda e: e["type"] == "turn.error")[-1]
                assert cancel_ev["code"] == "turn_cancelled"

        assert pid_file.exists()
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        time.sleep(0.1)
        assert not _pid_alive(child_pid)

    def test_output_truncation_16kb_llm_and_64kb_db(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        big_file = workdir / "big.txt"
        # 100 KB file with distinct head and tail markers
        payload = "HEAD_MARKER\n" + ("A" * (100 * 1024)) + "\nTAIL_MARKER"
        big_file.write_text(payload, encoding="utf-8")

        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_big",
                        name="file_read",
                        arguments=json.dumps({"path": "big.txt"}),
                    )
                ],
                [LLMTextDelta(delta="Read big file.")],
            ]
        )
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "tr-1", "text": "Read big"})
                _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                )

            llm_out = next(
                m["content"]
                for m in llm.recorded_messages[1]
                if m.get("tool_call_id") == "call_big"
            )
            assert len(llm_out.encode("utf-8")) <= LLM_OUTPUT_MAX_BYTES
            assert "HEAD_MARKER" in llm_out
            assert "TAIL_MARKER" in llm_out
            assert "[output truncated]" in llm_out

            async def _fetch_tool_run() -> tuple[str, int]:
                cursor = await app.state.db.connection.execute(
                    "SELECT output_text, truncated FROM tool_runs WHERE tool_name = 'file_read'"
                )
                row = await cursor.fetchone()
                await cursor.close()
                assert row is not None
                return str(row["output_text"]), int(row["truncated"])

            db_out, truncated_flag = asyncio.run(_fetch_tool_run())
            assert truncated_flag == 1
            assert len(db_out.encode("utf-8")) <= DB_OUTPUT_MAX_BYTES
            assert len(db_out.encode("utf-8")) > LLM_OUTPUT_MAX_BYTES

    def test_tool_loop_cap_enforces_max_10_iterations(self, tmp_path: Path) -> None:
        workdir = tmp_path / "workspace"
        workdir.mkdir()

        steps: list[list[LLMStreamItem]] = [
            [
                LLMToolCall(
                    call_id=f"call_{i}",
                    name="file_list",
                    arguments=json.dumps({"path": "."}),
                )
            ]
            for i in range(MAX_TOOL_ITERATIONS + 3)
        ]
        # Final call (when tools=[] after cap) produces text
        steps[MAX_TOOL_ITERATIONS] = [LLMTextDelta(delta="Stopped at loop cap.")]

        llm = _ScriptedToolLLMRouter(steps=steps)
        app = create_app(deps=_deps(tmp_path / "home", llm, working_dir=workdir))

        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            token = _pair_device(client, app, "Desktop")

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json({"type": "prompt.send", "client_msg_id": "cap-1", "text": "Loop"})
                events = _recv_until(
                    ws,
                    lambda e: e["type"] == "timeline.message" and e["role"] == "assistant",
                    limit=MAX_TOOL_ITERATIONS * 3 + 20,
                )
                assert events[-1]["content"] == "Stopped at loop cap."

        # Exactly 10 tool iterations + 1 final no-tools wrap-up call
        assert len(llm.recorded_tools) == MAX_TOOL_ITERATIONS + 1
        assert llm.recorded_tools[-1] == []


class TestLiteLLMStreamWithTools:
    async def test_assembles_streamed_tool_call_deltas(self) -> None:
        chunks = [
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_abc",
                                    "function": {"name": "file_read", "arguments": '{"path":'},
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {"arguments": ' "README.md"}'},
                                }
                            ]
                        }
                    }
                ]
            },
        ]

        class _FakeStreamingRouter:
            async def acompletion(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
                async def _gen() -> AsyncIterator[dict[str, Any]]:
                    for c in chunks:
                        yield c

                return _gen()

        router = LiteLLMRouter(router_factory=lambda ml, fb: _FakeStreamingRouter())
        router.configure(RouterConfig(roles={"chat": "openai/gpt-4o"}))

        items = [
            item
            async for item in router.stream_with_tools(
                "chat",
                [{"role": "user", "content": "read readme"}],
                tools=[],
            )
        ]
        tool_calls = [item for item in items if isinstance(item, LLMToolCall)]
        assert tool_calls == [
            LLMToolCall(call_id="call_abc", name="file_read", arguments='{"path": "README.md"}')
        ]
