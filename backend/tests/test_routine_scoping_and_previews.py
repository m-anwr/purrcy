"""Tests for Routine schema migration, Android capability scoping,
device_id pinning, and trigger previews.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from asgi_lifespan import LifespanManager
from pydantic import ValidationError

from purrcy.app import create_app
from purrcy.contracts import CapturedNotificationIngestItem, DeviceToolResultEvent
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMTextDelta, LLMToolCall
from purrcy.routines import ContextSignalTrigger, RoutineDefinition
from purrcy.secrets import InMemorySecretStore
from purrcy.tools import (
    CAPTURED_NOTIFICATION_TOOL_NAMES,
    DEVICE_TOOL_READ_ONLY_NAMES,
    routine_tool_schemas,
)


class _DummyEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _ScriptedRouter:
    def __init__(self, steps: list[list[LLMToolCall] | str] | None = None) -> None:
        self._steps = list(steps or [])
        self.tool_names_seen: list[str] = []
        self.tool_results: list[str] = []

    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        user_content = str(messages[-1].get("content", "")) if messages else ""
        if "item_index" in user_content:
            bracket = user_content.find("[")
            if bracket != -1:
                raw_items = json.loads(user_content[bracket:])
                return json.dumps(
                    {
                        "items": [
                            {
                                "item_index": item["item_index"],
                                "factual_summary": str(item.get("raw_text", "")),
                                "category": "other",
                                "urgency": "normal",
                                "action_needed": False,
                                "injection_suspected": False,
                                "safe_quote": None,
                            }
                            for item in raw_items
                        ]
                    }
                )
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
        if not self.tool_names_seen:
            self.tool_names_seen = [str(t.get("function", {}).get("name", "")) for t in tools]
        if messages and messages[-1].get("role") == "tool":
            # Capture all trailing tool results from the preceding turn
            trailing: list[str] = []
            for msg in reversed(messages):
                if msg.get("role") != "tool":
                    break
                trailing.append(str(msg.get("content", "")))
            self.tool_results.extend(reversed(trailing))
        if not self._steps:
            yield LLMTextDelta(delta='{"outcome":"nothing"}')
            yield LLMStepMetadata(model_id="test-model")
            return
        step = self._steps.pop(0)
        if isinstance(step, str):
            yield LLMTextDelta(delta=step)
        else:
            for call in step:
                yield call
        yield LLMStepMetadata(model_id="test-model")


def test_routine_definition_android_capabilities_and_context_validation() -> None:
    # Defaults: least privilege
    default_def = RoutineDefinition(
        name="Hourly sweep",
        brief="Check status.",
        interval_minutes=60,
    )
    assert default_def.allowed_android_capabilities == []
    assert default_def.allow_memory_context is False
    assert default_def.device_id is None

    # Deduplication and blank device_id normalization
    configured = RoutineDefinition(
        name="Phone sweep",
        brief="Check notifications and location.",
        interval_minutes=60,
        allowed_android_capabilities=["notifications", "location", "notifications"],
        allow_memory_context=True,
        device_id="   ",
    )
    assert configured.allowed_android_capabilities == ["notifications", "location"]
    assert configured.allow_memory_context is True
    assert configured.device_id is None

    pinned = RoutineDefinition(
        name="Pinned sweep",
        brief="Check SMS.",
        interval_minutes=60,
        allowed_android_capabilities=["sms"],
        device_id="  dev_pixel_1  ",
    )
    assert pinned.device_id == "dev_pixel_1"

    # Reject unknown capabilities
    with pytest.raises(ValidationError):
        RoutineDefinition(
            name="Bad cap",
            brief="Check bogus.",
            interval_minutes=60,
            allowed_android_capabilities=["bogus_cap"],  # type: ignore[list-item]
        )


@pytest.mark.asyncio
async def test_routine_migration_defaults_and_service_persistence(tmp_path: Path) -> None:
    home = tmp_path / "home"
    deps = HostNodeDeps(
        llm_router=_ScriptedRouter(),
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env={"PURRCY_HOME": str(home)},
    )
    app = create_app(deps=deps)
    async with LifespanManager(app):
        db = app.state.db
        routines = app.state.routines

        # Simulate a legacy row inserted before the new fields existed in definition JSON.
        legacy_def = json.dumps(
            {
                "name": "Legacy check",
                "brief": "Check logs.",
                "timezone": "UTC",
                "interval_minutes": 60,
                "report_mode": "attention",
            }
        )
        await db.connection.execute(
            "INSERT INTO routines (id, definition, next_run_at) VALUES (?, ?, ?)",
            ("routine_legacy", legacy_def, datetime.now(UTC).isoformat()),
        )
        await db.connection.commit()

        # Verify SQLite columns exist with expected defaults.
        cursor = await db.connection.execute(
            "SELECT allowed_android_capabilities_json, allow_memory_context, device_id "
            "FROM routines WHERE id = ?",
            ("routine_legacy",),
        )
        row = await cursor.fetchone()
        await cursor.close()
        assert row is not None
        assert row["allowed_android_capabilities_json"] == "[]"
        assert row["allow_memory_context"] == 0
        assert row["device_id"] is None

        legacy_snap = await routines.get("routine_legacy")
        assert legacy_snap.allowed_android_capabilities == []
        assert legacy_snap.allow_memory_context is False
        assert legacy_snap.device_id is None

        # Create a routine with the new fields and verify round-trip + DB columns.
        created = await routines.create(
            RoutineDefinition(
                name="Morning sweep",
                brief="Check notifications and calendar.",
                interval_minutes=60,
                allowed_android_capabilities=["notifications", "calendar"],
                allow_memory_context=True,
                device_id="dev_pixel",
            )
        )
        assert created.allowed_android_capabilities == ["notifications", "calendar"]
        assert created.allow_memory_context is True
        assert created.device_id == "dev_pixel"

        cursor = await db.connection.execute(
            "SELECT allowed_android_capabilities_json, allow_memory_context, device_id "
            "FROM routines WHERE id = ?",
            (created.id,),
        )
        created_row = await cursor.fetchone()
        await cursor.close()
        assert created_row is not None
        assert json.loads(created_row["allowed_android_capabilities_json"]) == [
            "notifications",
            "calendar",
        ]
        assert created_row["allow_memory_context"] == 1
        assert created_row["device_id"] == "dev_pixel"

        # Seed carry_over, then update allowed_android_capabilities and verify carry_over resets.
        await db.connection.execute(
            "UPDATE routines SET carry_over = ? WHERE id = ?",
            ("previous note", created.id),
        )
        await db.connection.commit()

        updated = await routines.update(
            created.id,
            RoutineDefinition(
                name="Morning sweep",
                brief="Check notifications and calendar.",
                interval_minutes=60,
                allowed_android_capabilities=["notifications"],
                allow_memory_context=False,
                device_id=None,
            ),
        )
        assert updated.allowed_android_capabilities == ["notifications"]
        assert updated.allow_memory_context is False
        assert updated.device_id is None

        cursor = await db.connection.execute(
            "SELECT carry_over, allowed_android_capabilities_json, allow_memory_context, device_id "
            "FROM routines WHERE id = ?",
            (created.id,),
        )
        updated_row = await cursor.fetchone()
        await cursor.close()
        assert updated_row is not None
        assert updated_row["carry_over"] == ""
        assert json.loads(updated_row["allowed_android_capabilities_json"]) == ["notifications"]
        assert updated_row["allow_memory_context"] == 0
        assert updated_row["device_id"] is None


async def _pair_android_device(app: Any, name: str = "Pixel") -> str:
    pairing = app.state.auth.create_pairing_code()
    token = await app.state.auth.pair_device(pairing.code, name, platform="android")
    await app.state.tool_runner.refresh_android_paired_status()
    return str(token.device_id)


@pytest.mark.asyncio
async def test_routine_android_capability_least_privilege_scoping(tmp_path: Path) -> None:
    router = _ScriptedRouter(
        [
            [
                LLMToolCall(
                    call_id="c_notif",
                    name="captured_notifications_list",
                    arguments=json.dumps({}),
                ),
                LLMToolCall(
                    call_id="c_loc",
                    name="android_get_location",
                    arguments=json.dumps({}),
                ),
            ],
            '{"outcome":"nothing"}',
        ]
    )
    home = tmp_path / "home"
    deps = HostNodeDeps(
        llm_router=router,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env={"PURRCY_HOME": str(home)},
    )
    app = create_app(deps=deps)
    async with LifespanManager(app):
        await _pair_android_device(app, "Pixel 9")
        runner = app.state.tool_runner

        # Default (no capabilities): no Android read tools or captured notifications exposed/allowed
        empty_schemas = {
            s["function"]["name"]
            for s in runner.get_routine_tool_schemas(allowed_android_capabilities=())
        }
        assert not (empty_schemas & CAPTURED_NOTIFICATION_TOOL_NAMES)
        assert not (empty_schemas & DEVICE_TOOL_READ_ONLY_NAMES)

        for tool_name in (*CAPTURED_NOTIFICATION_TOOL_NAMES, *DEVICE_TOOL_READ_ONLY_NAMES):
            allowed, err = runner.routine_tool_allowed(
                tool_name,
                {},
                allowed_commands=(),
                allowed_mcp_servers=(),
                web_tainted=False,
                allowed_android_capabilities=(),
            )
            assert not allowed, f"{tool_name} should be denied when no capabilities granted"
            assert err is not None

        # Selective grant: notifications + location only
        scoped_caps = ("notifications", "location")
        scoped_schemas = {
            s["function"]["name"]
            for s in runner.get_routine_tool_schemas(allowed_android_capabilities=scoped_caps)
        }
        assert "captured_notifications_list" in scoped_schemas
        assert "captured_notifications_search" in scoped_schemas
        assert "android_get_location" in scoped_schemas
        for denied_tool in (
            "android_device_status",
            "android_read_calendar",
            "android_read_contacts",
            "android_read_sms",
            "android_read_call_log",
        ):
            assert denied_tool not in scoped_schemas
            allowed, err = runner.routine_tool_allowed(
                denied_tool,
                {},
                allowed_commands=(),
                allowed_mcp_servers=(),
                web_tainted=False,
                allowed_android_capabilities=scoped_caps,
            )
            assert not allowed
            assert err is not None

        for allowed_tool in (
            "captured_notifications_list",
            "captured_notifications_search",
            "android_get_location",
        ):
            allowed, err = runner.routine_tool_allowed(
                allowed_tool,
                {},
                allowed_commands=(),
                allowed_mcp_servers=(),
                web_tainted=False,
                allowed_android_capabilities=scoped_caps,
            )
            assert allowed, f"{allowed_tool} should be allowed: {err}"

        # End-to-end Routine run with only ["notifications"]:
        # notifications succeeds, location denied
        routine = await app.state.routines.create(
            RoutineDefinition(
                name="Notif-only sweep",
                brief="Check notifications.",
                interval_minutes=60,
                allowed_android_capabilities=["notifications"],
            )
        )
        await app.state.routines.run_now(routine.id)
        run_task = app.state.routines._runs.get(routine.id)
        if run_task is not None:
            await run_task

        assert "captured_notifications_list" in router.tool_names_seen
        assert "captured_notifications_search" in router.tool_names_seen
        assert "android_get_location" not in router.tool_names_seen
        assert any("not available" in res.lower() for res in router.tool_results)


class _FakeDeviceSocket:
    def __init__(self, dispatcher: Any, device_id: str, battery: int) -> None:
        self.dispatcher = dispatcher
        self.device_id = device_id
        self.battery = battery
        self.dispatched_calls: list[dict[str, Any]] = []

    async def send_json(self, payload: dict[str, Any]) -> None:
        if payload.get("type") == "device_tool.call":
            self.dispatched_calls.append(payload)
            self.dispatcher.handle_result(
                self.device_id,
                DeviceToolResultEvent(
                    type="device_tool.result",
                    call_id=payload["call_id"],
                    ok=True,
                    result={"battery_percent": self.battery, "device": self.device_id},
                ),
            )


@pytest.mark.asyncio
async def test_routine_device_id_pinning_for_device_tools_and_notifications(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    router = _ScriptedRouter()
    deps = HostNodeDeps(
        llm_router=router,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env={"PURRCY_HOME": str(home)},
    )
    app = create_app(deps=deps)
    async with LifespanManager(app):
        pixel_id = await _pair_android_device(app, "Pixel 9")
        tablet_id = await _pair_android_device(app, "Galaxy Tab")

        dispatcher = app.state.device_tool_dispatcher
        pixel_ws = _FakeDeviceSocket(dispatcher, pixel_id, battery=88)
        tablet_ws = _FakeDeviceSocket(dispatcher, tablet_id, battery=42)
        app.state.ws_manager.register(
            pixel_id,
            pixel_ws,
            client_role="device_service",
            capabilities=["native_notifications", "device_tools"],
        )
        app.state.ws_manager.register(
            tablet_id,
            tablet_ws,
            client_role="device_service",
            capabilities=["native_notifications", "device_tools"],
        )

        now_iso = datetime.now(UTC).isoformat()
        await app.state.captured_notifications.ingest_batch(
            pixel_id,
            [
                CapturedNotificationIngestItem(
                    package_name="com.example.chat",
                    app_label="Chat",
                    title="Alice",
                    text="Pixel alert only",
                    posted_at=now_iso,
                    notification_key="k_pixel",
                )
            ],
        )
        await app.state.captured_notifications.ingest_batch(
            tablet_id,
            [
                CapturedNotificationIngestItem(
                    package_name="com.example.chat",
                    app_label="Chat",
                    title="Bob",
                    text="Tablet alert only",
                    posted_at=now_iso,
                    notification_key="k_tablet",
                )
            ],
        )

        # Configure scripted steps now that we know tablet_id
        router._steps = [  # pyright: ignore[reportPrivateUsage]
            [
                LLMToolCall(
                    call_id="c_status_auto",
                    name="android_device_status",
                    arguments=json.dumps({}),
                ),
                LLMToolCall(
                    call_id="c_status_wrong",
                    name="android_device_status",
                    arguments=json.dumps({"device_id": tablet_id}),
                ),
                LLMToolCall(
                    call_id="c_notif_pinned",
                    name="captured_notifications_list",
                    arguments=json.dumps({}),
                ),
            ],
            '{"outcome":"nothing"}',
        ]

        routine = await app.state.routines.create(
            RoutineDefinition(
                name="Pinned Pixel check",
                brief="Check Pixel status and notifications.",
                interval_minutes=60,
                allowed_android_capabilities=["device_status", "notifications"],
                device_id=pixel_id,
            )
        )
        await app.state.routines.run_now(routine.id)
        run_task = app.state.routines._runs.get(routine.id)
        if run_task is not None:
            await run_task

        # Pixel received the device_status call; Tablet received nothing.
        assert len(pixel_ws.dispatched_calls) == 1
        assert len(tablet_ws.dispatched_calls) == 0

        # Tool results:
        # 1) android_device_status({}) succeeded with pixel battery 88
        assert "88" in router.tool_results[0]
        # 2) android_device_status({"device_id": tablet_id}) was rejected due to pin mismatch
        assert "pinned" in router.tool_results[1].lower()
        # 3) captured_notifications_list({}) returned Pixel alert and NOT Tablet alert
        assert "Pixel alert only" in router.tool_results[2]
        assert "Tablet alert only" not in router.tool_results[2]


@pytest.mark.asyncio
async def test_prepare_routine_change_previews_all_seven_trigger_types(tmp_path: Path) -> None:
    home = tmp_path / "home"
    deps = HostNodeDeps(
        llm_router=_ScriptedRouter(),
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env={"PURRCY_HOME": str(home)},
    )
    app = create_app(deps=deps)
    async with LifespanManager(app):
        turns = app.state.turns
        routines = app.state.routines

        trigger_cases: list[tuple[str, dict[str, Any], str | None]] = [
            ("cron", {"cron": "0 9 * * *"}, None),
            ("interval_minutes", {"interval_minutes": 60}, None),
            (
                "notification_trigger",
                {"notification_trigger": {"package_name": "com.whatsapp"}},
                "notification",
            ),
            (
                "sms_trigger",
                {"sms_trigger": {"sender_regex": "Bank"}},
                "sms",
            ),
            (
                "missed_call_trigger",
                {"missed_call_trigger": {"number_regex": "555"}},
                "missed call",
            ),
            (
                "context_signal_trigger",
                {
                    "context_signal_trigger": {
                        "signal_type": "entered_place",
                        "target": "Home",
                    }
                },
                "context signal",
            ),
            (
                "watched_folder_trigger",
                {"watched_folder_trigger": {"path": str(tmp_path)}},
                "watched folder",
            ),
        ]

        for label, trigger_kwargs, expected_substring in trigger_cases:
            definition_payload = {
                "name": f"Test {label}",
                "brief": f"Handle {label}.",
                "timezone": "UTC",
                "allowed_android_capabilities": ["notifications", "location"],
                "allow_memory_context": True,
                "device_id": "dev_pixel",
                **trigger_kwargs,
            }
            change = await turns._prepare_routine_change(
                "routine_create",
                {"definition": definition_payload},
                routines,
            )
            detail = json.loads(change.preview.detail)
            assert detail["proposed_settings"]["allowed_android_capabilities"] == [
                "notifications",
                "location",
            ]
            assert detail["proposed_settings"]["allow_memory_context"] is True
            assert detail["proposed_settings"]["device_id"] == "dev_pixel"
            preview_text = detail["next_run_preview"]
            assert isinstance(preview_text, str) and preview_text
            if expected_substring is not None:
                assert expected_substring in preview_text.lower()

        # Paused event-triggered routine edit should preview "None (paused)"
        created = await routines.create(
            RoutineDefinition(
                name="Arrival check",
                brief="Check home arrival.",
                context_signal_trigger=ContextSignalTrigger(
                    signal_type="entered_place", target="Home"
                ),
            )
        )
        await routines.set_enabled(created.id, False)
        edit_change = await turns._prepare_routine_change(
            "routine_edit",
            {
                "routine_id": created.id,
                "definition": {
                    "name": "Arrival check",
                    "brief": "Updated arrival check.",
                    "timezone": "UTC",
                    "context_signal_trigger": {"signal_type": "entered_place", "target": "Home"},
                },
            },
            routines,
        )
        edit_detail = json.loads(edit_change.preview.detail)
        assert edit_detail["next_run_preview"] == "None (paused)"


def test_routine_create_and_edit_descriptions_cover_all_triggers_and_capabilities() -> None:
    schemas = {
        s["function"]["name"]: s["function"]["description"]
        for s in routine_tool_schemas(RoutineDefinition.model_json_schema())
    }
    create_desc = schemas["routine_create"]
    edit_desc = schemas["routine_edit"]

    all_triggers = (
        "cron",
        "interval_minutes",
        "notification_trigger",
        "sms_trigger",
        "missed_call_trigger",
        "context_signal_trigger",
        "watched_folder_trigger",
    )
    for trigger in all_triggers:
        assert trigger in create_desc, f"routine_create missing {trigger}"
        assert trigger in edit_desc, f"routine_edit missing {trigger}"

    for keyword in (
        "carry_over",
        "reminder_list",
        "allow_reminders",
        "allow_alarm_reminders",
        "allowed_android_capabilities",
        "allow_memory_context",
        "device_id",
        "allowed_reply_rules",
        "allow_emergency_ring",
    ):
        assert keyword in create_desc, f"routine_create missing {keyword}"
