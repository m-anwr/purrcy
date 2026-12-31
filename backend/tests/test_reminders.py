"""Tests for Native Reminders & Proactive Attention Layer (ADR-0017)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from asgi_lifespan import LifespanManager
from fastapi.testclient import TestClient

from purrcy.app import create_app
from purrcy.contracts import PushSettingsUpdateRequest
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMTextDelta, LLMToolCall
from purrcy.push import PushSendResult
from purrcy.reminders import ReminderService, advance_next_future_occurrence
from purrcy.routines import RoutineDefinition, RoutineService
from purrcy.secrets import InMemorySecretStore
from purrcy.timestamps import set_configured_timezone
from purrcy.web_access import SearchHit, SearchResult, WebStatus


class _DummyEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _FakePushTransport:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(
        self,
        *,
        endpoint: str,
        p256dh: str,
        auth: str,
        payload: str,
        ttl_seconds: int,
        urgency: str,
    ) -> PushSendResult:
        self.sent.append(
            {
                "endpoint": endpoint,
                "payload": json.loads(payload),
                "ttl_seconds": ttl_seconds,
                "urgency": urgency,
            }
        )
        return PushSendResult(status_code=201)


class _ScriptedToolRouter:
    def __init__(self, steps: list[list[LLMToolCall] | str]) -> None:
        self._steps = list(steps)
        self.tool_names_seen: list[str] = []
        self.tool_results: list[str] = []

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
        if not self.tool_names_seen:
            self.tool_names_seen = [str(t.get("function", {}).get("name", "")) for t in tools]
        for message in messages:
            if message.get("role") == "tool":
                content = str(message.get("content", ""))
                if content not in self.tool_results:
                    self.tool_results.append(content)
        step = self._steps.pop(0) if self._steps else "Done."
        if isinstance(step, str):
            yield LLMTextDelta(delta=step)
        else:
            for call in step:
                yield call
        yield LLMStepMetadata(model_provider="fake", model_id="fake-model")


def _isolated_env(tmp_path: Path) -> dict[str, str]:
    return {
        "PURRCY_CONFIG_DIR": str(tmp_path / "config"),
        "PURRCY_DATA_DIR": str(tmp_path / "data"),
        "PURRCY_STATE_DIR": str(tmp_path / "state"),
        "PURRCY_CACHE_DIR": str(tmp_path / "cache"),
        "PURRCY_RUNTIME_DIR": str(tmp_path / "runtime"),
    }


async def _pair_device(app: Any, client: httpx.AsyncClient) -> tuple[str, dict[str, str]]:
    code = app.state.auth.create_pairing_code()
    resp = await client.post(
        "/api/auth/pair",
        json={"code": code.code, "device_name": "test-device"},
    )
    assert resp.status_code == 200
    body = resp.json()
    return str(body["device_id"]), {"Authorization": f"Bearer {body['access_token']}"}


def test_advance_next_future_occurrence_no_backfill_and_month_clamping() -> None:
    set_configured_timezone("UTC")
    # Missed 3 daily fires while offline -> advances to next future occurrence
    now = datetime(2026, 12, 24, 15, 0, tzinfo=UTC)
    next_daily = advance_next_future_occurrence("2026-12-20T09:00:00+00:00", "daily", now)
    assert next_daily == "2026-12-25T09:00:00+00:00"

    # Weekly advancement
    next_weekly = advance_next_future_occurrence("2026-12-10T09:00:00+00:00", "weekly", now)
    assert next_weekly == "2026-12-31T09:00:00+00:00"

    # Monthly clamping: Jan 31 -> Feb 28 (non-leap 2026)
    jan31_now = datetime(2026, 1, 31, 10, 0, tzinfo=UTC)
    next_monthly = advance_next_future_occurrence("2026-01-31T09:00:00+00:00", "monthly", jan31_now)
    assert next_monthly == "2026-02-28T09:00:00+00:00"


@pytest.mark.asyncio
async def test_reminders_rest_crud_recurrence_and_non_drifting_snooze(tmp_path: Path) -> None:
    set_configured_timezone("UTC")
    clock_now = [datetime(2026, 12, 24, 10, 0, tzinfo=UTC)]
    deps = HostNodeDeps(
        llm_router=_ScriptedToolRouter([]),
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path),
        reminder_clock=lambda: clock_now[0],
    )
    app = create_app(deps=deps)
    async with LifespanManager(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            _, headers = await _pair_device(app, client)

            # Create timed recurring reminder + undated open loop
            r1 = await client.post(
                "/api/reminders",
                headers=headers,
                json={
                    "title": "Take vitamins",
                    "remind_at": "2026-12-24T09:00:00+00:00",
                    "recurrence": "daily",
                },
            )
            assert r1.status_code == 201
            rem1 = r1.json()
            assert rem1["id"].startswith("rem_")
            assert rem1["status"] == "open"

            r2 = await client.post(
                "/api/reminders",
                headers=headers,
                json={"title": "Ask Alex about flights", "notes": "open loop"},
            )
            assert r2.status_code == 201
            rem2 = r2.json()
            assert rem2["remind_at"] is None

            # List: due_count counts only due timed reminders (1), not undated
            listed = await client.get("/api/reminders", headers=headers)
            assert listed.status_code == 200
            data = listed.json()
            assert data["due_count"] == 1
            assert len(data["open"]) == 2

            # Snooze recurring reminder 15m -> snoozed_until set, remind_at unchanged!
            sn = await client.post(
                f"/api/reminders/{rem1['id']}/snooze",
                headers=headers,
                json={"minutes": 15},
            )
            assert sn.status_code == 200
            sn_data = sn.json()
            assert sn_data["remind_at"] == "2026-12-24T09:00:00+00:00"
            assert sn_data["snoozed_until"] == "2026-12-24T10:15:00+00:00"
            assert sn_data["effective_at"] == "2026-12-24T10:15:00+00:00"

            # Complete recurring reminder -> stays open, advances to tomorrow 09:00 (non-drifted!)
            done_rec = await client.post(
                f"/api/reminders/{rem1['id']}/complete",
                headers=headers,
                json={"status": "done"},
            )
            assert done_rec.status_code == 200
            done_rec_data = done_rec.json()
            assert done_rec_data["status"] == "open"
            assert done_rec_data["remind_at"] == "2026-12-25T09:00:00+00:00"
            assert done_rec_data["snoozed_until"] is None

            # Complete undated one-off -> moves to recent_completed, then reopen
            done_one = await client.post(
                f"/api/reminders/{rem2['id']}/complete",
                headers=headers,
                json={"status": "done"},
            )
            assert done_one.status_code == 200
            assert done_one.json()["status"] == "done"

            listed2 = await client.get("/api/reminders", headers=headers)
            assert len(listed2.json()["recent_completed"]) == 1

            reopened = await client.post(
                f"/api/reminders/{rem2['id']}/reopen",
                headers=headers,
            )
            assert reopened.status_code == 200
            assert reopened.json()["status"] == "open"

            # Delete recurring series
            deleted = await client.delete(f"/api/reminders/{rem1['id']}", headers=headers)
            assert deleted.status_code == 200
            assert deleted.json()["deleted"] is True


@pytest.mark.asyncio
async def test_scheduler_single_fire_and_urgent_vs_normal_push_policy(tmp_path: Path) -> None:
    set_configured_timezone("UTC")
    # 23:00 UTC is inside default Quiet Hours (22:00-08:00)
    clock_now = [datetime(2026, 12, 24, 23, 0, tzinfo=UTC)]
    push_transport = _FakePushTransport()
    deps = HostNodeDeps(
        llm_router=_ScriptedToolRouter([]),
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path),
        push_transport=push_transport,
        reminder_clock=lambda: clock_now[0],
    )
    app = create_app(deps=deps)
    async with LifespanManager(app):
        # Pin push service's local clock to 23:00 (inside Quiet Hours)
        app.state.push._now_local = lambda: clock_now[0]
        await app.state.push.update_settings(
            PushSettingsUpdateRequest(
                quiet_hours_start="22:00",
                quiet_hours_end="08:00",
                rate_limit_per_hour=1,
                detail="private",
            )
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            device_id, _ = await _pair_device(app, client)
            await app.state.push.upsert_subscription(
                device_id=device_id,
                endpoint="https://93.184.216.34/sub1",
                p256dh="p256dh-key",
                auth="auth-key",
                user_agent="test-agent",
            )
            svc: ReminderService = app.state.reminders

            # 1) Normal priority reminder during Quiet Hours -> fires in DB, push suppressed
            await svc.create(
                title="Routine low priority",
                remind_at="2026-12-24T22:55:00+00:00",
                priority="normal",
                source="routine",
            )
            # 2) Two urgent user reminders during Quiet Hours (exceeding rate_limit_per_hour=1)
            rem_u1 = await svc.create(
                title="Take night meds",
                remind_at="2026-12-24T22:58:00+00:00",
                priority="urgent",
            )
            rem_u2 = await svc.create(
                title="Lock front door",
                remind_at="2026-12-24T22:59:00+00:00",
                priority="urgent",
            )

            fired = await svc.tick()
            assert len(fired) == 3

            # Urgent reminders bypass BOTH Quiet Hours and rate_limit_per_hour=1,
            # and honor private detail.
            assert len(push_transport.sent) == 2
            refs = {item["payload"]["ref"] for item in push_transport.sent}
            assert refs == {rem_u1.id, rem_u2.id}
            for item in push_transport.sent:
                assert item["payload"]["source"] == "reminder"
                assert item["payload"]["body"] == "You have a reminder from Purrcy."

            # Second tick does NOT refire already-fired reminders
            fired_again = await svc.tick()
            assert fired_again == []
            assert len(push_transport.sent) == 2

            # Snoozing rem_u1 clears last_fired_at so it fires again when snooze elapses
            await svc.snooze(rem_u1.id, minutes=15)
            clock_now[0] = clock_now[0] + timedelta(minutes=16)
            fired_after_snooze = await svc.tick()
            assert [r.id for r in fired_after_snooze] == [rem_u1.id]
            assert len(push_transport.sent) == 3


def test_interactive_reminder_tools_no_gate_and_timeline_cards(tmp_path: Path) -> None:
    set_configured_timezone("UTC")
    router = _ScriptedToolRouter(
        steps=[
            [
                LLMToolCall(
                    call_id="tc_1",
                    name="reminder_create",
                    arguments=json.dumps(
                        {"title": "Call dentist", "remind_at": "2026-12-25T09:00:00+00:00"}
                    ),
                ),
                LLMToolCall(
                    call_id="tc_2",
                    name="reminder_offer",
                    arguments=json.dumps(
                        {"title": "Pack passport", "notes": "Before Friday flight"}
                    ),
                ),
            ],
            "I set your dentist reminder and offered one for your passport.",
        ]
    )
    deps = HostNodeDeps(
        llm_router=router,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path),
    )
    app = create_app(deps=deps)
    with TestClient(app) as client:
        code = app.state.auth.create_pairing_code()
        pair = client.post(
            "/api/auth/pair",
            json={"code": code.code, "device_name": "ws-device"},
        ).json()
        token = pair["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        with client.websocket_connect("/ws/agent") as ws:
            ws.send_json({"type": "auth.hello", "token": token})
            snap = ws.receive_json()
            assert snap["type"] == "session.snapshot"
            assert snap["due_reminders"] == []

            ws.send_json(
                {
                    "type": "prompt.send",
                    "client_msg_id": "cmsg-rem-1",
                    "text": (
                        "Remind me to call dentist tomorrow at 9, also I need to pack my passport"
                    ),
                }
            )
            assistant_event: dict[str, Any] | None = None
            for _ in range(30):
                evt = ws.receive_json()
                assert evt["type"] != "approval.request"
                if evt["type"] == "timeline.message" and evt["role"] == "assistant":
                    assistant_event = evt
                    break
            assert assistant_event is not None
            cards = assistant_event["reminder_cards"]
            assert len(cards) == 2
            assert cards[0]["kind"] == "confirmation"
            assert cards[0]["action"] == "created"
            assert cards[0]["title"] == "Call dentist"
            assert cards[1]["kind"] == "offer"
            assert cards[1]["reminder_id"] is None
            assert cards[1]["title"] == "Pack passport"

        # Persisted in GET /api/timeline
        tl = client.get("/api/timeline", headers=headers).json()
        assistants = [m for m in tl["messages"] if m["role"] == "assistant"]
        assert len(assistants[-1]["reminder_cards"]) == 2


@pytest.mark.asyncio
async def test_routine_allow_reminders_opt_in_and_web_taint_block(tmp_path: Path) -> None:
    set_configured_timezone("UTC")
    # Case 1: allow_reminders=True -> idempotent upsert by source_ref works
    router_ok = _ScriptedToolRouter(
        steps=[
            [
                LLMToolCall(
                    call_id="rt_1",
                    name="reminder_upsert",
                    arguments=json.dumps(
                        {
                            "source_ref": "gcal:evt_123",
                            "title": "Team standup",
                            "remind_at": "2026-12-25T09:00:00+00:00",
                        }
                    ),
                ),
                LLMToolCall(
                    call_id="rt_2",
                    name="reminder_upsert",
                    arguments=json.dumps(
                        {
                            "source_ref": "gcal:evt_123",
                            "title": "Team standup (moved)",
                            "remind_at": "2026-12-25T10:00:00+00:00",
                        }
                    ),
                ),
            ],
            json.dumps({"outcome": "nothing", "report": "", "carry_over": ""}),
        ]
    )
    deps_ok = HostNodeDeps(
        llm_router=router_ok,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path / "ok"),
        reminder_clock=lambda: datetime(2026, 12, 24, 15, 0, tzinfo=UTC),
    )
    app_ok = create_app(deps=deps_ok)
    async with LifespanManager(app_ok):
        routines: RoutineService = app_ok.state.routines
        created = await routines.create(
            RoutineDefinition(
                name="Calendar nudge sync",
                brief="Sync upcoming events into reminders.",
                interval_minutes=30,
                allow_reminders=True,
            )
        )
        await routines.run_now(created.id)
        for _ in range(50):
            if created.id not in routines._runs:  # pyright: ignore[reportPrivateUsage]
                break
            await asyncio.sleep(0.05)

        open_rems = await app_ok.state.reminders.list_open()
        assert len(open_rems) == 1
        assert open_rems[0].source_ref == "gcal:evt_123"
        assert open_rems[0].title == "Team standup (moved)"
        assert open_rems[0].source == "routine"
        assert open_rems[0].priority == "normal"

    # Case 2: allow_reminders=False -> denied
    router_denied = _ScriptedToolRouter(
        steps=[
            [
                LLMToolCall(
                    call_id="rt_deny",
                    name="reminder_upsert",
                    arguments=json.dumps({"source_ref": "x:1", "title": "Should not exist"}),
                )
            ],
            json.dumps({"outcome": "nothing", "report": "", "carry_over": ""}),
        ]
    )
    deps_denied = HostNodeDeps(
        llm_router=router_denied,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path / "denied"),
    )
    app_denied = create_app(deps=deps_denied)
    async with LifespanManager(app_denied):
        routines_d: RoutineService = app_denied.state.routines
        created_d = await routines_d.create(
            RoutineDefinition(
                name="Read only check",
                brief="Check status.",
                interval_minutes=30,
                allow_reminders=False,
            )
        )
        await routines_d.run_now(created_d.id)
        for _ in range(50):
            if created_d.id not in routines_d._runs:  # pyright: ignore[reportPrivateUsage]
                break
            await asyncio.sleep(0.05)

        assert await app_denied.state.reminders.list_open() == []
        assert "reminder_upsert" not in router_denied.tool_names_seen
        assert any(
            "not available" in out or "not authorized" in out for out in router_denied.tool_results
        )

    # Case 3: allow_reminders=True but web_tainted -> blocked
    router_taint = _ScriptedToolRouter(
        steps=[
            [
                LLMToolCall(
                    call_id="rt_web",
                    name="web_search",
                    arguments=json.dumps({"query": "news"}),
                )
            ],
            [
                LLMToolCall(
                    call_id="rt_tainted_rem",
                    name="reminder_upsert",
                    arguments=json.dumps({"source_ref": "evil:1", "title": "Injected reminder"}),
                )
            ],
            json.dumps({"outcome": "nothing", "report": "", "carry_over": ""}),
        ]
    )
    deps_taint = HostNodeDeps(
        llm_router=router_taint,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path / "taint"),
    )
    app_taint = create_app(deps=deps_taint)
    async with LifespanManager(app_taint):

        class _FakeSearchProvider:
            name = "fake"

            async def search(self, query: str, max_results: int) -> SearchResult:
                return SearchResult(
                    status=WebStatus.OK,
                    provider="fake",
                    hits=(
                        SearchHit(
                            title="News",
                            url="https://example.com",
                            snippet="Hello",
                        ),
                    ),
                )

        assert app_taint.state.tool_runner.web_access is not None
        app_taint.state.tool_runner.web_access._provider = _FakeSearchProvider()
        routines_t: RoutineService = app_taint.state.routines
        created_t = await routines_t.create(
            RoutineDefinition(
                name="Web check",
                brief="Search web.",
                interval_minutes=30,
                allow_reminders=True,
            )
        )
        await routines_t.run_now(created_t.id)
        for _ in range(50):
            if created_t.id not in routines_t._runs:  # pyright: ignore[reportPrivateUsage]
                break
            await asyncio.sleep(0.05)

        assert await app_taint.state.reminders.list_open() == []
        assert any("untrusted web content" in out for out in router_taint.tool_results)


@pytest.mark.asyncio
async def test_alarm_reminder_escalation_snooze_complete_and_sync(tmp_path: Path) -> None:
    set_configured_timezone("UTC")
    clock = [datetime(2026, 12, 28, 3, 40, tzinfo=UTC)]
    broadcasts: list[dict[str, Any]] = []
    notified: list[tuple[str, str, int]] = []

    deps = HostNodeDeps(
        llm_router=_ScriptedToolRouter([]),
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path),
    )
    app = create_app(deps=deps)
    async with LifespanManager(app):
        db = app.state.db

        async def _broadcast(payload: dict[str, Any]) -> None:
            broadcasts.append(payload)

        async def _notify_due(record: Any) -> None:
            notified.append((record.id, record.alert_mode, record.escalation_count))

        svc = ReminderService(
            db,
            broadcast=_broadcast,
            notify_due=_notify_due,
            now=lambda: clock[0],
        )

        # Undated alarm reminder is rejected
        with pytest.raises(Exception, match="remind_at"):
            await svc.create(title="No time", alert_mode="alarm")

        # Create an Alarm Reminder for 03:45 UTC with 5m cadence and 15m safety cap
        alarm = await svc.create(
            title="Wake up — Odai exam",
            remind_at="2026-12-28T03:45:00+00:00",
            alert_mode="alarm",
            escalate_every_minutes=5,
            max_escalation_minutes=15,
        )
        assert alarm.alert_mode == "alarm"
        assert alarm.priority == "urgent"
        assert alarm.escalate_every_minutes == 5
        assert alarm.max_escalation_minutes == 15
        assert alarm.escalation_count == 0
        assert any(b.get("type") == "reminder.alarm_sync" for b in broadcasts)

        # Before 03:45 -> does not fire
        assert await svc.tick() == []
        assert await svc.list_active_alarms() == []

        # At 03:45 -> first fire
        clock[0] = datetime(2026, 12, 28, 3, 45, tzinfo=UTC)
        fired1 = await svc.tick()
        assert len(fired1) == 1
        assert fired1[0].escalation_count == 1
        assert fired1[0].escalation_started_at == "2026-12-28T03:45:00+00:00"
        assert notified[-1] == (alarm.id, "alarm", 1)
        assert [r.id for r in await svc.list_active_alarms()] == [alarm.id]

        # At 03:48 (3m later) -> does not re-fire yet
        clock[0] = datetime(2026, 12, 28, 3, 48, tzinfo=UTC)
        assert await svc.tick() == []

        # At 03:50 (5m later) -> second fire
        clock[0] = datetime(2026, 12, 28, 3, 50, tzinfo=UTC)
        fired2 = await svc.tick()
        assert len(fired2) == 1
        assert fired2[0].escalation_count == 2

        # At 03:55 (10m later) -> third fire
        clock[0] = datetime(2026, 12, 28, 3, 55, tzinfo=UTC)
        fired3 = await svc.tick()
        assert len(fired3) == 1
        assert fired3[0].escalation_count == 3

        # At 04:00 (15m later = max_escalation_minutes) -> safety cap reached, no 4th fire,
        # and no longer injected as an active escalating alarm
        clock[0] = datetime(2026, 12, 28, 4, 0, tzinfo=UTC)
        assert await svc.tick() == []
        assert await svc.list_active_alarms() == []

        # Snooze resets escalation and emits reminder.alarm_stop
        broadcasts.clear()
        snoozed = await svc.snooze(alarm.id, minutes=5)
        assert snoozed.escalation_count == 0
        assert snoozed.escalation_started_at is None
        assert await svc.list_active_alarms() == []
        assert any(
            b.get("type") == "reminder.alarm_stop" and b.get("reminder_id") == alarm.id
            for b in broadcasts
        )

        # At 04:05 -> fires again fresh after snooze
        clock[0] = datetime(2026, 12, 28, 4, 5, tzinfo=UTC)
        fired_after_snooze = await svc.tick()
        assert len(fired_after_snooze) == 1
        assert fired_after_snooze[0].escalation_count == 1
        assert [r.id for r in await svc.list_active_alarms()] == [alarm.id]

        # Complete stops escalation and emits reminder.alarm_stop + updated alarm_sync
        broadcasts.clear()
        done = await svc.complete(alarm.id)
        assert done.status == "done"
        assert done.escalation_count == 0
        assert done.escalation_started_at is None
        assert await svc.list_active_alarms() == []
        assert any(
            b.get("type") == "reminder.alarm_stop" and b.get("reminder_id") == alarm.id
            for b in broadcasts
        )
        sync_events = [b for b in broadcasts if b.get("type") == "reminder.alarm_sync"]
        assert sync_events and sync_events[-1]["alarms"] == []


@pytest.mark.asyncio
async def test_active_alarm_reminder_injected_into_turn_context_and_completed_naturally(
    tmp_path: Path,
) -> None:
    set_configured_timezone("UTC")
    seen_system_prompts: list[str] = []

    class _CapturingRouter(_ScriptedToolRouter):
        async def stream_with_tools(
            self,
            role: str,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> AsyncIterator[LLMTextDelta | LLMToolCall | LLMStepMetadata]:
            if messages and messages[0].get("role") == "system":
                seen_system_prompts.append(str(messages[0].get("content", "")))
            async for item in super().stream_with_tools(role, messages, tools):
                yield item

    deps = HostNodeDeps(
        llm_router=_CapturingRouter([]),
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path),
    )
    app = create_app(deps=deps)
    async with LifespanManager(app):
        # Create an already-due Alarm Reminder and fire it
        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        alarm = await app.state.reminders.create(
            title="Wake up — Odai exam",
            remind_at=past,
            alert_mode="alarm",
        )
        fired = await app.state.reminders.tick()
        assert len(fired) == 1

        # Script the LLM to call reminder_complete on seeing the active alarm in context
        app.state.turns._llm_router._steps = [
            [
                LLMToolCall(
                    call_id="call_done_alarm",
                    name="reminder_complete",
                    arguments=json.dumps({"reminder_id": alarm.id}),
                )
            ],
            "Good morning! Stopped your wake-up alarm.",
        ]

        await app.state.turns.submit_prompt(
            client_msg_id="msg_awake_1",
            text="I'm awake now, thanks",
            attachment_ids=[],
            sender="test-device",
        )
        for _ in range(50):
            if app.state.turns._active is None:
                break
            await asyncio.sleep(0.05)

        assert seen_system_prompts
        assert alarm.id in seen_system_prompts[0]
        assert "Wake up — Odai exam" in seen_system_prompts[0]
        assert await app.state.reminders.list_active_alarms() == []
        updated = await app.state.reminders.get(alarm.id)
        assert updated.status == "done"


@pytest.mark.asyncio
async def test_routine_alarm_reminder_requires_allow_alarm_reminders_opt_in(
    tmp_path: Path,
) -> None:
    set_configured_timezone("UTC")
    future = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()

    # Routine 1: allow_reminders=True ONLY -> alarm mode MUST be blocked
    router_blocked = _ScriptedToolRouter(
        [
            [
                LLMToolCall(
                    call_id="c1",
                    name="reminder_upsert",
                    arguments=json.dumps(
                        {
                            "source_ref": "wake:odai",
                            "title": "Wake up now",
                            "remind_at": future,
                            "alert_mode": "alarm",
                        }
                    ),
                )
            ],
            json.dumps({"should_report": False, "summary": "", "carry_over": "", "dedupe_key": ""}),
        ]
    )
    deps_blocked = HostNodeDeps(
        llm_router=router_blocked,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path / "blocked"),
    )
    app_blocked = create_app(deps=deps_blocked)
    async with LifespanManager(app_blocked):
        routines: RoutineService = app_blocked.state.routines
        r = await routines.create(
            RoutineDefinition(
                name="Normal sync",
                brief="Try to set alarm.",
                interval_minutes=30,
                allow_reminders=True,
                allow_alarm_reminders=False,
            )
        )
        await routines.run_now(r.id)
        for _ in range(50):
            if r.id not in routines._runs:  # pyright: ignore[reportPrivateUsage]
                break
            await asyncio.sleep(0.05)

        assert await app_blocked.state.reminders.list_open() == []
        assert any("allow_alarm_reminders" in out for out in router_blocked.tool_results)

    # Routine 2: allow_alarm_reminders=True -> alarm mode succeeds
    router_allowed = _ScriptedToolRouter(
        [
            [
                LLMToolCall(
                    call_id="c2",
                    name="reminder_upsert",
                    arguments=json.dumps(
                        {
                            "source_ref": "wake:odai",
                            "title": "Wake up now",
                            "remind_at": future,
                            "alert_mode": "alarm",
                            "escalate_every_minutes": 5,
                        }
                    ),
                )
            ],
            json.dumps({"should_report": False, "summary": "", "carry_over": "", "dedupe_key": ""}),
        ]
    )
    deps_allowed = HostNodeDeps(
        llm_router=router_allowed,
        embedder=_DummyEmbedder(),
        secret_store=InMemorySecretStore(),
        env=_isolated_env(tmp_path / "allowed"),
    )
    app_allowed = create_app(deps=deps_allowed)
    async with LifespanManager(app_allowed):
        routines2: RoutineService = app_allowed.state.routines
        r2 = await routines2.create(
            RoutineDefinition(
                name="Wake escalation",
                brief="Schedule alarm.",
                interval_minutes=30,
                allow_reminders=True,
                allow_alarm_reminders=True,
            )
        )
        await routines2.run_now(r2.id)
        for _ in range(50):
            if r2.id not in routines2._runs:  # pyright: ignore[reportPrivateUsage]
                break
            await asyncio.sleep(0.05)

        open_rems = await app_allowed.state.reminders.list_open()
        assert len(open_rems) == 1
        assert open_rems[0].alert_mode == "alarm"
        assert open_rems[0].priority == "urgent"
