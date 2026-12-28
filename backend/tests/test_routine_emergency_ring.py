"""Tests for Routine allow_emergency_ring opt-in, taint-exempt ringing, caps, and cooldowns."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from asgi_lifespan import LifespanManager

from purrcy.app import create_app
from purrcy.contracts import CapturedNotificationIngestItem, DeviceToolResultEvent
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMTextDelta, LLMToolCall
from purrcy.routines import NotificationTrigger, RoutineDefinition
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


class _AutoRingDeviceSocket:
    """Mock Android device socket that automatically acknowledges android_ring_alarm."""

    def __init__(self, app: Any, device_id: str) -> None:
        self._app = app
        self._device_id = device_id
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        if payload.get("type") == "device_tool.call":
            self.sent.append(payload)
            call_id = str(payload["call_id"])
            asyncio.get_running_loop().call_soon(
                self._app.state.device_tool_dispatcher.handle_result,
                self._device_id,
                DeviceToolResultEvent(
                    type="device_tool.result",
                    call_id=call_id,
                    ok=True,
                    result={"ringing": True},
                ),
            )

    async def close(self, code: int = 1000, reason: str = "") -> None:
        pass


def _deps(home: Path, router: Any) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        env={"PURRCY_HOME": str(home)},
    )


async def _pair_and_connect_android(app: Any) -> tuple[str, _AutoRingDeviceSocket]:
    pairing = app.state.auth.create_pairing_code()
    tokens = await app.state.auth.pair_device(pairing.code, "Pixel 9", platform="android")
    sock = _AutoRingDeviceSocket(app, tokens.device_id)
    app.state.ws_manager.register(
        tokens.device_id,
        sock,
        client_role="device_service",
        capabilities=["device_tools"],
    )
    await app.state.tool_runner.refresh_android_paired_status()
    return tokens.device_id, sock


@pytest.mark.asyncio
async def test_routine_emergency_ring_requires_opt_in(tmp_path: Path) -> None:
    router = _ScriptedRouter(
        [
            [
                LLMToolCall(
                    call_id="c1",
                    name="android_ring_alarm",
                    arguments=json.dumps({"label": "Fire!"}),
                )
            ],
            json.dumps({"outcome": "nothing"}),
        ]
    )
    app = create_app(deps=_deps(tmp_path, router))
    async with LifespanManager(app):
        _, sock = await _pair_and_connect_android(app)
        routine = await app.state.routines.create(
            RoutineDefinition(
                name="Normal check",
                brief="Check status.",
                interval_minutes=30,
                allow_emergency_ring=False,
            )
        )
        await app.state.routines.run_now(routine.id)
        await asyncio.gather(*list(app.state.routines._runs.values()))
        assert sock.sent == []
        assert any(
            "allow_emergency_ring" in msg or "not available" in msg for msg in router.tool_messages
        )


@pytest.mark.asyncio
async def test_tainted_notification_routine_can_emergency_ring_with_cap_and_still_blocks_shell(
    tmp_path: Path,
) -> None:
    router = _ScriptedRouter(
        [
            [
                # Attempt shell_run under taint -> must be blocked
                LLMToolCall(
                    call_id="c_shell",
                    name="shell_run",
                    arguments=json.dumps({"command": "ls"}),
                ),
                # Ring with excessive duration -> must be allowed and clamped to 60s
                LLMToolCall(
                    call_id="c_ring1",
                    name="android_ring_alarm",
                    arguments=json.dumps({"label": "Mom emergency", "duration_seconds": 300}),
                ),
            ],
            [
                # Second ring in same run -> must be blocked by single-ring cap
                LLMToolCall(
                    call_id="c_ring2",
                    name="android_ring_alarm",
                    arguments=json.dumps({"label": "Second ring"}),
                ),
            ],
            # Return outcome=nothing to verify emergency ring still forces urgent Timeline report
            json.dumps({"outcome": "nothing"}),
        ]
    )
    app = create_app(deps=_deps(tmp_path, router))
    async with LifespanManager(app):
        device_id, sock = await _pair_and_connect_android(app)
        routine = await app.state.routines.create(
            RoutineDefinition(
                name="VIP Emergency",
                brief="Ring if Mom sends an urgent message.",
                notification_trigger=NotificationTrigger(
                    package_name="com.whatsapp",
                    title_regex=r"^Mom$",
                    debounce_seconds=0,
                ),
                allow_emergency_ring=True,
                emergency_ring_cooldown_seconds=600,
                allowed_commands=["ls"],
            )
        )
        now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        await app.state.captured_notifications.ingest_batch(
            device_id,
            [
                CapturedNotificationIngestItem(
                    notification_key="0|com.whatsapp|1|Mom|100",
                    package_name="com.whatsapp",
                    app_label="WhatsApp",
                    title="Mom",
                    text="Please call me immediately!",
                    posted_at=now_iso,
                    can_reply=True,
                )
            ],
        )
        rows = await app.state.captured_notifications.list_notifications(limit=10)
        await app.state.routines.on_notifications_ingested(rows)
        await asyncio.sleep(0.05)
        if app.state.routines._runs:
            await asyncio.gather(*list(app.state.routines._runs.values()))

        # Exactly 1 ring dispatched, duration clamped to 60s
        assert len(sock.sent) == 1
        assert sock.sent[0]["tool_name"] == "android_ring_alarm"
        assert sock.sent[0]["arguments"]["duration_seconds"] == 60
        assert sock.sent[0]["arguments"]["label"] == "Mom emergency"

        # Shell command was blocked by taint, second ring blocked by single-ring cap
        assert any("Shell commands are blocked" in msg for msg in router.tool_messages)
        assert any("already rung" in msg for msg in router.tool_messages)

        # Forced urgent report persisted on routine
        snap = await app.state.routines.get(routine.id)
        assert snap.last_outcome == "report"


@pytest.mark.asyncio
async def test_routine_emergency_ring_enforces_cooldown_across_runs(tmp_path: Path) -> None:
    router = _ScriptedRouter(
        [
            [
                LLMToolCall(
                    call_id="c1",
                    name="android_ring_alarm",
                    arguments=json.dumps({"label": "First alert"}),
                )
            ],
            json.dumps({"outcome": "report", "report": "Alert 1"}),
            [
                LLMToolCall(
                    call_id="c2",
                    name="android_ring_alarm",
                    arguments=json.dumps({"label": "Second alert"}),
                )
            ],
            json.dumps({"outcome": "nothing"}),
        ]
    )
    app = create_app(deps=_deps(tmp_path, router))
    async with LifespanManager(app):
        _, sock = await _pair_and_connect_android(app)
        routine = await app.state.routines.create(
            RoutineDefinition(
                name="Infra Alert",
                brief="Ring if server down.",
                interval_minutes=15,
                allow_emergency_ring=True,
                emergency_ring_cooldown_seconds=600,
            )
        )
        await app.state.routines.run_now(routine.id)
        await asyncio.gather(*list(app.state.routines._runs.values()))
        assert len(sock.sent) == 1

        # Second immediate run hits cooldown
        await app.state.routines.run_now(routine.id)
        await asyncio.gather(*list(app.state.routines._runs.values()))
        assert len(sock.sent) == 1
        assert any("cooldown active" in msg for msg in router.tool_messages)
