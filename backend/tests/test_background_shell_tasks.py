"""Integration tests for Shell Tasks, reactive follow-up Turns, and startup reconciliation."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sqlite3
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
    ws: Any, predicate: Callable[[dict[str, Any]], bool], limit: int = 60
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


class TestMigrationAndStartupReconciliation:
    def test_migration_0003_schema_and_startup_reconciles_interrupted_tasks(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        app1 = create_app(deps=_deps(home, _ScriptedToolLLMRouter(steps=[])))
        with TestClient(app1):
            db_file = home / "purrcy.db"
            assert db_file.exists()

        # Seed a completed task and two non-terminal tasks directly in SQLite to simulate a crash
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")

        # Verify user_version >= 3 and turns allows 'backgrounded'
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        assert version >= 3

        conn.execute(
            """
            INSERT INTO turns (turn_id, status, started_at)
            VALUES ('turn_bg_1', 'backgrounded', '2026-01-01T00:00:00+00:00')
            """
        )
        conn.execute(
            """
            INSERT INTO background_tasks (
                id, kind, title, status, origin_turn_id, brief_or_command,
                output_text, created_at, started_at
            ) VALUES (
                'bg_running_1', 'shell', 'Long build', 'running', 'turn_bg_1',
                'sleep 100', 'partial stdout line', '2026-01-01T00:00:00+00:00',
                '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO background_tasks (
                id, kind, title, status, origin_turn_id, brief_or_command,
                created_at, started_at
            ) VALUES (
                'bg_wait_1', 'agent', 'Investigate logs', 'awaiting_approval', NULL,
                'Check logs', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO background_tasks (
                id, kind, title, status, origin_turn_id, brief_or_command,
                output_text, exit_code, created_at, started_at, completed_at
            ) VALUES (
                'bg_done_1', 'shell', 'Quick echo', 'completed', NULL,
                'echo hi', 'hi', 0, '2026-01-01T00:00:00+00:00',
                '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:01+00:00'
            )
            """
        )
        # Verify tool_runs can link to background_task_id with NULL turn_id
        conn.execute(
            """
            INSERT INTO tool_runs (
                tool_run_id, turn_id, background_task_id, ordinal, tool_name,
                args_json, approval_status, created_at
            ) VALUES (
                'tr_bg_1', NULL, 'bg_running_1', 1, 'shell_run',
                '{"command":"sleep 100"}', 'approved', '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.commit()
        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        assert fk_violations == []
        conn.close()

        # Reboot Host Node: non-terminal tasks should be reconciled to 'interrupted'
        app2 = create_app(deps=_deps(home, _ScriptedToolLLMRouter(steps=[])))
        with TestClient(app2):
            conn2 = sqlite3.connect(db_file)
            conn2.row_factory = sqlite3.Row
            rows = {
                str(r["id"]): dict(r)
                for r in conn2.execute("SELECT * FROM background_tasks").fetchall()
            }
            conn2.close()

            assert rows["bg_running_1"]["status"] == "interrupted"
            assert rows["bg_running_1"]["completed_at"] is not None
            assert rows["bg_running_1"]["error_message"]
            assert rows["bg_running_1"]["output_text"] == "partial stdout line"

            assert rows["bg_wait_1"]["status"] == "interrupted"
            assert rows["bg_wait_1"]["completed_at"] is not None

            assert rows["bg_done_1"]["status"] == "completed"
            assert rows["bg_done_1"]["output_text"] == "hi"

    def test_graceful_shutdown_and_restart_marks_running_tasks_interrupted_and_cleans_processes(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        pid_file = workdir / "child.pid"
        script = workdir / "long_job.py"
        script.write_text(
            "import os, pathlib, time\n"
            f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
            "print('partial output before restart', flush=True)\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )

        class _SpawnBothRouter:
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
                last_user = next(
                    (
                        str(m.get("content", ""))
                        for m in reversed(messages)
                        if m.get("role") == "user"
                    ),
                    "",
                )
                if "Slow agent investigation" in last_user:
                    # Keep Agent Task running until shutdown cancels it
                    await asyncio.sleep(60)
                    yield LLMTextDelta(delta="never reached")
                    return

                has_tool_result = any(m.get("role") == "tool" for m in messages)
                if not has_tool_result:
                    yield LLMToolCall(
                        call_id="call_shell_1",
                        name="background_shell_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Long running build",
                                "command": f"python3 {script}",
                            }
                        ),
                    )
                    yield LLMToolCall(
                        call_id="call_agent_1",
                        name="background_agent_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Ongoing audit",
                                "brief": "Slow agent investigation",
                            }
                        ),
                    )
                    return
                yield LLMTextDelta(delta="Launched both background tasks.")

        app1 = create_app(
            deps=_deps(
                home,
                _SpawnBothRouter(),
                working_dir=workdir,
                allowlist_prefixes=["python3"],
            )
        )
        shell_task_id = ""
        agent_task_id = ""
        with TestClient(app1) as client1:
            token1 = _pair_device(client1, app1, "Desktop")
            with client1.websocket_connect(
                "/ws/agent", headers={"Origin": "http://localhost:3000"}
            ) as ws1:
                ws1.send_json({"type": "auth.hello", "token": token1})
                assert ws1.receive_json()["type"] == "session.snapshot"

                ws1.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg-start-both",
                        "text": "Run the build and audit in background",
                    }
                )
                events = _recv_until(
                    ws1,
                    lambda ev: (
                        ev.get("type") == "timeline.message"
                        and ev.get("role") == "assistant"
                        and "Launched both background tasks." in str(ev.get("content", ""))
                    ),
                )
                for ev in events:
                    if ev.get("type") == "background.updated":
                        task = ev["task"]
                        if task.get("kind") == "shell":
                            shell_task_id = str(task["task_id"])
                        elif task.get("kind") == "agent":
                            agent_task_id = str(task["task_id"])

                assert shell_task_id
                assert agent_task_id

                deadline = time.monotonic() + 3.0
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                assert pid_file.exists()
                child_pid = int(pid_file.read_text(encoding="utf-8").strip())
                assert _pid_alive(child_pid)
                # Give stdout pipe a brief moment to deliver the flushed line
                time.sleep(0.05)

        # Graceful shutdown must have terminated the child process cleanly
        deadline = time.monotonic() + 2.0
        while _pid_alive(child_pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not _pid_alive(child_pid)

        # Restart Host Node and inspect both tasks over REST
        app2 = create_app(deps=_deps(home, _ScriptedToolLLMRouter(steps=[])))
        with TestClient(app2) as client2:
            token2 = _pair_device(client2, app2, "Desktop2")
            headers2 = {"Authorization": f"Bearer {token2}"}

            shell_resp = client2.get(f"/api/background-tasks/{shell_task_id}", headers=headers2)
            assert shell_resp.status_code == 200
            shell_body = shell_resp.json()
            assert shell_body["status"] == "interrupted"
            assert shell_body["completed_at"] is not None
            assert shell_body["error_message"]
            assert "partial output before restart" in str(shell_body["output_text"] or "")

            agent_resp = client2.get(f"/api/background-tasks/{agent_task_id}", headers=headers2)
            assert agent_resp.status_code == 200
            agent_body = agent_resp.json()
            assert agent_body["status"] == "interrupted"
            assert agent_body["completed_at"] is not None
            assert agent_body["error_message"]

    def test_interrupted_task_surfaced_to_purrcy_on_next_turn_after_restart(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        app1 = create_app(deps=_deps(home, _ScriptedToolLLMRouter(steps=[])))
        with TestClient(app1):
            db_file = home / "purrcy.db"
            assert db_file.exists()

        # Seed a non-terminal running task to be reconciled as 'interrupted' on restart
        conn = sqlite3.connect(db_file)
        conn.execute(
            """
            INSERT INTO background_tasks (
                id, kind, title, status, origin_turn_id, brief_or_command,
                output_text, created_at, started_at
            ) VALUES (
                'bg_crash_1', 'shell', 'Nightly backup', 'running', NULL,
                'rsync -a /data /backup', 'copied 42 files',
                '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00'
            )
            """
        )
        conn.commit()
        conn.close()

        router2 = _ScriptedToolLLMRouter(
            steps=[
                [LLMTextDelta(delta="Your nightly backup was interrupted by the restart.")],
                [LLMTextDelta(delta="All set!")],
            ]
        )
        app2 = create_app(deps=_deps(home, router2))
        with TestClient(app2) as client2:
            token2 = _pair_device(client2, app2, "Desktop")
            with client2.websocket_connect(
                "/ws/agent", headers={"Origin": "http://localhost:3000"}
            ) as ws2:
                ws2.send_json({"type": "auth.hello", "token": token2})
                assert ws2.receive_json()["type"] == "session.snapshot"

                ws2.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg-after-restart-1",
                        "text": "Hey, how did the backup go?",
                    }
                )
                _recv_until(
                    ws2,
                    lambda ev: (
                        ev.get("type") == "timeline.message"
                        and ev.get("role") == "assistant"
                        and "interrupted by the restart" in str(ev.get("content", ""))
                    ),
                )

                assert len(router2.recorded_messages) >= 1
                first_turn_context = "\n".join(
                    str(m.get("content", "")) for m in router2.recorded_messages[0]
                )
                assert "Nightly backup" in first_turn_context
                assert "status=interrupted" in first_turn_context
                assert "copied 42 files" in first_turn_context

                # Second turn should NOT re-inject the already-delivered interrupted notification
                ws2.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg-after-restart-2",
                        "text": "Thanks!",
                    }
                )
                _recv_until(
                    ws2,
                    lambda ev: (
                        ev.get("type") == "timeline.message"
                        and ev.get("role") == "assistant"
                        and ev.get("content") == "All set!"
                    ),
                )
                second_turn_context = "\n".join(
                    str(m.get("content", ""))
                    for m in router2.recorded_messages[1]
                    if m.get("role") == "system"
                )
                assert "bg_crash_1" not in second_turn_context


