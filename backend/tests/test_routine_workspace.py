"""Tests for read-only Google Workspace access in scheduled Routines."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from asgi_lifespan import LifespanManager

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStreamItem, LLMTextDelta, LLMToolCall
from purrcy.routines import RoutineDefinition, RoutineService
from purrcy.secrets import InMemorySecretStore
from purrcy.tunnels import NoneTunnelProvider
from purrcy.workspace_read import discover_gws_read_commands, run_gws_read


def _write_fake_gwscli(bin_dir: Path, log_file: Path) -> None:
    script = bin_dir / "gwscli"
    script.write_text(
        f"""#!{sys.executable}
import json, sys
args = sys.argv[1:]
if args == ["commands"]:
    print(json.dumps({{"commands": [
        {{"command": "gmail search_threads", "service": "gmail", "tool": "search_threads",
          "annotations": {{"readOnlyHint": True}}}},
        {{"command": "gmail send_message", "service": "gmail", "tool": "send_message",
          "annotations": {{"readOnlyHint": False}}}},
        {{"command": "calendar list_events", "service": "calendar", "tool": "list_events",
          "annotations": {{"readOnlyHint": True}}}},
        {{"command": "tasks list_tasks", "service": "tasks", "tool": "list_tasks",
          "annotations": {{"readOnlyHint": True}}}},
    ]}}))
    sys.exit(0)
with open({str(log_file)!r}, "a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\\n")
if args[:2] == ["gmail", "search_threads"]:
    print(json.dumps({{"threads": [{{"id": "t1", "subject": "Invoice overdue"}}]}}))
elif args[:2] == ["calendar", "list_events"]:
    print(json.dumps({{"items": [{{"id": "e1", "summary": "Dentist"}}]}}))
elif args[:2] == ["tasks", "list_tasks"]:
    print(json.dumps({{"tasks": [{{"id": "task1", "title": "Renew passport"}}]}}))
else:
    print("unexpected command", file=sys.stderr)
    sys.exit(2)
""",
        encoding="utf-8",
    )
    script.chmod(0o755)


class _WorkspaceRouter:
    def __init__(self) -> None:
        self.tool_names_seen: list[str] = []
        self.tools_seen: list[dict[str, Any]] = []
        self.report = ""
        self._step = 0

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return "ok"

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        yield "ok"

    async def stream_with_tools(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[LLMStreamItem]:
        self.tools_seen = tools
        self.tool_names_seen = [str(tool.get("function", {}).get("name", "")) for tool in tools]
        calls = [
            {
                "command": "gmail search_threads",
                "args": [
                    "--query",
                    "in:inbox is:unread newer_than:1d",
                    "--pageSize",
                    "10",
                    "--view",
                    "THREAD_VIEW_MINIMAL",
                ],
            },
            {
                "command": "calendar list_events",
                "args": [
                    "--startTime",
                    "2026-12-22T00:00:00",
                    "--endTime",
                    "2026-12-23T00:00:00",
                    "--timeZone",
                    "Africa/Cairo",
                    "--pageSize",
                    "10",
                    "--orderBy",
                    "startTime",
                ],
            },
            {"command": "tasks list_tasks", "args": ["--pageSize", "20"]},
        ]
        if self._step < len(calls):
            call = calls[self._step]
            self._step += 1
            yield LLMToolCall(
                call_id=f"call_gws_{self._step}",
                name="gwscli_read",
                arguments=json.dumps(call),
            )
            return
        if self._step == len(calls):
            self._step += 1
            yield LLMToolCall(
                call_id="call_forbidden_shell",
                name="shell_run",
                arguments=json.dumps({"command": "gwscli gmail send_message"}),
            )
            return
        if self._step == len(calls) + 1:
            self._step += 1
            yield LLMToolCall(
                call_id="call_forbidden_write",
                name="gwscli_read",
                arguments=json.dumps({"command": "gmail send_message", "args": ["--body", "nope"]}),
            )
            return
        tool_output = "\n".join(
            str(message.get("content", "")) for message in messages if message.get("role") == "tool"
        )
        found = all(
            marker in tool_output for marker in ("Invoice overdue", "Dentist", "Renew passport")
        )
        self.report = (
            "Overdue invoice; dentist today; renew passport."
            if found
            else "Workspace data was not returned by the tools."
        )
        payload = json.dumps(
            {
                "outcome": "report",
                "report": self.report,
                "dedupe_key": "workspace-check-1",
                "urgency": "time-sensitive",
            }
        )
        yield LLMTextDelta(delta=f"Result:\n```json\n{payload}\n```")


class _Embedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


@pytest.mark.asyncio
async def test_routine_checks_gmail_calendar_and_tasks_only_with_readonly_gwscli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "gws-calls.jsonl"
    _write_fake_gwscli(bin_dir, log_file)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")

    router = _WorkspaceRouter()
    now = datetime(2026, 12, 22, 7, 55, tzinfo=UTC)  # 09:55 in Africa/Cairo.
    app = create_app(
        HostNodeDeps(
            llm_router=router,
            embedder=_Embedder(),
            secret_store=InMemorySecretStore(),
            tunnel_provider=NoneTunnelProvider(),
            env={
                "PURRCY_HOME": str(tmp_path / "home"),
                "PURRCY_SCRATCH_DIR": str(tmp_path / "scratch"),
            },
            routine_clock=lambda: now,
        )
    )
    async with LifespanManager(app):
        pairing = app.state.auth.create_pairing_code()
        http = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=http, base_url="http://test") as client:
            pair = await client.post(
                "/api/auth/pair",
                json={"code": pairing.code, "device_name": "Workspace Test"},
            )
            headers = {"Authorization": f"Bearer {pair.json()['access_token']}"}
            routines: RoutineService = app.state.routines
            routine = await routines.create(
                RoutineDefinition(
                    name="Daily workspace check",
                    brief="Check my Gmail, Google Calendar, and Google Tasks.",
                    timezone="Africa/Cairo",
                    cron="0 10 * * *",
                    workspace_read=True,
                )
            )
            assert routine.workspace_read is True
            now += timedelta(minutes=5)
            await routines.tick()
            async with asyncio.timeout(5):
                while (await routines.get(routine.id)).last_outcome == "running":
                    await asyncio.sleep(0.01)
            completed = await routines.get(routine.id)
            assert completed.last_outcome == "report", completed.last_error
            assert router.report == "Overdue invoice; dentist today; renew passport."
            assert router.tool_names_seen == ["gwscli_read"]
            command_schema = router.tools_seen[0]["function"]["parameters"]["properties"]["command"]
            assert command_schema["enum"] == [
                "calendar list_events",
                "gmail search_threads",
                "tasks list_tasks",
            ]
            async with app.state.db.connection.execute(
                """SELECT routine_report, routine_urgency FROM background_tasks
                   WHERE routine_id = ? ORDER BY rowid DESC LIMIT 1""",
                (routine.id,),
            ) as cursor:
                queued = await cursor.fetchone()
            assert int(queued["routine_report"]) == 1
            assert queued["routine_urgency"] == "urgent"

            timeline = await client.get("/api/timeline", headers=headers)
            messages = timeline.json()["messages"]
            assert any(
                message["role"] == "assistant" and router.report in message["content"]
                for message in messages
            )
            calls = [
                json.loads(line)
                for line in log_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            assert [call[:2] for call in calls] == [
                ["gmail", "search_threads"],
                ["calendar", "list_events"],
                ["tasks", "list_tasks"],
            ]
            async with app.state.db.connection.execute(
                """SELECT tool_name, approval_status, output_text
                   FROM tool_runs WHERE background_task_id = (
                       SELECT id FROM background_tasks
                       WHERE routine_id = ? ORDER BY rowid DESC LIMIT 1
                   ) ORDER BY ordinal""",
                (routine.id,),
            ) as cursor:
                rows = list(await cursor.fetchall())
            assert [row["tool_name"] for row in rows] == [
                "gwscli_read",
                "gwscli_read",
                "gwscli_read",
                "shell_run",
                "gwscli_read",
            ]
            assert [row["approval_status"] for row in rows] == [
                "auto",
                "auto",
                "auto",
                "rejected",
                "rejected",
            ]
            assert "gmail send_message" not in json.dumps(calls)
            assert len(calls) == 3


async def test_workspace_read_rejects_writes_and_global_flags() -> None:
    write = await run_gws_read({"command": "gmail send_message", "args": []})
    token = await run_gws_read(
        {
            "command": "gmail search_threads",
            "args": ["--query", "-is:unread", "--oauth_token", "x"],
        }
    )
    assert not write.ok
    assert write.policy_rejected
    assert "not in the current read-only gwscli command catalog" in write.output
    assert not token.ok
    assert token.policy_rejected
    assert "Authentication token flags are not allowed" in token.output


def test_workspace_routine_cannot_combine_scratch_file_source() -> None:
    with pytest.raises(ValueError, match="Choose either a Scratch file or Google Workspace"):
        RoutineDefinition(
            name="Conflicting source",
            brief="Check both",
            cron="0 10 * * *",
            workspace_read=True,
            source_file="events.ics",
        )


async def test_workspace_discovery_retries_transient_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    counter = tmp_path / "count"
    script = bin_dir / "gwscli"
    script.write_text(
        f"""#!{sys.executable}
