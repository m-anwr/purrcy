"""Tests for Linux watched-folder Routines with real tmp_path and taint isolation."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from asgi_lifespan import LifespanManager

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMTextDelta, LLMToolCall
from purrcy.routines import RoutineDefinition, WatchedFolderTrigger
from purrcy.secrets import InMemorySecretStore


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _ScriptedRouter:
    def __init__(self, steps: list[list[LLMToolCall] | str]) -> None:
        self._steps = list(steps)
        self.tool_messages: list[str] = []
        self.user_messages: list[str] = []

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
    ) -> AsyncIterator[LLMTextDelta | LLMToolCall | LLMStepMetadata]:
        for msg in messages:
            if msg.get("role") == "tool":
                content = str(msg.get("content", ""))
                if content not in self.tool_messages:
                    self.tool_messages.append(content)
            elif msg.get("role") == "user":
                content = str(msg.get("content", ""))
                if content not in self.user_messages:
                    self.user_messages.append(content)
        if not self._steps:
            yield LLMTextDelta(delta=json.dumps({"outcome": "nothing"}))
            yield LLMStepMetadata(model_id="test-model")
            return
        step = self._steps.pop(0)
        if isinstance(step, str):
            yield LLMTextDelta(delta=step)
        else:
            for call in step:
                yield call
        yield LLMStepMetadata(model_id="test-model")


def _deps(home: Path, router: Any) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        env={"PURRCY_HOME": str(home)},
    )


@pytest.mark.asyncio
async def test_watched_folder_routine_ignores_baseline_fires_on_new_file_and_enforces_taint(
    tmp_path: Path,
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "existing.txt").write_text("Old file", encoding="utf-8")

    router = _ScriptedRouter(
        [
            [
                # Attempt shell_run under taint -> MUST be blocked!
                LLMToolCall(
                    call_id="c_shell",
                    name="shell_run",
                    arguments=json.dumps({"command": "echo pwned"}),
                )
            ],
            json.dumps({"outcome": "report", "report": "New invoice detected: $42.00"}),
        ]
    )
    app = create_app(deps=_deps(tmp_path / "home", router))
    async with LifespanManager(app):
        routine = await app.state.routines.create(
            RoutineDefinition(
                name="Invoice watcher",
                brief="Summarize newly dropped invoice files.",
                watched_folder_trigger=WatchedFolderTrigger(
                    path=str(inbox),
                    glob_pattern="*.txt",
                    debounce_seconds=0,
                ),
                allowed_commands=["echo"],
            )
        )

        # First scan seeds baseline (existing.txt does NOT fire)
        fired_baseline = await app.state.watched_folders.scan_once()
        assert fired_baseline == 0

        # Dropping a non-matching file does not fire
        (inbox / "ignore.log").write_text("log", encoding="utf-8")
        assert await app.state.watched_folders.scan_once() == 0

        # Dropping a matching file fires the Routine tainted as Untrusted External Content
        (inbox / "invoice_001.txt").write_text("Invoice total: $42.00", encoding="utf-8")
        fired_new = await app.state.watched_folders.scan_once()
        assert fired_new == 1
        await asyncio.gather(*list(app.state.routines._runs.values()))

        # Dropped file content was delivered wrapped as Untrusted External Content
        assert any("Invoice total: $42.00" in msg for msg in router.user_messages)
        # Shell command was strictly blocked under taint
        assert any("Shell commands are blocked" in msg for msg in router.tool_messages)

        snap = await app.state.routines.get(routine.id)
        assert snap.last_outcome == "report"