class TestShellTaskSpawnAndGuardrails:
    def test_background_shell_spawn_requires_approval_unlocks_composer_and_hydrates_snapshot(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        gate_file = workdir / "release.flag"

        # Shell command waits for gate_file before finishing so it stays running during Turn 2
        cmd = (
            f"python3 -c \"import pathlib, time; p = pathlib.Path('{gate_file}'); "
            "print('starting build', flush=True); "
            "[time.sleep(0.05) for _ in range(100) if not p.exists()]; "
            "print('build ok')\""
        )
        llm = _ScriptedToolLLMRouter(
            steps=[
                # Turn 1 step 1: spawn shell task
                [
                    LLMToolCall(
                        call_id="call_bg_1",
                        name="background_shell_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Build project",
                                "command": cmd,
                            }
                        ),
                    )
                ],
                # Turn 1 step 2: confirm launch immediately
                [LLMTextDelta(delta="Started the build in the background!")],
                # Turn 2: normal foreground chat while build is still running
                [LLMTextDelta(delta="Yes, we can keep chatting while it runs.")],
                # Reactive follow-up Turn after build finishes
                [LLMTextDelta(delta="Your background build finished cleanly!")],
            ]
        )

        app = create_app(deps=_deps(home, llm, working_dir=workdir))
        with TestClient(app) as client:
            token1 = _pair_device(client, app, "Desktop")
            token2 = _pair_device(client, app, "Phone")

            with client.websocket_connect(
                "/ws/agent", headers={"origin": "http://localhost:3000"}
            ) as ws1:
                ws1.send_json({"type": "auth.hello", "token": token1})
                snap = ws1.receive_json()
                assert snap["type"] == "session.snapshot"
                assert snap["active_background_tasks"] == []

                ws1.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_spawn_1",
                        "text": "Run the build in the background",
                    }
                )
                events = _recv_until(ws1, lambda ev: ev.get("type") == "approval.request")
                req = events[-1]
                assert req["tool_name"] == "background_shell_spawn"
                assert req["source"] == "turn"

                ws1.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req["approval_id"],
                        "decision": "approve",
                    }
                )
                after_approve = _recv_until(
                    ws1,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )
                bg_updates = [e for e in after_approve if e.get("type") == "background.updated"]
                assert any(e["task"]["status"] == "running" for e in bg_updates)
                assert after_approve[-1]["content"] == "Started the build in the background!"
                task_id = bg_updates[0]["task"]["task_id"]

                # Reconnecting/second Paired Device sees active_background_tasks in session.snapshot
                with client.websocket_connect(
                    "/ws/agent", headers={"origin": "http://localhost:3000"}
                ) as ws2:
                    ws2.send_json({"type": "auth.hello", "token": token2})
                    snap2 = ws2.receive_json()
                    assert snap2["type"] == "session.snapshot"
                    assert len(snap2["active_background_tasks"]) == 1
                    assert snap2["active_background_tasks"][0]["task_id"] == task_id
                    assert snap2["active_background_tasks"][0]["title"] == "Build project"
                    assert snap2["active_background_tasks"][0]["status"] == "running"

                # Composer is unlocked: user sends Turn 2 while Shell Task is still running
                ws1.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_chat_2",
                        "text": "Can we keep chatting?",
                    }
                )
                turn2_events = _recv_until(
                    ws1,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )
                assert turn2_events[-1]["content"] == "Yes, we can keep chatting while it runs."

                # Release the background command so it completes cleanly
                gate_file.write_text("go", encoding="utf-8")
                done_events = _recv_until(
                    ws1,
                    lambda ev: (
                        ev.get("type") == "background.updated"
                        and ev.get("task", {}).get("task_id") == task_id
                        and ev.get("task", {}).get("status") == "completed"
                    ),
                )
                assert done_events[-1]["task"]["exit_code"] == 0

    def test_background_shell_spawn_allowlisted_and_enforces_concurrency_cap(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        gate_file = workdir / "cap.flag"
        wait_script = workdir / "wait_gate.py"
        wait_script.write_text(
            "import pathlib, sys, time\n"
            "p = pathlib.Path(sys.argv[1])\n"
            "for _ in range(200):\n"
            "    if p.exists():\n"
            "        break\n"
            "    time.sleep(0.05)\n",
            encoding="utf-8",
        )

        cmd = f"python3 {wait_script} {gate_file}"
        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_1",
                        name="background_shell_spawn",
                        arguments=json.dumps({"title": "Task 1", "command": cmd}),
                    ),
                    LLMToolCall(
                        call_id="call_2",
                        name="background_shell_spawn",
                        arguments=json.dumps({"title": "Task 2", "command": "python3 -V"}),
                    ),
                ],
                [LLMTextDelta(delta="Task 1 started; Task 2 hit the concurrency cap.")],
                [LLMTextDelta(delta="Task 1 finished.")],
            ]
        )

        app = create_app(
            deps=_deps(
                home,
                llm,
                working_dir=workdir,
                allowlist_prefixes=["python3"],
                approval_timeout_seconds=2.0,
                extra_env={"PURRCY_BACKGROUND_TASKS_MAX_CONCURRENT": "1"},
            )
        )
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect(
                "/ws/agent", headers={"origin": "http://localhost:3000"}
            ) as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_cap_1",
                        "text": "Start two tasks",
                    }
                )
                events = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )
                # No approval.request because 'python3' is allowlisted
                assert not any(e.get("type") == "approval.request" for e in events)
                # Second tool message passed to LLM must report concurrency limit reached
                second_step_msgs = llm.recorded_messages[1]
                tool_msgs = [m for m in second_step_msgs if m.get("role") == "tool"]
                assert len(tool_msgs) == 2
                assert "running" in tool_msgs[0]["content"]
                assert "concurrency limit" in tool_msgs[1]["content"].lower()

                gate_file.write_text("done", encoding="utf-8")
                _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "background.updated"
                        and ev.get("task", {}).get("status") == "completed"
                    ),
                )

    def test_shell_task_timeout_terminates_process_group_without_orphans(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        pid_file = workdir / "child.pid"

        # Spawn a child sleep process and record its PID, then wait
        cmd = f"sleep 60 & echo $! > {pid_file}; wait"
        llm = _ScriptedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_timeout",
                        name="background_shell_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Hung command",
                                "command": cmd,
                                "timeout_seconds": 0.4,
                            }
                        ),
                    )
                ],
                [LLMTextDelta(delta="Started hung command.")],
                [LLMTextDelta(delta="The command timed out.")],
            ]
        )

        app = create_app(deps=_deps(home, llm, working_dir=workdir))
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect(
                "/ws/agent", headers={"origin": "http://localhost:3000"}
            ) as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_timeout_1",
                        "text": "Run hung command",
                    }
                )
                req = _recv_until(ws, lambda ev: ev.get("type") == "approval.request")[-1]
                ws.send_json(
                    {
                        "type": "approval.respond",
                        "approval_id": req["approval_id"],
                        "decision": "approve",
                    }
                )
                events = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "background.updated"
                        and ev.get("task", {}).get("status") == "timed_out"
                    ),
                )
                assert events[-1]["task"]["status"] == "timed_out"

                assert pid_file.exists()
                child_pid = int(pid_file.read_text(encoding="utf-8").strip())
                assert not _pid_alive(child_pid), f"Child process {child_pid} leaked after timeout!"