import json, sys
from pathlib import Path
p = Path({str(counter)!r})
n = int(p.read_text()) if p.exists() else 0
p.write_text(str(n + 1))
if n == 0:
    print("transient catalog failure", file=sys.stderr)
    sys.exit(1)
print(json.dumps({{"commands": [{{"command": "gmail search_threads",
    "annotations": {{"readOnlyHint": True}}}}]}}))
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")
    commands = await discover_gws_read_commands(attempts=2, timeout=2.0)
    assert commands == ["gmail search_threads"]
    assert counter.read_text() == "2"


async def test_failed_gwscli_discovery_fails_routine_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "gwscli"
    script.write_text(
        f"""#!{sys.executable}
import sys
if sys.argv[1:] == ["commands"]:
    print("simulated catalog failure", file=sys.stderr)
    sys.exit(1)
sys.exit(2)
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")
    now = datetime(2026, 12, 22, 7, 55, tzinfo=UTC)
    app = create_app(
        HostNodeDeps(
            llm_router=_WorkspaceRouter(),
            embedder=_Embedder(),
            secret_store=InMemorySecretStore(),
            tunnel_provider=NoneTunnelProvider(),
            env={
                "PURRCY_HOME": str(tmp_path / "home"),
                "PURRCY_SCRATCH_DIR": str(tmp_path / "scratch"),
            },
            routine_clock=lambda: now,
        )
    )
    async with LifespanManager(app):
        routine = await app.state.routines.create(
            RoutineDefinition(
                name="Workspace discovery failure",
                brief="Check workspace",
                timezone="Africa/Cairo",
                cron="0 10 * * *",
                workspace_read=True,
            )
        )
        failed = await app.state.routines.run_now(routine.id)
        assert failed.last_outcome == "failed"
        assert failed.last_error is not None
        assert "Could not discover read-only gwscli commands" in failed.last_error
        assert "simulated catalog failure" in failed.last_error
        cursor = await app.state.db.connection.execute(
            "SELECT COUNT(*) AS total FROM background_tasks WHERE routine_id = ?",
            (routine.id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        assert int(row["total"]) == 0
