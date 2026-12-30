"""Tests for Saved Places CRUD, Context Signal Reminders, and untainted Context Signal Routines."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient

from purrcy.app import create_app
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMTextDelta, LLMToolCall
from purrcy.routines import ContextSignalTrigger, RoutineDefinition
from purrcy.secrets import InMemorySecretStore


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _ScriptedRouter:
    def __init__(self, steps: list[list[LLMToolCall] | str]) -> None:
        self._steps = list(steps)
        self.tool_messages: list[str] = []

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


def _deps(home: Path, router: Any = None) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        env={"PURRCY_HOME": str(home)},
    )


@pytest.mark.asyncio
async def test_saved_places_crud_and_context_signal_fires_reminder_and_untainted_routine(
    tmp_path: Path,
) -> None:
    router = _ScriptedRouter(
        [
            [
                # Untainted Context Signal Routine CAN run pre-approved Linux shell commands!
                LLMToolCall(
                    call_id="c_shell",
                    name="shell_run",
                    arguments=json.dumps({"command": "echo home-arrived"}),
                )
            ],
            json.dumps({"outcome": "report", "report": "Welcome home!"}),
        ]
    )
    app = create_app(deps=_deps(tmp_path, router))
    async with LifespanManager(app):
        pairing = app.state.auth.create_pairing_code()
        tokens = await app.state.auth.pair_device(pairing.code, "Pixel 9", platform="android")
        headers = {"Authorization": f"Bearer {tokens.access_token}"}

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # 1. Create Saved Place via REST API
            create_resp = await client.post(
                "/api/saved-places",
                headers=headers,
                json={
                    "name": "Home",
                    "latitude": 30.0444,
                    "longitude": 31.2357,
                    "radius_meters": 150,
                },
            )
            assert create_resp.status_code == 201
            place = create_resp.json()
            assert place["name"] == "Home"

            # 2. List & update Saved Place
            list_resp = await client.get("/api/saved-places", headers=headers)
            assert list_resp.status_code == 200
            assert len(list_resp.json()) == 1

            patch_resp = await client.patch(
                f"/api/saved-places/{place['id']}",
                headers=headers,
                json={"radius_meters": 200},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["radius_meters"] == 200

            # 3. Create Context Signal Reminder (deterministic, zero LLM)
            rem = await app.state.reminders.create(
                title="Take out the trash",
                context_signal_type="entered_place",
                context_signal_target="Home",
            )
            assert rem.last_fired_at is None

            # 4. Create untainted Context Signal Routine (Phone -> Linux handoff)
            routine = await app.state.routines.create(
                RoutineDefinition(
                    name="Home arrival routine",
                    brief="Run welcome script on Linux when I arrive home.",
                    context_signal_trigger=ContextSignalTrigger(
                        signal_type="entered_place",
                        target="Home",
                        cooldown_seconds=300,
                    ),
                    allowed_commands=["echo"],
                )
            )

            # 5. Ingest Context Signal -> fires BOTH deterministic Reminder and untainted Routine
            sig_resp = await client.post(
                "/api/device/events/context-signal",
                headers=headers,
                json={"signal_type": "entered_place", "target": "Home"},
            )
            assert sig_resp.status_code == 200
            body = sig_resp.json()
            assert body["triggered_reminders"] == 1
            assert body["triggered_routines"] == 1

            await asyncio.gather(*list(app.state.routines._runs.values()))

            # Reminder was marked fired deterministically
            rem_after = await app.state.reminders.get(rem.id)
            assert rem_after.last_fired_at is not None

            # Routine ran untainted and executed Linux shell command!
            assert any("home-arrived" in msg for msg in router.tool_messages)
            routine_after = await app.state.routines.get(routine.id)
            assert routine_after.last_outcome == "report"

            # 6. Bluetooth Context Signal with ISO-8601 Z occurred_at timestamp succeeds
            bt_resp = await client.post(
                "/api/device/events/context-signal",
                headers=headers,
                json={
                    "signal_type": "bluetooth_connected",
                    "target": "CAR MULTIMEDIA",
                    "occurred_at": "2026-12-30T05:54:37.252Z",
                },
            )
            assert bt_resp.status_code == 200
            assert bt_resp.json()["accepted"] is True

            # 7. Delete Saved Place
            del_resp = await client.delete(f"/api/saved-places/{place['id']}", headers=headers)
            assert del_resp.status_code == 204
