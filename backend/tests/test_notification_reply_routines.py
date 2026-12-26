"""Tests for Routine scoped notification replies, cooldowns, taint isolation, and audit reports."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from asgi_lifespan import LifespanManager
from pydantic import ValidationError

from purrcy.app import create_app
from purrcy.contracts import CapturedNotificationIngestItem, DeviceToolResultEvent
from purrcy.deps import HostNodeDeps
from purrcy.llm import LLMStepMetadata, LLMTextDelta, LLMToolCall
from purrcy.routines import NotificationTrigger, RoutineDefinition, RoutineReplyRule
from purrcy.secrets import InMemorySecretStore


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


class _FakeTunnelProvider:
    public_url: str | None = "https://purrcy.example.com"

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def ready(self) -> bool:
        return True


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


class _AutoReplyDeviceSocket:
    """Mock Android device socket that automatically acknowledges android_reply_notification."""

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
                    result={"sent": True},
                ),
            )

    async def close(self, code: int = 1000, reason: str = "") -> None:
        pass


def _deps(home: Path, router: Any) -> HostNodeDeps:
    return HostNodeDeps(
        llm_router=router,
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=_FakeTunnelProvider(),
        env={"PURRCY_HOME": str(home)},
    )


async def _pair_android(app: Any, name: str = "Pixel 9") -> str:
    pairing = app.state.auth.create_pairing_code()
    tokens = await app.state.auth.pair_device(pairing.code, name, platform="android")
    return tokens.device_id


class TestRoutineReplyRulesValidationAndGate:
    def test_reply_rule_validates_regex(self) -> None:
        rule = RoutineReplyRule(package_name="com.whatsapp", title_regex=r"^alice\b")
        assert rule.matches("com.whatsapp", "Alice Smith") is True
        assert rule.matches("com.whatsapp", "Bob") is False
        assert rule.matches("org.telegram.messenger", "Alice") is False

        with pytest.raises(ValidationError):
            RoutineReplyRule(package_name="com.whatsapp", title_regex="[invalid(")

        defn = RoutineDefinition(
            name="WhatsApp triage",
            brief="Check messages",
            interval_minutes=30,
            allowed_reply_rules=[rule],
            reply_cooldown_seconds=600,
            max_replies_per_run=2,
        )
        assert len(defn.allowed_reply_rules) == 1
        assert defn.reply_cooldown_seconds == 600
        assert defn.max_replies_per_run == 2

    async def test_taint_isolation_allows_scoped_reply_while_blocking_other_tools(
        self, tmp_path: Path
    ) -> None:
        app = create_app(deps=_deps(tmp_path / "home", _ScriptedRouter([])))
        async with LifespanManager(app):
            runner = app.state.tool_runner
            await _pair_android(app)
            await runner.refresh_android_paired_status()

            # Without allow_notification_reply, schema is NOT exposed and call is denied
            schemas_without = {
                s["function"]["name"] for s in runner.get_routine_tool_schemas()
            }
            assert "android_reply_notification" not in schemas_without
            ok_no, _ = runner.routine_tool_allowed(
                "android_reply_notification",
                {"notification_id": "n1", "reply_text": "Hi"},
                allowed_commands=(),
                allowed_mcp_servers=(),
                web_tainted=True,
                allow_notification_reply=False,
            )
            assert ok_no is False

            # With allow_notification_reply=True, schema IS exposed and allowed even when tainted
            schemas_with = {
                s["function"]["name"]
                for s in runner.get_routine_tool_schemas(allow_notification_reply=True)
            }
            assert "android_reply_notification" in schemas_with
            ok_yes, err = runner.routine_tool_allowed(
                "android_reply_notification",
                {"notification_id": "n1", "reply_text": "Hi"},
                allowed_commands=(),
                allowed_mcp_servers=(),
                web_tainted=True,
                allow_notification_reply=True,
            )
            assert ok_yes is True
            assert err is None

            # Tainted local tools remain strictly blocked
            for blocked_tool, blocked_args in (
                ("file_read", {"path": "notes.txt"}),
                ("shell_run", {"command": "ls"}),
                ("reminder_upsert", {"title": "Ping"}),
            ):
                allowed, _ = runner.routine_tool_allowed(
                    blocked_tool,
                    blocked_args,
                    allowed_commands=("ls",),
                    allowed_mcp_servers=(),
                    web_tainted=True,
                    allow_reminders=True,
                    allow_notification_reply=True,
                )
                assert allowed is False


class TestRoutineScopedAutoReplyAndAudit:
    async def test_scheduled_routine_enforces_scope_cap_cooldown_and_forces_audit_report(
        self, tmp_path: Path
    ) -> None:
        now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        router = _ScriptedRouter([])
        app = create_app(deps=_deps(tmp_path / "home", router))
        async with LifespanManager(app):
            device_id = await _pair_android(app)
            sock = _AutoReplyDeviceSocket(app, device_id)
            app.state.ws_manager.register(
                device_id,
                sock,
                client_role="device_service",
                capabilities=["device_tools"],
            )
            await app.state.tool_runner.refresh_android_paired_status()

            await app.state.captured_notifications.ingest_batch(
                device_id,
                [
                    CapturedNotificationIngestItem(
                        package_name="com.whatsapp",
                        app_label="WhatsApp",
                        title="Alice",
                        text="Alice: Are you free?",
                        posted_at=now_iso,
                        notification_key="k-alice",
                        can_reply=True,
                    ),
                    CapturedNotificationIngestItem(
                        package_name="com.whatsapp",
                        app_label="WhatsApp",
                        title="Bob",
                        text="Bob: Hey there",
                        posted_at=now_iso,
                        notification_key="k-bob",
                        can_reply=True,
                    ),
                ],
            )
            rows = await app.state.captured_notifications.list_notifications(limit=10)
            by_key = {r.notification_key: r for r in rows}
            alice_id = by_key["k-alice"].id
            bob_id = by_key["k-bob"].id

            routine = await app.state.routines.create(
                RoutineDefinition(
                    name="Alice auto-responder",
                    brief="Reply to Alice if she asks if I am free.",
                    interval_minutes=30,
                    report_mode="attention",
                    allowed_reply_rules=[
                        RoutineReplyRule(package_name="com.whatsapp", title_regex=r"^Alice$")
                    ],
                    reply_cooldown_seconds=300,
                    max_replies_per_run=1,
                )
            )

            # Scripted run 1:
            # 1) reads captured notifications (tainting the run)
            # 2) tries to reply to Bob (out of scope -> blocked)
            # 3) replies to Alice (in scope -> succeeds)
            # 4) tries a second reply to Alice (max_replies_per_run / per-chat cap -> blocked)
            # 5) returns outcome="nothing" -> Host MUST still force an audit report!
            router._steps = [
                [
                    LLMToolCall(
                        call_id="c1",
                        name="captured_notifications_list",
                        arguments=json.dumps({"limit": 10}),
                    )
                ],
                [
                    LLMToolCall(
                        call_id="c2",
                        name="android_reply_notification",
                        arguments=json.dumps(
                            {"notification_id": bob_id, "reply_text": "Unauthorized"}
                        ),
                    ),
                    LLMToolCall(
                        call_id="c3",
                        name="android_reply_notification",
                        arguments=json.dumps(
                            {"notification_id": alice_id, "reply_text": "Yes, free at 6!"}
                        ),
                    ),
                    LLMToolCall(
                        call_id="c4",
                        name="android_reply_notification",
                        arguments=json.dumps(
                            {"notification_id": alice_id, "reply_text": "Duplicate reply"}
                        ),
                    ),
                ],
                json.dumps({"outcome": "nothing"}),
            ]

            await app.state.routines.run_now(routine.id)
            for _ in range(150):
                snap = await app.state.routines.get(routine.id)
                if snap.last_outcome != "running":
                    break
                await asyncio.sleep(0.02)

            snap = await app.state.routines.get(routine.id)
            assert snap.last_outcome == "report"
            # Exactly one reply was dispatched to Android (Alice only)
            assert len(sock.sent) == 1
            assert sock.sent[0]["arguments"]["notification_key"] == "k-alice"
            assert sock.sent[0]["arguments"]["reply_text"] == "Yes, free at 6!"

            # Audit report is queued on the BackgroundTask with app_label, title, and exact reply
            cursor = await app.state.db.connection.execute(
                "SELECT routine_report, result_summary FROM background_tasks "
                "WHERE routine_id = ? ORDER BY created_at DESC LIMIT 1",
                (routine.id,),
            )
            bt_row = await cursor.fetchone()
            await cursor.close()
            assert bt_row is not None
            assert int(bt_row["routine_report"]) == 1
            summary = str(bt_row["result_summary"] or "")
            assert "WhatsApp" in summary
            assert "Alice" in summary
            assert "Yes, free at 6!" in summary

            # Run 2 immediately after: cooldown must block another reply to Alice
            router._steps = [
                [
                    LLMToolCall(
                        call_id="c5",
                        name="android_reply_notification",
                        arguments=json.dumps(
                            {"notification_id": alice_id, "reply_text": "Too soon"}
                        ),
                    )
                ],
                json.dumps({"outcome": "nothing"}),
            ]
            await app.state.routines.run_now(routine.id)
            for _ in range(150):
                snap2 = await app.state.routines.get(routine.id)
                if snap2.last_outcome != "running":
                    break
                await asyncio.sleep(0.02)

            assert len(sock.sent) == 1  # Still only the 1 reply from run 1
            assert any("cooldown" in msg.lower() for msg in router.tool_messages)


class TestNotificationTriggeredRoutines:
    def test_notification_trigger_mutually_exclusive_and_validates_regex(self) -> None:
        trig = NotificationTrigger(
            package_name="com.whatsapp",
            title_regex="Alice",
            text_regex="urgent",
            debounce_seconds=5,
            stale_after_minutes=10,
        )
        defn = RoutineDefinition(
            name="WhatsApp Alice listener",
            brief="Reply to Alice if urgent.",
            notification_trigger=trig,
        )
        assert defn.notification_trigger == trig
        assert defn.cron is None
        assert defn.interval_minutes is None

        # Cannot combine notification_trigger with interval_minutes or cron
        with pytest.raises(ValidationError):
            RoutineDefinition(
                name="Bad",
                brief="Bad",
                interval_minutes=30,
                notification_trigger=trig,
            )

        # Invalid regex rejected
        with pytest.raises(ValidationError):
            NotificationTrigger(package_name="com.whatsapp", text_regex="[bad(")

    async def test_ingest_triggers_debounced_tainted_routine_and_skips_stale_and_cooldown(
        self, tmp_path: Path
    ) -> None:
        import httpx

        router = _ScriptedRouter([])
        app = create_app(deps=_deps(tmp_path / "home", router))
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                pair_resp = await client.post(
                    "/api/auth/pair",
                    json={"code": pairing.code, "device_name": "Pixel 9", "platform": "android"},
                )
                assert pair_resp.status_code == 200
                device_id = pair_resp.json()["device_id"]
                headers = {"Authorization": f"Bearer {pair_resp.json()['access_token']}"}

                sock = _AutoReplyDeviceSocket(app, device_id)
                app.state.ws_manager.register(
                    device_id,
                    sock,
                    client_role="device_service",
                    capabilities=["device_tools"],
                )
                await app.state.tool_runner.refresh_android_paired_status()

                routine = await app.state.routines.create(
                    RoutineDefinition(
                        name="Alice WhatsApp Auto-Reply",
                        brief="If Alice asks ETA, reply I will be there in 10 minutes.",
                        notification_trigger=NotificationTrigger(
                            package_name="com.whatsapp",
                            title_regex="^Alice$",
                            debounce_seconds=0,
                            stale_after_minutes=15,
                        ),
                        allowed_reply_rules=[
                            RoutineReplyRule(package_name="com.whatsapp", title_regex=".*")
                        ],
                        reply_cooldown_seconds=300,
                        max_replies_per_run=1,
                    )
                )
                assert routine.next_run_at is None

                now = datetime.now(UTC)
                stale_iso = (now - timedelta(minutes=30)).isoformat().replace("+00:00", "Z")
                fresh_iso = now.isoformat().replace("+00:00", "Z")

                # 1. Stale notification must NOT trigger
                r_stale = await client.post(
                    "/api/device/notifications/ingest",
                    headers=headers,
                    json={
                        "notifications": [
                            {
                                "package_name": "com.whatsapp",
                                "app_label": "WhatsApp",
                                "title": "Alice",
                                "text": "Alice: Old message",
                                "posted_at": stale_iso,
                                "notification_key": "k-alice-stale",
                                "can_reply": True,
                            }
                        ]
                    },
                )
                assert r_stale.status_code == 200
                await asyncio.sleep(0.05)
                snap_stale = await app.state.routines.get(routine.id)
                assert snap_stale.last_run_at is None

                # 2. Seed another chat (Bob) so we can verify triggering-chat-only restriction
                await client.post(
                    "/api/device/notifications/ingest",
                    headers=headers,
                    json={
                        "notifications": [
                            {
                                "package_name": "com.whatsapp",
                                "app_label": "WhatsApp",
                                "title": "Bob",
                                "text": "Bob: Hi",
                                "posted_at": fresh_iso,
                                "notification_key": "k-bob",
                                "can_reply": True,
                            }
                        ]
                    },
                )
                bob_rows = await app.state.captured_notifications.list_notifications(limit=10)
                bob_id = next(r.id for r in bob_rows if r.notification_key == "k-bob")

                # 3. Fresh matching notification for Alice triggers routine!
                # Script tries: file_read (blocked because tainted from start),
                # reply to Bob (blocked because not triggering chat),
                # reply to Alice (succeeds!).
                alice_id_holder: list[str] = []

                async def _ingest_alice() -> None:
                    r_fresh = await client.post(
                        "/api/device/notifications/ingest",
                        headers=headers,
                        json={
                            "notifications": [
                                {
                                    "package_name": "com.whatsapp",
                                    "app_label": "WhatsApp",
                                    "title": "Alice",
                                    "text": "Alice: What is your ETA?",
                                    "posted_at": fresh_iso,
                                    "notification_key": "k-alice-live",
                                    "can_reply": True,
                                }
                            ]
                        },
                    )
                    assert r_fresh.status_code == 200
                    rows = await app.state.captured_notifications.list_notifications(limit=10)
                    alice_id_holder.append(
                        next(r.id for r in rows if r.notification_key == "k-alice-live")
                    )

                # Use debounce_seconds=1 briefly or pre-configure steps after ingest?
                # With debounce_seconds=1 we can fetch alice_id before the timer fires!
                await app.state.routines.update(
                    routine.id,
                    RoutineDefinition(
                        name="Alice WhatsApp Auto-Reply",
                        brief="If Alice asks ETA, reply I will be there in 10 minutes.",
                        notification_trigger=NotificationTrigger(
                            package_name="com.whatsapp",
                            title_regex="^Alice$",
                            debounce_seconds=1,
                            stale_after_minutes=15,
                        ),
                        allowed_reply_rules=[
                            RoutineReplyRule(package_name="com.whatsapp", title_regex=".*")
                        ],
                        reply_cooldown_seconds=300,
                        max_replies_per_run=1,
                    ),
                )
                await _ingest_alice()
                alice_id = alice_id_holder[0]
                router._steps = [
                    [
                        LLMToolCall(
                            call_id="t1",
                            name="file_read",
                            arguments=json.dumps({"path": "secret.txt"}),
                        ),
                        LLMToolCall(
                            call_id="t2",
                            name="android_reply_notification",
                            arguments=json.dumps(
                                {"notification_id": bob_id, "reply_text": "Wrong chat"}
                            ),
                        ),
                        LLMToolCall(
                            call_id="t3",
                            name="android_reply_notification",
                            arguments=json.dumps(
                                {"notification_id": alice_id, "reply_text": "10 minutes!"}
                            ),
                        ),
                    ],
                    json.dumps({"outcome": "nothing"}),
                ]

                for _ in range(150):
                    snap = await app.state.routines.get(routine.id)
                    if snap.last_outcome in ("report", "nothing", "failed"):
                        break
                    await asyncio.sleep(0.02)

                snap = await app.state.routines.get(routine.id)
                assert snap.last_outcome == "report"
                assert len(sock.sent) == 1
                assert sock.sent[0]["arguments"]["notification_key"] == "k-alice-live"
                assert sock.sent[0]["arguments"]["reply_text"] == "10 minutes!"
                assert any("<untrusted_external_content" in m for m in router.user_messages)
                assert any("untrusted" in m.lower() for m in router.tool_messages)
                assert any("triggering chat" in m.lower() for m in router.tool_messages)

                # 4. Another message for Alice during cooldown must NOT re-trigger
                prev_run_at = snap.last_run_at
                fresh2_iso = (now + timedelta(seconds=2)).isoformat().replace("+00:00", "Z")
                r_cool = await client.post(
                    "/api/device/notifications/ingest",
                    headers=headers,
                    json={
                        "notifications": [
                            {
                                "package_name": "com.whatsapp",
                                "app_label": "WhatsApp",
                                "title": "Alice",
                                "text": "Alice: Thanks!",
                                "posted_at": fresh2_iso,
                                "notification_key": "k-alice-live",
                                "can_reply": True,
                            }
                        ]
                    },
                )
                assert r_cool.status_code == 200
                await asyncio.sleep(1.2)
                snap_after = await app.state.routines.get(routine.id)
                assert snap_after.last_run_at == prev_run_at