class _GatedToolLLMRouter(_ScriptedToolLLMRouter):
    """Scripted LLM router that can pause a specific step index until an asyncio.Event is set."""

    def __init__(
        self,
        steps: list[list[LLMStreamItem]],
        *,
        gate_step_index: int | None = None,
    ) -> None:
        super().__init__(steps)
        self._gate_step_index = gate_step_index
        self._call_count = 0
        self.gate_entered = asyncio.Event()
        self.gate_release = asyncio.Event()

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        idx = self._call_count
        self._call_count += 1
        if self._gate_step_index is not None and idx == self._gate_step_index:
            self.gate_entered.set()
            await self.gate_release.wait()
        async for item in super().stream_with_tools(role, messages, tools):
            yield item


class TestReactiveFollowupTurns:
    def test_reactive_followup_triggers_when_idle_and_enters_tier1_history(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        script = workdir / "run_tests.py"
        script.write_text(
            "import time\ntime.sleep(0.2)\nprint('ALL 42 TESTS PASSED')\n",
            encoding="utf-8",
        )

        llm = _ScriptedToolLLMRouter(
            steps=[
                # Turn 1: spawn shell task
                [
                    LLMToolCall(
                        call_id="call_tests",
                        name="background_shell_spawn",
                        arguments=json.dumps(
                            {
                                "title": "Run pytest suite",
                                "command": f"python3 {script}",
                            }
                        ),
                    )
                ],
                # Turn 1 reply
                [LLMTextDelta(delta="Started the test suite in the background.")],
                # Reactive follow-up Turn (automatic when Shell Task finishes)
                [LLMTextDelta(delta="Great news — all 42 tests passed!")],
                # Turn 2: follow-up user question verifying Tier 1 history includes reactive reply
                [LLMTextDelta(delta="Yes, 42 tests passed in that run.")],
            ]
        )

        app = create_app(
            deps=_deps(
                home,
                llm,
                working_dir=workdir,
                allowlist_prefixes=["python3"],
                approval_timeout_seconds=2.0,
            )
        )
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect(
                "/ws/agent", headers={"origin": "http://localhost:3000"}
            ) as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_reactive_1",
                        "text": "Run the test suite in the background",
                    }
                )
                # Wait for Turn 1 assistant confirmation
                turn1_events = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )
                assert turn1_events[-1]["content"] == "Started the test suite in the background."

                # Now wait for the automatic reactive follow-up assistant message
                followup_events = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )
                followup_msg = followup_events[-1]
                assert followup_msg["content"] == "Great news — all 42 tests passed!"
                # Reactive follow-up Turn must NOT have inserted a synthetic user bubble
                assert not any(
                    ev.get("type") == "timeline.message" and ev.get("role") == "user"
                    for ev in followup_events
                )

                # Verify the reactive LLM prompt contained the task result
                reactive_msgs = llm.recorded_messages[2]
                combined_reactive_prompt = "\n".join(
                    str(m.get("content", "")) for m in reactive_msgs
                )
                assert "Run pytest suite" in combined_reactive_prompt
                assert "ALL 42 TESTS PASSED" in combined_reactive_prompt

                # Send Turn 2 and confirm Tier 1 history includes the reactive assistant message
                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_reactive_2",
                        "text": "How many tests passed?",
                    }
                )
                turn2_events = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )
                assert turn2_events[-1]["content"] == "Yes, 42 tests passed in that run."
                turn2_prompt = llm.recorded_messages[3]
                assert any(
                    m.get("role") == "assistant"
                    and "Great news — all 42 tests passed!" in str(m.get("content", ""))
                    for m in turn2_prompt
                )

    def test_multiple_completions_during_active_turn_coalesce_into_one_followup(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        workdir = tmp_path / "workspace"
        workdir.mkdir()
        gate_file = workdir / "go.flag"
        ok_script = workdir / "ok_task.py"
        ok_script.write_text(
            "import pathlib, sys, time\n"
            "p = pathlib.Path(sys.argv[1])\n"
            "for _ in range(200):\n"
            "    if p.exists():\n"
            "        break\n"
            "    time.sleep(0.03)\n"
            "print('TASK_ALPHA_OK')\n",
            encoding="utf-8",
        )
        fail_script = workdir / "fail_task.py"
        fail_script.write_text(
            "import pathlib, sys, time\n"
            "p = pathlib.Path(sys.argv[1])\n"
            "for _ in range(200):\n"
            "    if p.exists():\n"
            "        break\n"
            "    time.sleep(0.03)\n"
            "print('TASK_BETA_BOOM')\n"
            "sys.exit(2)\n",
            encoding="utf-8",
        )

        # Step 0: spawn 2 tasks; Step 1: confirm; Step 2 (gated): foreground Turn 2;
        # Step 3: single coalesced reactive follow-up
        llm = _GatedToolLLMRouter(
            steps=[
                [
                    LLMToolCall(
                        call_id="call_a",
                        name="background_shell_spawn",
                        arguments=json.dumps(
                            {"title": "Alpha build", "command": f"python3 {ok_script} {gate_file}"}
                        ),
                    ),
                    LLMToolCall(
                        call_id="call_b",
                        name="background_shell_spawn",
                        arguments=json.dumps(
                            {"title": "Beta lint", "command": f"python3 {fail_script} {gate_file}"}
                        ),
                    ),
                ],
                [LLMTextDelta(delta="Launched Alpha and Beta.")],
                [LLMTextDelta(delta="Foreground Turn 2 answer.")],
                [LLMTextDelta(delta="Coalesced update: Alpha passed, Beta failed.")],
            ],
            gate_step_index=2,
        )

        app = create_app(
            deps=_deps(
                home,
                llm,
                working_dir=workdir,
                allowlist_prefixes=["python3"],
                approval_timeout_seconds=2.0,
            )
        )
        with TestClient(app) as client:
            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect(
                "/ws/agent", headers={"origin": "http://localhost:3000"}
            ) as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_coal_1",
                        "text": "Run Alpha and Beta",
                    }
                )
                _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )

                # Start foreground Turn 2 (which pauses at step 2)
                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_coal_2",
                        "text": "Tell me a joke while those run",
                    }
                )
                _recv_until(
                    ws,
                    lambda ev: ev.get("type") == "status.update",
                )

                # Release BOTH background tasks while Turn 2 is still active
                gate_file.write_text("go", encoding="utf-8")
                seen_terminal = 0
                while seen_terminal < 2:
                    ev = cast(dict[str, Any], ws.receive_json())
                    if ev.get("type") == "background.updated" and ev["task"]["status"] in (
                        "completed",
                        "failed",
                    ):
                        seen_terminal += 1

                # Now release foreground Turn 2
                llm.gate_release.set()

                # First assistant reply must be Turn 2
                turn2_done = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )
                assert turn2_done[-1]["content"] == "Foreground Turn 2 answer."

                # Next assistant reply must be the SINGLE coalesced reactive follow-up Turn
                coalesced_done = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )
                assert (
                    coalesced_done[-1]["content"] == "Coalesced update: Alpha passed, Beta failed."
                )

                # Exactly 4 LLM calls total (no second reactive follow-up!)
                assert len(llm.recorded_messages) == 4
                coalesced_prompt = "\n".join(
                    str(m.get("content", "")) for m in llm.recorded_messages[3]
                )
                assert "Alpha build" in coalesced_prompt
                assert "TASK_ALPHA_OK" in coalesced_prompt
                assert "Beta lint" in coalesced_prompt
                assert "TASK_BETA_BOOM" in coalesced_prompt

    def test_user_prompt_takes_priority_and_injects_queued_task_outcomes(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        llm = _ScriptedToolLLMRouter(
            steps=[
                [LLMTextDelta(delta="Here is your answer, and by the way your deploy succeeded!")],
            ]
        )

        app = create_app(deps=_deps(home, llm, approval_timeout_seconds=2.0))
        with TestClient(app) as client:
            # Seed a completed, undelivered Background Task before the user sends a prompt
            db_file = home / "purrcy.db"
            conn = sqlite3.connect(db_file)
            conn.execute(
                """
                INSERT INTO background_tasks (
                    id, kind, title, status, brief_or_command,
                    result_summary, output_text, exit_code,
                    notification_delivered_at, created_at, started_at, completed_at
                ) VALUES (
                    'bg_queued_1', 'shell', 'Deploy staging', 'completed', 'deploy.sh',
                    'Exited with code 0. Deployed v1.2.3', 'Deployed v1.2.3', 0,
                    NULL, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00',
                    '2026-01-01T00:00:05+00:00'
                )
                """
            )
            conn.commit()
            conn.close()

            token = _pair_device(client, app, "Desktop")
            with client.websocket_connect(
                "/ws/agent", headers={"origin": "http://localhost:3000"}
            ) as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                ws.receive_json()

                ws.send_json(
                    {
                        "type": "prompt.send",
                        "client_msg_id": "msg_prio_1",
                        "text": "What is for dinner?",
                    }
                )
                events = _recv_until(
                    ws,
                    lambda ev: (
                        ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                    ),
                )
                assert (
                    events[-1]["content"]
                    == "Here is your answer, and by the way your deploy succeeded!"
                )
                # The user Turn's LLM messages must contain the injected completed task outcome
                prompt_text = "\n".join(str(m.get("content", "")) for m in llm.recorded_messages[0])
                assert "Deploy staging" in prompt_text
                assert "Deployed v1.2.3" in prompt_text
                assert "What is for dinner?" in prompt_text

            # Notification must now be marked delivered in SQLite (no duplicate follow-up)
            conn2 = sqlite3.connect(db_file)
            row = conn2.execute(
                "SELECT notification_delivered_at FROM background_tasks WHERE id = 'bg_queued_1'"
            ).fetchone()
            conn2.close()
            assert row is not None and row[0] is not None


def test_background_task_prompt_and_tool_schemas_document_automatic_wakeup(
    tmp_path: Path,
) -> None:
    """System prompt and spawn tool descriptions must tell the LLM that Background Tasks
    automatically wake it up with a follow-up Turn on completion, and not to manually detach
    in shell_run."""
    llm = _ScriptedToolLLMRouter(steps=[[LLMTextDelta(delta="Got it.")]])
    app = create_app(_deps(tmp_path / "home", llm))
    with TestClient(app) as client:
        token = _pair_device(client, app, "Test Device")
        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg_prompt_docs_1",
                    "text": "Hi",
                }
            )
            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                ),
            )

    assert llm.recorded_messages
    system_prompt = str(llm.recorded_messages[0][0]["content"]).lower()
    assert "automatically" in system_prompt and "follow-up" in system_prompt
    assert "shell_run" in system_prompt

    tools_by_name = {
        t["function"]["name"]: t["function"]["description"].lower()
        for t in llm.recorded_tools[0]
    }
    shell_desc = tools_by_name["background_shell_spawn"]
    agent_desc = tools_by_name["background_agent_spawn"]
    assert "automatically" in shell_desc and "follow-up" in shell_desc
    assert "automatically" in agent_desc and "follow-up" in agent_desc


