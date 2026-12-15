"""Integration tests for autonomous Agent Tasks and mid-flight Approval Gates."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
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


class _RoutedToolLLMRouter:
    """Deterministic fake ToolCapableLLMRouter routing calls by foreground vs agent context."""

    def __init__(
        self,
        *,
        foreground_steps: list[list[LLMStreamItem]],
        agent_steps: list[list[LLMStreamItem]],
        complete_response: str = '{"facts": []}',
    ) -> None:
        self._foreground_steps = list(foreground_steps)
        self._agent_steps = list(agent_steps)
        self._complete_response = complete_response
        self.foreground_calls: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
        self.agent_calls: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
        self.complete_calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        self.complete_calls.append((role, [dict(m) for m in messages]))
        return self._complete_response

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        yield ""

    def _is_agent_task_prompt(self, messages: list[dict[str, Any]]) -> bool:
        if not messages:
            return False
        system_content = str(messages[0].get("content", ""))
        return "autonomous background Agent Task" in system_content

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        copied_messages = [dict(m) for m in messages]
        copied_tools = list(tools)
        if self._is_agent_task_prompt(messages):
            self.agent_calls.append((copied_messages, copied_tools))
            if not self._agent_steps:
                yield LLMTextDelta(delta="Agent task complete.")
                return
            step = self._agent_steps.pop(0)
        else:
            self.foreground_calls.append((copied_messages, copied_tools))
            if not self._foreground_steps:
                yield LLMTextDelta(delta="Foreground done.")
                return
            step = self._foreground_steps.pop(0)
        for item in step:
            yield item


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            lowered = text.lower()
            vectors.append(
                [
                    1.0 if "architecture" in lowered or "notes" in lowered else 0.1,
                    1.0 if "python" in lowered or "rust" in lowered else 0.1,
                    1.0 if "deploy" in lowered else 0.1,
                    0.5,
                ]
            )
        return vectors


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


class TestAgentTaskSpawnAndIsolation:
    def test_background_agent_spawn_auto_approves_runs_tools_off_timeline_and_triggers_followup(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        (workspace / "notes.txt").write_text("secret finding: 42 widgets\n", encoding="utf-8")

        router = _RoutedToolLLMRouter(
            foreground_steps=[
                # Foreground turn 1: spawns Agent Task (auto-approved)
                [
                    LLMToolCall(
                        call_id="call_spawn_agent",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Inspect workspace notes",
                                "brief": "Read notes.txt and summarize the finding.",
                            }
                        ),
                    )
                ],
                # Foreground turn 1 final reply (unlocks composer immediately)
                [LLMTextDelta(delta="Started inspecting notes.txt in the background!")],
                # Reactive follow-up turn after Agent Task completes
                [LLMTextDelta(delta="Background inspection finished: found 42 widgets.")],
            ],
            agent_steps=[
                # Agent step 1: read notes.txt
                [
                    LLMToolCall(
                        call_id="agent_call_1",
                        name="file_read",
                        arguments=json.dumps({"path": "notes.txt"}),
                    ),
                    LLMStepMetadata(model_provider="openai", model_id="gpt-4o-mini"),
                ],
                # Agent step 2: return concise final findings
                [
                    LLMTextDelta(delta="Found 42 widgets in notes.txt."),
                    LLMStepMetadata(model_provider="openai", model_id="gpt-4o-mini"),
                ],
            ],
        )

        home = tmp_path / "home"
        app = create_app(deps=_deps(home, router, working_dir=workspace))
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                snap = ws.receive_json()
                assert snap["type"] == "session.snapshot"

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_agent_1",
                        "text": "Please inspect notes.txt in the background.",
                    }
                )

                # Wait for foreground reply and reactive follow-up reply
                seen: list[dict[str, Any]] = []
                assistant_messages: list[dict[str, Any]] = []
                while len(assistant_messages) < 2:
                    batch = _recv_until(
                        ws,
                        lambda ev: (
                            ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                        ),
                    )
                    seen.extend(batch)
                    assistant_messages.append(batch[-1])

                # No approval.request should have been emitted (spawn + file_read are auto-approved)
                assert not any(ev.get("type") == "approval.request" for ev in seen)

                # Background task events should include kind='agent' running -> completed
                bg_events = [ev["task"] for ev in seen if ev.get("type") == "background.updated"]
                assert any(t["kind"] == "agent" and t["status"] == "running" for t in bg_events)
                assert any(t["kind"] == "agent" and t["status"] == "completed" for t in bg_events)

                # Timeline has 1 user + 2 assistant messages (foreground ack + reactive follow-up)
                # Agent Task NEVER wrote directly to timeline_messages
                assert assistant_messages[0]["content"] == (
                    "Started inspecting notes.txt in the background!"
                )
                assert assistant_messages[1]["content"] == (
                    "Background inspection finished: found 42 widgets."
                )

                # Verify DB state: background_tasks row & tool_runs linked to background_task_id
                conn = sqlite3.connect(home / "purrcy.db")
                conn.row_factory = sqlite3.Row
                task_row = conn.execute(
                    "SELECT * FROM background_tasks WHERE kind = 'agent'"
                ).fetchone()
                assert task_row is not None
                assert task_row["title"] == "Inspect workspace notes"
                assert task_row["status"] == "completed"
                assert task_row["model_used"] == "gpt-4o-mini"
                assert "42 widgets" in str(task_row["output_text"])
                assert task_row["notification_delivered_at"] is not None

                tool_rows = conn.execute(
                    "SELECT * FROM tool_runs WHERE background_task_id = ? ORDER BY ordinal ASC",
                    (task_row["id"],),
                ).fetchall()
                assert len(tool_rows) == 1
                assert tool_rows[0]["turn_id"] is None
                assert tool_rows[0]["tool_name"] == "file_read"
                assert "42 widgets" in str(tool_rows[0]["output_text"])

                # Timeline has exactly 3 messages (no direct agent writes)
                tl_count = conn.execute("SELECT COUNT(*) FROM timeline_messages").fetchone()[0]
                assert tl_count == 3
                conn.close()

    def test_depth_1_enforcement_excludes_spawn_tools_and_blocks_nested_spawn(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        router = _RoutedToolLLMRouter(
            foreground_steps=[
                [
                    LLMToolCall(
                        call_id="fg_spawn_1",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Attempt nested spawn",
                                "brief": "Try to spawn another background task.",
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="Launched your background agent.")],
                [LLMTextDelta(delta="Agent finished after nested spawn was blocked.")],
            ],
            agent_steps=[
                # Hallucinated nested spawn calls inside Agent Task
                [
                    LLMToolCall(
                        call_id="nested_agent_1",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {"title": "Nested agent", "brief": "Should be blocked"}
                        ),
                    ),
                    LLMToolCall(
                        call_id="nested_shell_1",
                        name="background_shell_spawn",
                        arguments=json.dumps(
                            {"title": "Nested shell", "command": "echo should_not_run"}
                        ),
                    ),
                ],
                [LLMTextDelta(delta="Understood, nested spawning is blocked.")],
            ],
        )

        home = tmp_path / "home"
        app = create_app(deps=_deps(home, router, working_dir=workspace))
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_depth_1",
                        "text": "Run a background agent.",
                    }
                )

                assistant_count = 0
                while assistant_count < 2:
                    _recv_until(
                        ws,
                        lambda ev: (
                            ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                        ),
                    )
                    assistant_count += 1

        # Foreground tools include both spawn tools
        fg_tool_names = {str(t["function"]["name"]) for t in router.foreground_calls[0][1]}
        assert "background_agent_spawn" in fg_tool_names
        assert "background_shell_spawn" in fg_tool_names

        # Agent Task tools exclude both spawn tools
        assert len(router.agent_calls) >= 2
        agent_tool_names = {str(t["function"]["name"]) for t in router.agent_calls[0][1]}
        assert "background_agent_spawn" not in agent_tool_names
        assert "background_shell_spawn" not in agent_tool_names
        assert {"file_read", "file_list", "turn_trace_read", "file_write", "shell_run"}.issubset(
            agent_tool_names
        )

        # Agent Task step 2 received depth-1 error tool results
        step2_tool_msgs = [
            str(m.get("content", "")) for m in router.agent_calls[1][0] if m.get("role") == "tool"
        ]
        assert len(step2_tool_msgs) == 2
        assert all("max depth 1" in msg for msg in step2_tool_msgs)

        # Only 1 background_tasks row exists in SQLite (no nested tasks created)
        conn = sqlite3.connect(home / "purrcy.db")
        count = conn.execute("SELECT COUNT(*) FROM background_tasks").fetchone()[0]
        conn.close()
        assert count == 1

    def test_concurrency_cap_rejects_excess_agent_spawn_with_clear_error(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        agent_gate = threading.Event()
        agent_started = threading.Event()

        class _GatedAgentRouter(_RoutedToolLLMRouter):
            async def stream_with_tools(
                self,
                role: str,
                messages: list[dict[str, Any]],
                tools: list[dict[str, Any]],
            ) -> AsyncIterator[LLMStreamItem]:
                if self._is_agent_task_prompt(messages):
                    agent_started.set()
                    await asyncio.to_thread(agent_gate.wait, 5.0)
                async for item in super().stream_with_tools(role, messages, tools):
                    yield item

        router = _GatedAgentRouter(
            foreground_steps=[
                # Turn 1 spawns agent #1 -> succeeds
                [
                    LLMToolCall(
                        call_id="spawn_1",
                        name="background_agent_spawn",
                        arguments=json.dumps({"title": "Agent 1", "brief": "First task"}),
                    )
                ],
                [LLMTextDelta(delta="Started Agent 1.")],
                # Turn 2 tries to spawn agent #2 while cap=1 -> capacity error
                [
                    LLMToolCall(
                        call_id="spawn_2",
                        name="background_agent_spawn",
                        arguments=json.dumps({"title": "Agent 2", "brief": "Second task"}),
                    )
                ],
                [LLMTextDelta(delta="Capacity limit reached, cannot start Agent 2.")],
                # Reactive follow-up after Agent 1 finishes
                [LLMTextDelta(delta="Agent 1 finished!")],
            ],
            agent_steps=[
                [LLMTextDelta(delta="Agent 1 result.")],
            ],
        )

        home = tmp_path / "home"
        app = create_app(
            deps=_deps(
                home,
                router,
                working_dir=workspace,
                extra_env={"PURRCY_BACKGROUND_TASKS_MAX_CONCURRENT": "1"},
            )
        )
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                # Turn 1: spawn Agent 1
                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_cap_1",
                        "text": "Start Agent 1",
                    }
                )
                _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )

                # Turn 2: attempt to spawn Agent 2 while Agent 1 is still active
                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_cap_2",
                        "text": "Start Agent 2",
                    }
                )
                _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )

                # Verify the tool result returned to Turn 2 mentioned the concurrency limit
                turn2_tool_msgs = [
                    str(m.get("content", ""))
                    for m in router.foreground_calls[3][0]
                    if m.get("role") == "tool"
                ]
                assert any("concurrency limit reached (1/1 active)" in m for m in turn2_tool_msgs)

                # Unblock Agent 1 and wait for reactive follow-up
                agent_gate.set()
                _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )

        conn = sqlite3.connect(home / "purrcy.db")
        count = conn.execute("SELECT COUNT(*) FROM background_tasks").fetchone()[0]
        conn.close()
        assert count == 1


class TestAgentTaskIterationCapAndMemoryIsolation:
    def test_configurable_iteration_cap_forces_final_summary_without_tools(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        (workspace / "a.txt").write_text("alpha\n", encoding="utf-8")

        router = _RoutedToolLLMRouter(
            foreground_steps=[
                [
                    LLMToolCall(
                        call_id="fg_cap",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {"title": "Bounded loop", "brief": "Keep reading a.txt"}
                        ),
                    )
                ],
                [LLMTextDelta(delta="Started bounded agent.")],
                [LLMTextDelta(delta="Bounded agent wrapped up at cap.")],
            ],
            agent_steps=[
                # Iteration 1
                [
                    LLMToolCall(
                        call_id="iter_1",
                        name="file_read",
                        arguments=json.dumps({"path": "a.txt"}),
                    )
                ],
                # Iteration 2 (reaches cap=2)
                [
                    LLMToolCall(
                        call_id="iter_2",
                        name="file_read",
                        arguments=json.dumps({"path": "a.txt"}),
                    )
                ],
                # Final summary step with tools=[]
                [LLMTextDelta(delta="Reached cap after 2 reads of a.txt.")],
            ],
        )

        home = tmp_path / "home"
        app = create_app(
            deps=_deps(
                home,
                router,
                working_dir=workspace,
                extra_env={"PURRCY_BACKGROUND_TASKS_AGENT_MAX_ITERATIONS": "2"},
            )
        )
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_iter_cap",
                        "text": "Run bounded agent.",
                    }
                )

                assistant_count = 0
                while assistant_count < 2:
                    _recv_until(
                        ws,
                        lambda ev: (
                            ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                        ),
                    )
                    assistant_count += 1

        # Exactly 3 agent LLM calls: 2 tool iterations + 1 final summary call with tools=[]
        assert len(router.agent_calls) == 3
        assert len(router.agent_calls[0][1]) > 0
        assert len(router.agent_calls[1][1]) > 0
        assert router.agent_calls[2][1] == []
        final_msgs = router.agent_calls[2][0]
        assert any(
            m.get("role") == "system"
            and "maximum of 2 tool-call iterations" in str(m.get("content"))
            for m in final_msgs
        )

        conn = sqlite3.connect(home / "purrcy.db")
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT status, output_text FROM background_tasks").fetchone()
        assert row["status"] == "completed"
        assert "Reached cap after 2 reads" in str(row["output_text"])
        tool_count = conn.execute(
            "SELECT COUNT(*) FROM tool_runs WHERE background_task_id IS NOT NULL"
        ).fetchone()[0]
        conn.close()
        assert tool_count == 2

    def test_read_only_memory_access_rolling_summary_recent_snippet_and_no_agent_extraction(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        router = _RoutedToolLLMRouter(
            foreground_steps=[
                [
                    LLMToolCall(
                        call_id="fg_mem_spawn",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Review architecture notes",
                                "brief": "Review the architecture notes for Python services.",
                                "include_rolling_summary": True,
                                "include_recent_timeline": True,
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="Checking architecture notes in the background.")],
                [LLMTextDelta(delta="Done reviewing architecture notes.")],
            ],
            agent_steps=[
                [LLMTextDelta(delta="Reviewed architecture notes using recalled memory.")],
            ],
            complete_response='{"operations": []}',
        )

        home = tmp_path / "home"
        app = create_app(deps=_deps(home, router, working_dir=workspace))
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")

            # Seed Rolling Summary in SQLite and a Tier 2 Memory Entry in Qdrant
            conn = sqlite3.connect(home / "purrcy.db")
            conn.execute(
                """
                INSERT INTO rolling_summary (
                    id, summary_text, last_summarized_turn_seq, updated_at
                )
                VALUES (
                    1,
                    'Earlier we decided to migrate the API to FastAPI.',
                    0,
                    '2026-01-01T00:00:00Z'
                )
                ON CONFLICT(id) DO UPDATE SET summary_text = excluded.summary_text
                """
            )
            conn.commit()
            conn.close()

            # Insert a Tier 2 memory entry via the live store on app.state
            from_thread_loop = client.portal
            assert from_thread_loop is not None
            from_thread_loop.call(
                lambda: app.state.tier2_store.add_entry(
                    text="User prefers Python architecture notes in Markdown.",
                    category="preference",
                    source_turn_id=None,
                )
            )

            # Track tier2_extractor.enqueue calls to confirm Agent Task never enqueues extraction
            enqueued_turn_ids: list[str] = []
            orig_enqueue = app.state.tier2_extractor.enqueue

            def _spy_enqueue(*, turn_id: str, user_text: str, assistant_text: str) -> None:
                enqueued_turn_ids.append(turn_id)
                orig_enqueue(turn_id=turn_id, user_text=user_text, assistant_text=assistant_text)

            app.state.tier2_extractor.enqueue = _spy_enqueue

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_mem_1",
                        "text": "Please review the architecture notes in the background.",
                    }
                )

                assistant_count = 0
                while assistant_count < 2:
                    _recv_until(
                        ws,
                        lambda ev: (
                            ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                        ),
                    )
                    assistant_count += 1

        # Verify Agent Task prompt included Rolling Summary, Tier 2 memory, and Timeline snippet
        assert len(router.agent_calls) == 1
        agent_system_blob = "\n".join(
            str(m.get("content", "")) for m in router.agent_calls[0][0] if m.get("role") == "system"
        )
        assert "Earlier we decided to migrate the API to FastAPI." in agent_system_blob
        assert "User prefers Python architecture notes in Markdown." in agent_system_blob
        assert "Please review the architecture notes in the background." in agent_system_blob

        # Only the 2 Timeline Turns (foreground + follow-up) enqueued extraction, never the Agent
        assert len(enqueued_turn_ids) == 2
        assert all(tid.startswith("turn_") for tid in enqueued_turn_ids)


class TestAgentTaskMidFlightApprovalsAndCancellation:
    def test_mid_flight_approval_gate_pauses_without_auto_expiry_and_resumes_on_approve(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        router = _RoutedToolLLMRouter(
            foreground_steps=[
                # Turn 1: spawn Agent Task
                [
                    LLMToolCall(
                        call_id="fg_spawn_write",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Write report",
                                "brief": "Write report.md with the summary.",
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="Started writing report.md in the background.")],
                # Turn 2: foreground chat while Agent Task is paused on approval
                [LLMTextDelta(delta="Yes, we can keep chatting while it waits for approval!")],
                # Reactive follow-up after approval and Agent Task completion
                [LLMTextDelta(delta="Report written and background task finished.")],
            ],
            agent_steps=[
                # Agent step 1: invoke file_write -> triggers labeled Approval Gate
                [
                    LLMToolCall(
                        call_id="agent_write_1",
                        name="file_write",
                        arguments=json.dumps(
                            {"path": "report.md", "content": "# Report\nAll clear.\n"}
                        ),
                    )
                ],
                # Agent step 2: summarize after approval
                [LLMTextDelta(delta="Successfully wrote report.md.")],
            ],
        )

        home = tmp_path / "home"
        # Very short foreground approval timeout (50ms) to prove background gate does NOT expire
        app = create_app(
            deps=_deps(
                home,
                router,
                working_dir=workspace,
                approval_timeout_seconds=0.05,
            )
        )
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_mid_approve_1",
                        "text": "Write report.md in the background.",
                    }
                )

                # Wait until the background approval.request arrives
                batch = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "approval.request"
                        and ev.get("source") == "background_task"
                    ),
                )
                approval_ev = batch[-1]
                approval_id = str(approval_ev["approval_id"])
                bg_task_id = str(approval_ev["background_task_id"])
                assert approval_ev["background_task_title"] == "Write report"
                assert approval_ev["turn_id"] is None
                assert approval_ev["expires_at"] is None
                assert approval_ev["tool_name"] == "file_write"

                # Wait 3x longer than foreground timeout (150ms > 50ms) -> gate must NOT expire
                time.sleep(0.15)

                # Reconnect on a second device and verify snapshot still has the pending gate & task
                with client.websocket_connect("/ws/agent") as ws2:
                    ws2.send_json({"type": "auth.hello", "token": token})
                    snap2 = ws2.receive_json()
                    assert snap2["type"] == "session.snapshot"
                    assert any(
                        p["approval_id"] == approval_id
                        and p["source"] == "background_task"
                        and p["background_task_title"] == "Write report"
                        and p["expires_at"] is None
                        for p in snap2["pending_approvals"]
                    )
                    assert any(
                        t["task_id"] == bg_task_id and t["status"] == "awaiting_approval"
                        for t in snap2["active_background_tasks"]
                    )

                # Foreground chat continues while Agent Task is paused on approval
                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_mid_chat_2",
                        "text": "Can we still chat?",
                    }
                )
                chat_batch = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message"
                        and ev.get("role") == "assistant"
                        and "keep chatting" in str(ev.get("content", ""))
                    ),
                )
                assert chat_batch[-1]["role"] == "assistant"
                assert not (workspace / "report.md").exists()

                # Approve the background gate
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": approval_id,
                        "decision": "approve",
                    }
                )

                # Wait for reactive follow-up Turn after Agent Task completes
                after_events = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message"
                        and ev.get("role") == "assistant"
                        and "Report written" in str(ev.get("content", ""))
                    ),
                )
                assert any(
                    ev.get("type") == "approval.resolved"
                    and ev.get("approval_id") == approval_id
                    and ev.get("decision") == "approve"
                    for ev in after_events
                )

        assert (workspace / "report.md").read_text(encoding="utf-8") == "# Report\nAll clear.\n"
        conn = sqlite3.connect(home / "purrcy.db")
        conn.row_factory = sqlite3.Row
        task_row = conn.execute(
            "SELECT status, output_text FROM background_tasks WHERE id = ?", (bg_task_id,)
        ).fetchone()
        assert task_row["status"] == "completed"
        tr_row = conn.execute(
            "SELECT approval_status, approval_id FROM tool_runs WHERE background_task_id = ?",
            (bg_task_id,),
        ).fetchone()
        conn.close()
        assert tr_row["approval_status"] == "approved"
        assert tr_row["approval_id"] == approval_id

    def test_mid_flight_approval_rejection_returns_structured_result_for_graceful_recovery(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        sentinel = workspace / "should_not_exist.txt"

        router = _RoutedToolLLMRouter(
            foreground_steps=[
                [
                    LLMToolCall(
                        call_id="fg_spawn_rej",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Run cleanup script",
                                "brief": "Run a shell command to clean up.",
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="Started cleanup agent in background.")],
                [LLMTextDelta(delta="Cleanup agent adapted after you rejected the command.")],
            ],
            agent_steps=[
                [
                    LLMToolCall(
                        call_id="agent_shell_rej",
                        name="shell_run",
                        arguments=json.dumps({"command": f"touch {sentinel}"}),
                    )
                ],
                [LLMTextDelta(delta="Command was rejected; skipped cleanup safely.")],
            ],
        )

        home = tmp_path / "home"
        app = create_app(deps=_deps(home, router, working_dir=workspace))
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_rej_1",
                        "text": "Run cleanup in the background.",
                    }
                )

                batch = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "approval.request"
                        and ev.get("source") == "background_task"
                    ),
                )
                approval_id = str(batch[-1]["approval_id"])
                bg_task_id = str(batch[-1]["background_task_id"])

                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": approval_id,
                        "decision": "reject",
                    }
                )

                _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message"
                        and ev.get("role") == "assistant"
                        and "adapted" in str(ev.get("content", ""))
                    ),
                )

        assert not sentinel.exists()
        # Agent Task step 2 received structured rejection JSON
        assert len(router.agent_calls) == 2
        tool_msgs = [
            str(m.get("content", "")) for m in router.agent_calls[1][0] if m.get("role") == "tool"
        ]
        assert len(tool_msgs) == 1
        parsed = json.loads(tool_msgs[0])
        assert parsed["status"] == "rejected"
        assert "rejected" in parsed["message"].lower()

        conn = sqlite3.connect(home / "purrcy.db")
        conn.row_factory = sqlite3.Row
        task_row = conn.execute(
            "SELECT status, output_text FROM background_tasks WHERE id = ?", (bg_task_id,)
        ).fetchone()
        tr_row = conn.execute(
            "SELECT approval_status FROM tool_runs WHERE background_task_id = ?",
            (bg_task_id,),
        ).fetchone()
        conn.close()
        assert task_row["status"] == "completed"
        assert "skipped cleanup" in str(task_row["output_text"])
        assert tr_row["approval_status"] == "rejected"

    def test_cancel_agent_task_while_paused_on_approval_dismisses_gate_and_cancels_loop(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        router = _RoutedToolLLMRouter(
            foreground_steps=[
                [
                    LLMToolCall(
                        call_id="fg_spawn_cancel_apr",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {"title": "Pending write task", "brief": "Write cancel_test.txt"}
                        ),
                    )
                ],
                [LLMTextDelta(delta="Started pending write task.")],
            ],
            agent_steps=[
                [
                    LLMToolCall(
                        call_id="agent_write_cancel",
                        name="file_write",
                        arguments=json.dumps({"path": "cancel_test.txt", "content": "nope"}),
                    )
                ],
                [LLMTextDelta(delta="Should never reach step 2.")],
            ],
        )

        home = tmp_path / "home"
        app = create_app(deps=_deps(home, router, working_dir=workspace))
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_cancel_apr",
                        "text": "Start pending write task.",
                    }
                )

                batch = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "approval.request"
                        and ev.get("source") == "background_task"
                    ),
                )
                approval_id = str(batch[-1]["approval_id"])
                bg_task_id = str(batch[-1]["background_task_id"])

                portal = client.portal
                assert portal is not None
                cancelled = portal.call(lambda: app.state.background_tasks.cancel_task(bg_task_id))
                assert cancelled is True

                events = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "background.updated"
                        and ev["task"]["task_id"] == bg_task_id
                        and ev["task"]["status"] == "cancelled"
                    ),
                )
                assert any(
                    ev.get("type") == "approval.resolved"
                    and ev.get("approval_id") == approval_id
                    and ev.get("decision") == "reject"
                    for ev in events
                )
                assert app.state.approvals.pending_snapshots() == []

        assert not (workspace / "cancel_test.txt").exists()
        assert len(router.agent_calls) == 1
        conn = sqlite3.connect(home / "purrcy.db")
        status = conn.execute(
            "SELECT status FROM background_tasks WHERE id = ?", (bg_task_id,)
        ).fetchone()[0]
        conn.close()
        assert status == "cancelled"

    def test_cancel_agent_task_while_running_subprocess_terminates_process_group(
        self, tmp_path: Path
    ) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        pid_file = workspace / "child.pid"
        script = workspace / "spawn_child.sh"
        script.write_text(
            f"#!/bin/sh\nsleep 60 &\necho $! > {pid_file}\nwait\n",
            encoding="utf-8",
        )
        script.chmod(0o755)

        router = _RoutedToolLLMRouter(
            foreground_steps=[
                [
                    LLMToolCall(
                        call_id="fg_spawn_subproc",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {"title": "Long subprocess agent", "brief": "Run spawn_child.sh"}
                        ),
                    )
                ],
                [LLMTextDelta(delta="Started subprocess agent.")],
            ],
            agent_steps=[
                [
                    LLMToolCall(
                        call_id="agent_subproc",
                        name="shell_run",
                        arguments=json.dumps({"command": f"sh {script}"}),
                    )
                ],
                [LLMTextDelta(delta="Should not reach step 2.")],
            ],
        )

        home = tmp_path / "home"
        app = create_app(
            deps=_deps(
                home,
                router,
                working_dir=workspace,
                allowlist_prefixes=["sh"],
            )
        )
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_cancel_subproc",
                        "text": "Run the subprocess agent.",
                    }
                )

                batch = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "background.updated"
                        and ev["task"]["kind"] == "agent"
                        and ev["task"]["status"] == "running"
                    ),
                )
                bg_task_id = str(batch[-1]["task"]["task_id"])

                # Wait for child sleep process PID to be written
                deadline = time.monotonic() + 5.0
                child_pid: int | None = None
                while time.monotonic() < deadline:
                    if pid_file.exists():
                        raw = pid_file.read_text(encoding="utf-8").strip()
                        if raw.isdigit():
                            child_pid = int(raw)
                            break
                    time.sleep(0.05)
                assert child_pid is not None
                assert _pid_alive(child_pid)

                portal = client.portal
                assert portal is not None
                cancelled = portal.call(lambda: app.state.background_tasks.cancel_task(bg_task_id))
                assert cancelled is True

                _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "background.updated"
                        and ev["task"]["task_id"] == bg_task_id
                        and ev["task"]["status"] == "cancelled"
                    ),
                )

                # Verify child process group was cleanly terminated
                kill_deadline = time.monotonic() + 3.0
                while time.monotonic() < kill_deadline and _pid_alive(child_pid):
                    time.sleep(0.05)
                assert not _pid_alive(child_pid)

        conn = sqlite3.connect(home / "purrcy.db")
        status = conn.execute(
            "SELECT status FROM background_tasks WHERE id = ?", (bg_task_id,)
        ).fetchone()[0]
        conn.close()
        assert status == "cancelled"

    def test_spawn_agent_task_sanitizes_secret_in_title_snapshot(self, tmp_path: Path) -> None:
        secret = "sk-agentsecret1234567890abcdef"
        router = _RoutedToolLLMRouter(
            foreground_steps=[
                [
                    LLMToolCall(
                        call_id="fg_spawn_secret",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {
                                "title": f"Inspect key {secret}",
                                "brief": "Check token usage.",
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="Started inspection.")],
                [LLMTextDelta(delta="Inspection complete.")],
            ],
            agent_steps=[[LLMTextDelta(delta="All clear.")]],
        )

        home = tmp_path / "home"
        app = create_app(deps=_deps(home, router))
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_secret_title",
                        "text": "Inspect key in background",
                    }
                )
                events = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "background.updated"
                        and ev["task"]["kind"] == "agent"
                        and ev["task"]["status"] == "running"
                    ),
                )
                started_task = events[-1]["task"]
                assert secret not in str(started_task["title"])
                assert "[REDACTED]" in str(started_task["title"])