def test_failed_reactive_followup_preserves_undelivered_notification_for_next_turn(
    tmp_path: Path,
) -> None:
    """If the reactive follow-up Turn errors before persisting a reply, the Background Task
    notification remains undelivered (and does not infinite-loop), so the user's next Turn
    still receives the completed task result."""

    class _FailOnceReactiveLLMRouter(_ScriptedToolLLMRouter):
        def __init__(self, steps: list[list[LLMStreamItem]]) -> None:
            super().__init__(steps)
            self.failed_reactive_once = False

        async def stream_with_tools(
            self,
            role: str,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> AsyncIterator[LLMStreamItem]:
            self.recorded_messages.append([dict(m) for m in messages])
            self.recorded_tools.append(list(tools))
            step = self._steps.pop(0)
            if not step and not self.failed_reactive_once:
                self.failed_reactive_once = True
                raise RuntimeError("transient LLM outage")
            for item in step:
                yield item

    llm = _FailOnceReactiveLLMRouter(
        steps=[
            # Turn 1 step 1: spawn a quick allowlisted Shell Task
            [
                LLMToolCall(
                    call_id="call_shell_err_1",
                    name="background_shell_spawn",
                    arguments=json.dumps({"title": "Egg timer", "command": "echo timer-done"}),
                )
            ],
            # Turn 1 step 2: confirm launch
            [LLMTextDelta(delta="Timer started!")],
            # Reactive follow-up Turn: empty marker triggers transient RuntimeError
            [],
            # User's next Turn: should receive the preserved Egg timer notification
            [LLMTextDelta(delta="Your egg timer finished earlier!")],
        ]
    )
    app = create_app(
        _deps(
            tmp_path / "home",
            llm,
            working_dir=tmp_path,
            allowlist_prefixes=["echo"],
        )
    )
    with TestClient(app) as client:
        token = _pair_device(client, app, "Test Device")
        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            ws.receive_json()

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg_fail_reactive_1",
                    "text": "Start an egg timer",
                }
            )
            # Wait for initial assistant reply, then the reactive Turn error
            _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                ),
            )
            err_events = _recv_until(ws, lambda ev: ev.get("type") == "turn.error")
            assert err_events[-1]["type"] == "turn.error"

            # Briefly wait to prove it does NOT spin retrying the failed reactive turn
            time.sleep(0.1)
            assert len(llm.recorded_messages) == 3

            # Next user prompt should receive the preserved notification
            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "msg_fail_reactive_2",
                    "text": "Any updates?",
                }
            )
            reply_events = _recv_until(
                ws,
                lambda ev: (
                    ev.get("type") == "timeline.message" and ev.get("role") == "assistant"
                ),
            )
            assert reply_events[-1]["content"] == "Your egg timer finished earlier!"

    # Verify the preserved Shell Task result was injected into the user's follow-up Turn
    next_turn_prompt = "\n".join(str(m.get("content", "")) for m in llm.recorded_messages[3])
    assert "Egg timer" in next_turn_prompt
    assert "timer-done" in next_turn_prompt
