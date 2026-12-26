"""Tests for Web Push: VAPID lifecycle, subscriptions, delivery policy, triggers, REST."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from asgi_lifespan import LifespanManager

from purrcy.app import create_app
from purrcy.contracts import Notification, PushSettingsUpdateRequest
from purrcy.db import Database
from purrcy.deps import HostNodeDeps
from purrcy.push import (
    PushEndpointError,
    PushSendResult,
    PushService,
    PushSubscriptionMissingError,
    validate_push_endpoint,
)
from purrcy.secrets import InMemorySecretStore
from purrcy.ws import ConnectionManager


class _FakeTransport:
    """Records sends; optionally maps endpoint substrings to failure status codes."""

    def __init__(self, failures: dict[str, int] | None = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self._failures = failures or {}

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
                "payload": Notification.model_validate_json(payload),
                "ttl_seconds": ttl_seconds,
                "urgency": urgency,
            }
        )
        for fragment, code in self._failures.items():
            if fragment in endpoint:
                return PushSendResult(status_code=code, error="simulated")
        return PushSendResult(status_code=201)


async def _allow_https(endpoint: str) -> None:
    if not endpoint.startswith("https://"):
        raise PushEndpointError("Push endpoint must be an https URL.")


async def _insert_device(db: Database, device_id: str, *, revoked: bool = False) -> None:
    await db.connection.execute(
        """
        INSERT INTO paired_devices (
            device_id, device_name, refresh_token_hash, created_at, last_seen_at, revoked_at
        )
        VALUES (?, ?, 'hash', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', ?)
        """,
        (device_id, device_id, "2026-01-01T00:00:00+00:00" if revoked else None),
    )
    await db.connection.commit()


class _PushFixture:
    def __init__(
        self,
        *,
        transport: _FakeTransport,
        now_local: datetime | None = None,
    ) -> None:
        self.transport = transport
        self.db: Database
        self.secrets = InMemorySecretStore()
        self.ws_manager = ConnectionManager()
        self.service: PushService
        self._now_local = now_local

    async def open(self, tmp_path: Path) -> None:
        from purrcy.config import PushConfig

        self.db = Database(tmp_path / "push.db")
        await self.db.open()
        fixed = self._now_local
        clock: Callable[[], datetime] = (lambda: fixed) if fixed is not None else datetime.now
        self.service = PushService(
            db=self.db,
            secret_store=self.secrets,
            ws_manager=self.ws_manager,
            config=PushConfig(),
            transport=self.transport,
            validate_endpoint=_allow_https,
            now_local=clock,
        )

    async def close(self) -> None:
        self.service.shutdown()
        await self.db.close()

    async def subscribe(self, device_id: str, endpoint: str | None = None) -> None:
        await self.service.upsert_subscription(
            device_id=device_id,
            endpoint=endpoint or f"https://push.example.com/{device_id}",
            p256dh="p256dh-key",
            auth="auth-secret",
            user_agent="TestBrowser",
        )

    def notification(self, dedupe_key: str, **overrides: Any) -> Notification:
        fields: dict[str, Any] = {
            "source": "turn",
            "title": "Purrcy",
            "body": "Something happened.",
            "ref": "1",
            "host_id": "host_test",
            "tag": f"turn:{dedupe_key}",
            "urgency": "normal",
            "ttl_seconds": 86400,
            "dedupe_key": dedupe_key,
            "created_at": "2026-01-01T00:00:00+00:00",
        }
        fields.update(overrides)
        return Notification.model_validate(fields)


@pytest.fixture
async def push_fx(tmp_path: Path) -> AsyncIterator[_PushFixture]:
    fx = _PushFixture(transport=_FakeTransport())
    await fx.open(tmp_path)
    try:
        yield fx
    finally:
        await fx.close()


class TestVapidLifecycle:
    async def test_lazy_generation_persists_and_host_id_is_stable(
        self, push_fx: _PushFixture, tmp_path: Path
    ) -> None:
        assert push_fx.secrets.get("push:vapid_private_key") is None
        keys = await push_fx.service.ensure_vapid_keys()
        assert push_fx.secrets.get("push:vapid_private_key") is not None
        raw = base64.urlsafe_b64decode(keys.public_key + "==")
        assert len(raw) == 65 and raw[0] == 0x04
        assert keys.host_id.startswith("host_")

        # A fresh service over the same store/db reuses keys and host_id.
        from purrcy.config import PushConfig

        second = PushService(
            db=push_fx.db,
            secret_store=push_fx.secrets,
            ws_manager=push_fx.ws_manager,
            config=PushConfig(),
            transport=push_fx.transport,
            validate_endpoint=_allow_https,
        )
        again = await second.ensure_vapid_keys()
        assert again == keys

    async def test_reset_keys_rotates_and_deletes_subscriptions(
        self, push_fx: _PushFixture
    ) -> None:
        await _insert_device(push_fx.db, "dev_a")
        await push_fx.subscribe("dev_a")
        before = await push_fx.service.ensure_vapid_keys()
        deleted = await push_fx.service.reset_keys()
        assert deleted == 1
        assert not await push_fx.service.has_subscription("dev_a")
        after = await push_fx.service.ensure_vapid_keys()
        assert after.public_key != before.public_key
        assert after.host_id != before.host_id
        # The Paired Device itself survives rotation.
        cursor = await push_fx.db.connection.execute(
            "SELECT 1 FROM paired_devices WHERE device_id = 'dev_a'"
        )
        assert await cursor.fetchone() is not None
        await cursor.close()


class TestSubscriptions:
    async def test_upsert_is_idempotent_per_device(self, push_fx: _PushFixture) -> None:
        await _insert_device(push_fx.db, "dev_a")
        await push_fx.subscribe("dev_a", "https://push.example.com/one")
        await push_fx.subscribe("dev_a", "https://push.example.com/two")
        cursor = await push_fx.db.connection.execute(
            "SELECT endpoint FROM push_subscriptions WHERE device_id = 'dev_a'"
        )
        rows = list(await cursor.fetchall())
        await cursor.close()
        assert [str(row["endpoint"]) for row in rows] == ["https://push.example.com/two"]

    async def test_endpoint_moves_to_new_device_on_repair(self, push_fx: _PushFixture) -> None:
        await _insert_device(push_fx.db, "dev_old")
        await _insert_device(push_fx.db, "dev_new")
        endpoint = "https://push.example.com/shared-browser"
        await push_fx.subscribe("dev_old", endpoint)
        await push_fx.subscribe("dev_new", endpoint)
        assert not await push_fx.service.has_subscription("dev_old")
        assert await push_fx.service.has_subscription("dev_new")

    async def test_revoking_device_cascades_subscription(self, push_fx: _PushFixture) -> None:
        from purrcy.auth import AuthService

        await _insert_device(push_fx.db, "dev_a")
        await push_fx.subscribe("dev_a")
        auth = AuthService(db=push_fx.db, secret_store=push_fx.secrets)
        await auth.revoke_device("dev_a")
        # Soft revoke: delivery must already skip the revoked device.
        assert await push_fx.service.deliver(push_fx.notification("n1")) == 0
        # Pruning the revoked device hard-deletes it; the FK cascade removes the row.
        await auth.prune_revoked_devices()
        assert not await push_fx.service.has_subscription("dev_a")

    async def test_ssrf_guard_rejects_non_https_and_private_addresses(self) -> None:
        with pytest.raises(PushEndpointError):
            await validate_push_endpoint("http://push.example.com/x")
        with pytest.raises(PushEndpointError):
            await validate_push_endpoint("https://127.0.0.1/x")
        with pytest.raises(PushEndpointError):
            await validate_push_endpoint("https://10.0.0.1/x")
        with pytest.raises(PushEndpointError):
            await validate_push_endpoint("https://192.168.1.5/x")
        # A public literal needs no DNS and passes.
        await validate_push_endpoint("https://8.8.8.8/x")


class TestDeliveryPolicy:
    async def test_broadcast_skips_revoked_devices(self, push_fx: _PushFixture) -> None:
        await _insert_device(push_fx.db, "dev_a")
        await _insert_device(push_fx.db, "dev_revoked", revoked=True)
        await push_fx.subscribe("dev_a")
        await push_fx.subscribe("dev_revoked")
        sent = await push_fx.service.deliver(push_fx.notification("n1"))
        assert sent == 1
        assert push_fx.transport.sent[0]["endpoint"].endswith("/dev_a")

    async def test_presence_suppression_skips_visible_devices(self, push_fx: _PushFixture) -> None:
        await _insert_device(push_fx.db, "dev_visible")
        await _insert_device(push_fx.db, "dev_hidden")
        await push_fx.subscribe("dev_visible")
        await push_fx.subscribe("dev_hidden")
        fake_ws = cast(Any, object())
        push_fx.ws_manager.register("dev_visible", fake_ws)
        push_fx.ws_manager.register("dev_hidden", fake_ws)
        push_fx.ws_manager.set_presence("dev_visible", fake_ws, "visible")
        push_fx.ws_manager.set_presence("dev_hidden", fake_ws, "hidden")
        sent = await push_fx.service.deliver(push_fx.notification("n1"))
        assert sent == 1
        assert push_fx.transport.sent[0]["endpoint"].endswith("/dev_hidden")
        # Disconnecting the visible device makes it push-eligible again.
        push_fx.ws_manager.unregister("dev_visible", fake_ws)
        assert "dev_visible" not in push_fx.ws_manager.visible_device_ids()

    async def test_404_and_410_prune_subscription_but_not_device(self, tmp_path: Path) -> None:
        transport = _FakeTransport(failures={"gone": 410, "missing": 404, "ok": 201})
        fx = _PushFixture(transport=transport)
        await fx.open(tmp_path)
        try:
            for device_id in ("dev_gone", "dev_missing", "dev_ok"):
                await _insert_device(fx.db, device_id)
                await fx.subscribe(device_id, f"https://push.example.com/{device_id.split('_')[1]}")
            sent = await fx.service.deliver(fx.notification("n1"))
            assert sent == 1
            assert not await fx.service.has_subscription("dev_gone")
            assert not await fx.service.has_subscription("dev_missing")
            assert await fx.service.has_subscription("dev_ok")
            cursor = await fx.db.connection.execute("SELECT COUNT(*) AS n FROM paired_devices")
            row = await cursor.fetchone()
            await cursor.close()
            assert row is not None and int(row["n"]) == 3
        finally:
            await fx.close()

    async def test_quiet_hours_suppress_normal_but_not_urgent(self, tmp_path: Path) -> None:
        fx = _PushFixture(transport=_FakeTransport(), now_local=datetime(2026, 1, 1, 23, 30))
        await fx.open(tmp_path)
        try:
            await _insert_device(fx.db, "dev_a")
            await fx.subscribe("dev_a")
            assert await fx.service.deliver(fx.notification("normal")) == 0
            assert await fx.service.deliver(fx.notification("urgent", urgency="urgent")) == 1
            # The test button bypasses quiet hours.
            await fx.service.send_test("dev_a")
            assert len(fx.transport.sent) == 2
        finally:
            await fx.close()

    async def test_quiet_hours_wrap_around_midnight(self, tmp_path: Path) -> None:
        fx = _PushFixture(transport=_FakeTransport(), now_local=datetime(2026, 1, 1, 7, 0))
        await fx.open(tmp_path)
        try:
            await _insert_device(fx.db, "dev_a")
            await fx.subscribe("dev_a")
            assert await fx.service.deliver(fx.notification("early")) == 0
        finally:
            await fx.close()

    async def test_rate_cap_collapses_overflow_into_one_summary(
        self, push_fx: _PushFixture
    ) -> None:
        await _insert_device(push_fx.db, "dev_a")
        await push_fx.subscribe("dev_a")
        await push_fx.service.update_settings(
            PushSettingsUpdateRequest(
                quiet_hours_start="22:00",
                quiet_hours_end="08:00",
                rate_limit_per_hour=2,
                detail="full",
            )
        )
        for i in range(4):
            await push_fx.service.deliver(push_fx.notification(f"n{i}"))
        assert len(push_fx.transport.sent) == 2
        assert push_fx.service.overflow_count == 2
        await push_fx.service.flush_overflow()
        assert len(push_fx.transport.sent) == 3
        summary = push_fx.transport.sent[-1]["payload"]
        assert summary.body == "2 more updates waiting in your Timeline."
        assert summary.tag == "overflow"
        assert push_fx.service.overflow_count == 0

    async def test_dedupe_key_suppresses_repeat_within_window(self, push_fx: _PushFixture) -> None:
        await _insert_device(push_fx.db, "dev_a")
        await push_fx.subscribe("dev_a")
        assert await push_fx.service.deliver(push_fx.notification("same")) == 1
        assert await push_fx.service.deliver(push_fx.notification("same")) == 0
        assert await push_fx.service.deliver(push_fx.notification("other")) == 1

    async def test_private_detail_hides_content(self, push_fx: _PushFixture) -> None:
        await _insert_device(push_fx.db, "dev_a")
        await push_fx.subscribe("dev_a")
        await push_fx.service.update_settings(
            PushSettingsUpdateRequest(
                quiet_hours_start="22:00",
                quiet_hours_end="08:00",
                rate_limit_per_hour=6,
                detail="private",
            )
        )
        await push_fx.service.notify_task_failed(
            task_id="bg_x", title="Secret project build", status="failed", error_message="boom"
        )
        payload = push_fx.transport.sent[0]["payload"]
        assert payload.body == "Purrcy has something for you."
        assert "Secret project" not in payload.body


class TestTriggers:
    async def test_approval_opened_pushes_urgent_with_ttl(self, push_fx: _PushFixture) -> None:
        from purrcy.approvals import ApprovalCoordinator

        await _insert_device(push_fx.db, "dev_a")
        await push_fx.subscribe("dev_a")
        approvals = ApprovalCoordinator(ws_manager=push_fx.ws_manager)
        approvals.set_on_approval_opened(push_fx.service.notify_approval_opened)
        task = asyncio.create_task(
            approvals.request_approval(
                source="turn",
                tool_name="write_file",
                args={"path": "/tmp/x"},
                turn_id="turn_1",
                action_summary="Write /tmp/x",
            )
        )
        for _ in range(100):
            if push_fx.transport.sent:
                break
            await asyncio.sleep(0.01)
        assert len(push_fx.transport.sent) == 1
        sent = push_fx.transport.sent[0]
        payload = sent["payload"]
        assert payload.source == "approval"
        assert payload.urgency == "urgent"
        assert payload.ref is not None and payload.ref.startswith("apr_")
        assert sent["ttl_seconds"] == 300
        assert sent["urgency"] == "urgent"
        approvals.respond(approval_id=payload.ref or "", decision="reject")
        await task
        approvals.shutdown()

    async def test_interactive_turn_pushes_only_when_nobody_connected(
        self, push_fx: _PushFixture
    ) -> None:
        from purrcy.contracts import TimelineMessageItem

        await _insert_device(push_fx.db, "dev_a")
        await push_fx.subscribe("dev_a")
        item = TimelineMessageItem(
            seq=7,
            message_id="msg_1",
            turn_id="turn_1",
            role="assistant",
            content="Hello there",
            caption="Hi!",
            client_msg_id=None,
            created_at="2026-01-01T00:00:00+00:00",
        )
        fake_ws = cast(Any, object())
        push_fx.ws_manager.register("dev_a", fake_ws)
        await push_fx.service.notify_turn_message(item)
        assert push_fx.transport.sent == []
        push_fx.ws_manager.unregister("dev_a", fake_ws)
        await push_fx.service.notify_turn_message(item)
        assert len(push_fx.transport.sent) == 1
        payload = push_fx.transport.sent[0]["payload"]
        assert payload.source == "turn"
        assert payload.ref == "7"
        assert payload.body == "Hi!"

    async def test_failure_push_suppresses_redundant_followup_push(
        self, push_fx: _PushFixture
    ) -> None:
        from purrcy.contracts import TimelineMessageItem

        await _insert_device(push_fx.db, "dev_a")
        await push_fx.subscribe("dev_a")
        await push_fx.service.notify_task_failed(
            task_id="bg_1", title="Build", status="failed", error_message="exit 1"
        )
        assert len(push_fx.transport.sent) == 1
        assert push_fx.transport.sent[0]["payload"].source == "task_failure"
        item = TimelineMessageItem(
            seq=9,
            message_id="msg_2",
            turn_id="turn_2",
            role="assistant",
            content="The build failed.",
            caption=None,
            client_msg_id=None,
            created_at="2026-01-01T00:00:00+00:00",
        )
        # Reactive follow-up draining only the already-pushed failure stays silent.
        await push_fx.service.notify_turn_message(item, reactive_task_ids=["bg_1"])
        assert len(push_fx.transport.sent) == 1
        # A follow-up that also covers a successful task still pushes.
        await push_fx.service.notify_turn_message(item, reactive_task_ids=["bg_1", "bg_2"])
        assert len(push_fx.transport.sent) == 2

    async def test_send_test_requires_subscription(self, push_fx: _PushFixture) -> None:
        await _insert_device(push_fx.db, "dev_a")
        with pytest.raises(PushSubscriptionMissingError):
            await push_fx.service.send_test("dev_a")


class TestWebPushTransportKeyHandling:
    async def test_transport_passes_vapid_instance_not_pem_string(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Regression: pywebpush's string path expects raw base64 DER, not PEM.

        Passing the PEM string made every send fail with an ASN.1 parse error
        before any network I/O. The transport must pass a Vapid instance.
        """
        from py_vapid import Vapid, Vapid01  # pyright: ignore[reportMissingTypeStubs]

        import purrcy.push as push_module

        vapid: Any = Vapid()
        vapid.generate_keys()
        pem = str(vapid.private_pem().decode("ascii"))
        captured: dict[str, Any] = {}

        async def fake_webpush_async(**kwargs: Any) -> None:
            captured.update(kwargs)

        monkeypatch.setattr(push_module, "webpush_async", fake_webpush_async)
        transport = push_module.WebPushTransport(pem, "https://app.purrcy.ai")
        result = await transport.send(
            endpoint="https://push.example.com/x",
            p256dh="p256dh-key",
            auth="auth-secret",
            payload="{}",
            ttl_seconds=60,
            urgency="normal",
        )
        assert result.ok
        assert captured["headers"]["Urgency"] == "high"
        key = captured["vapid_private_key"]
        assert isinstance(key, Vapid01)
        headers = cast(Any, key).sign(
            {
                "sub": "https://app.purrcy.ai",
                "aud": "https://push.example.com",
                "exp": int(time.time()) + 3600,
            }
        )
        assert "Authorization" in headers

    def test_transport_rejects_invalid_pem_at_construction(self) -> None:
        from purrcy.push import WebPushTransport

        with pytest.raises(ValueError):
            WebPushTransport("not a pem", "https://app.purrcy.ai")


class TestPushRest:
    async def test_scheduled_routine_reports_to_timeline_and_existing_push(
        self, tmp_path: Path
    ) -> None:
        from purrcy.routines import RoutineDefinition, RoutineService
        from purrcy.tunnels import NoneTunnelProvider

        transport = _FakeTransport()
        now = datetime(2026, 3, 7, 14, 55, tzinfo=UTC)  # 9:55 a.m. before DST starts.

        class Router:
            async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
                return "ok"

            async def stream_complete(
                self, role: str, messages: list[dict[str, Any]]
            ) -> AsyncIterator[str]:
                brief = str(messages[-1]["content"])
                if "Quiet check" in brief:
                    yield '{"outcome":"nothing"}'
                elif not (tmp_path / "scratch" / "events.txt").exists():
                    yield '{"outcome":"failed","error":"events.txt missing"}'
                else:
                    yield (
                        '{"outcome":"report","report":"Two meetings overlap at noon.",'
                        '"dedupe_key":"overlap-noon"}'
                    )

        class Embedder:
            async def embed(self, texts: list[str]) -> list[list[float]]:
                return [[0.0] for _ in texts]

        app = create_app(
            HostNodeDeps(
                llm_router=Router(),
                embedder=Embedder(),
                secret_store=InMemorySecretStore(),
                tunnel_provider=NoneTunnelProvider(),
                env={
                    "PURRCY_HOME": str(tmp_path / "home"),
                    "PURRCY_SCRATCH_DIR": str(tmp_path / "scratch"),
                },
                push_transport=transport,
                routine_clock=lambda: now,
            )
        )
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            http = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=http, base_url="http://test") as client:
                pair = await client.post(
                    "/api/auth/pair", json={"code": pairing.code, "device_name": "Push Device"}
                )
                headers = {"Authorization": f"Bearer {pair.json()['access_token']}"}
                registered = await client.put(
                    "/api/push/subscription",
                    headers=headers,
                    json={
                        "endpoint": "https://example.com/push/routine",
                        "p256dh": "k",
                        "auth": "a",
                    },
                )
                assert registered.status_code == 200
                quiet_hours = await client.put(
                    "/api/push/settings",
                    headers=headers,
                    json={
                        "quiet_hours_start": "00:00",
                        "quiet_hours_end": "00:00",
                        "rate_limit_per_hour": 6,
                        "detail": "full",
                    },
                )
                assert quiet_hours.status_code == 200
                scratch_dir: Path = app.state.tool_runner.scratch_dir
                (scratch_dir / "events.txt").write_text("12:00 Lunch\n12:00 Planning\n")
                routines: RoutineService = app.state.routines
                for name in ("Calendar conflict", "Quiet check"):
                    await routines.create(
                        RoutineDefinition(
                            name=name,
                            cron="0 10 * * *",
                            timezone="America/New_York",
                            brief=f"{name}: inspect today",
                        )
                    )

                now += timedelta(minutes=5)
                await routines.tick()
                async with asyncio.timeout(5):
                    while not transport.sent or any(
                        row.last_outcome not in ("report", "nothing")
                        for row in await routines.list()
                    ):
                        await asyncio.sleep(0.01)
                listing = await client.get("/api/routines", headers=headers)
                assert listing.status_code == 200
                assert {r["name"]: r["last_outcome"] for r in listing.json()} == {
                    "Calendar conflict": "report",
                    "Quiet check": "nothing",
                }
                timeline = await client.get("/api/timeline", headers=headers)
                (message,) = timeline.json()["messages"]
                assert "Two meetings overlap at noon." in message["content"]
                (sent,) = transport.sent
                assert sent["payload"].source == "routine"
                assert sent["payload"].ref == str(message["seq"])

                assert {row.next_run_at for row in await routines.list()} == {
                    datetime(2026, 3, 8, 14, 0, tzinfo=UTC)
                }
                now += timedelta(hours=23, minutes=20)  # Woke 20 minutes late.
                await routines.tick()
                async with asyncio.timeout(5):
                    while any(row.last_outcome == "running" for row in await routines.list()):
                        await asyncio.sleep(0.01)
                assert all(row.last_outcome == "nothing" for row in await routines.list())
                assert {row.last_run_at for row in await routines.list()} == {now}
                assert len(transport.sent) == 1

                now += timedelta(days=1, minutes=40)  # Exactly one hour late.
                await routines.tick()
                assert all(row.last_outcome == "missed" for row in await routines.list())
                assert len(transport.sent) == 1

                (scratch_dir / "events.txt").unlink()
                calendar = next(
                    row for row in await routines.list() if row.name == "Calendar conflict"
                )
                for count in (1, 1, 2, 2):
                    await client.post(f"/api/routines/{calendar.id}/run", headers=headers)
                    async with asyncio.timeout(5):
                        while (await routines.get(calendar.id)).last_outcome == "running":
                            await asyncio.sleep(0.01)
                    assert (await routines.get(calendar.id)).last_outcome == "failed"
                    assert len(transport.sent) == count
                alert = transport.sent[-1]["payload"]
                assert alert.source == "routine"
                assert alert.urgency == "urgent"

    async def test_push_endpoints_end_to_end(self, tmp_path: Path) -> None:
        transport = _FakeTransport()

        class _FakeLLMRouter:
            async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
                return "ok"

            async def stream_complete(
                self, role: str, messages: list[dict[str, Any]]
            ) -> AsyncIterator[str]:
                yield "ok"

        class _FakeEmbedder:
            async def embed(self, texts: list[list[str]] | list[str]) -> list[list[float]]:
                return [[0.0] for _ in texts]

        class _FakeTunnelProvider:
            public_url: str | None = None

            async def start(self) -> None:
                pass

            async def stop(self) -> None:
                pass

            async def ready(self) -> bool:
                return True

        deps = HostNodeDeps(
            llm_router=_FakeLLMRouter(),
            embedder=_FakeEmbedder(),
            secret_store=InMemorySecretStore(),
            tunnel_provider=_FakeTunnelProvider(),
            env={"PURRCY_HOME": str(tmp_path / "home")},
            push_transport=transport,
        )
        app = create_app(deps=deps)
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            http = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=http, base_url="http://test") as client:
                pair = await client.post(
                    "/api/auth/pair",
                    json={"code": pairing.code, "device_name": "Push Device"},
                )
                token = pair.json()["access_token"]
                headers = {"Authorization": f"Bearer {token}"}

                keys = await client.get("/api/push/vapid-key", headers=headers)
                assert keys.status_code == 200
                assert keys.json()["public_key"]
                assert keys.json()["host_id"].startswith("host_")

                bad = await client.put(
                    "/api/push/subscription",
                    headers=headers,
                    json={
                        "endpoint": "http://example.com/x",
                        "p256dh": "k",
                        "auth": "a",
                    },
                )
                assert bad.status_code == 400

                reg = await client.put(
                    "/api/push/subscription",
                    headers=headers,
                    json={
                        "endpoint": "https://example.com/push/rest-device",
                        "p256dh": "k",
                        "auth": "a",
                        "user_agent": "TestBrowser",
                    },
                )
                assert reg.status_code == 200
                assert reg.json()["registered"] is True

                test = await client.post("/api/push/test", headers=headers)
                assert test.status_code == 200
                notification = Notification.model_validate(test.json())
                assert notification.source == "test"
                assert len(transport.sent) == 1
                assert transport.sent[0]["payload"].host_id == keys.json()["host_id"]

                settings = await client.get("/api/push/settings", headers=headers)
                assert settings.status_code == 200
                assert settings.json()["detail"] == "full"
                updated = await client.put(
                    "/api/push/settings",
                    headers=headers,
                    json={
                        "quiet_hours_start": "23:00",
                        "quiet_hours_end": "07:00",
                        "rate_limit_per_hour": 3,
                        "detail": "private",
                    },
                )
                assert updated.status_code == 200
                assert updated.json()["detail"] == "private"
                invalid = await client.put(
                    "/api/push/settings",
                    headers=headers,
                    json={
                        "quiet_hours_start": "25:00",
                        "quiet_hours_end": "07:00",
                        "rate_limit_per_hour": 3,
                        "detail": "private",
                    },
                )
                assert invalid.status_code == 422

                deleted = await client.delete("/api/push/subscription", headers=headers)
                assert deleted.status_code == 200
                missing_test = await client.post("/api/push/test", headers=headers)
                assert missing_test.status_code == 404

                # Revoking the Paired Device removes its Push Subscription immediately.
                await client.put(
                    "/api/push/subscription",
                    headers=headers,
                    json={
                        "endpoint": "https://example.com/push/rest-device",
                        "p256dh": "k",
                        "auth": "a",
                    },
                )
                device_id = pair.json()["device_id"]
                await app.state.auth.revoke_device(device_id)
                assert not await app.state.push.has_subscription(device_id)

    async def test_failing_shell_task_triggers_failure_push_and_silent_followup(
        self, tmp_path: Path
    ) -> None:
        transport = _FakeTransport()

        class _FakeLLMRouter:
            async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
                return "ok"

            async def stream_complete(
                self, role: str, messages: list[dict[str, Any]]
            ) -> AsyncIterator[str]:
                yield "The build failed."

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

        deps = HostNodeDeps(
            llm_router=_FakeLLMRouter(),
            embedder=_FakeEmbedder(),
            secret_store=InMemorySecretStore(),
            tunnel_provider=_FakeTunnelProvider(),
            env={
                "PURRCY_HOME": str(tmp_path / "home"),
                "PURRCY_TOOLS_DEFAULT_WORKING_DIR": str(tmp_path),
            },
            push_transport=transport,
        )
        app = create_app(deps=deps)
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            http = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=http, base_url="http://test") as client:
                pair = await client.post(
                    "/api/auth/pair",
                    json={"code": pairing.code, "device_name": "Push Device"},
                )
                headers = {"Authorization": f"Bearer {pair.json()['access_token']}"}
                await client.put(
                    "/api/push/subscription",
                    headers=headers,
                    json={
                        "endpoint": "https://example.com/push/failure-device",
                        "p256dh": "k",
                        "auth": "a",
                    },
                )
                snapshot = await app.state.background_tasks.spawn_shell_task(
                    title="Failing build",
                    command="exit 1",
                    working_dir=str(tmp_path),
                    timeout_seconds=10.0,
                )
                for _ in range(500):
                    if transport.sent:
                        break
                    await asyncio.sleep(0.02)
                assert transport.sent, "expected a task_failure push"
                payload = transport.sent[0]["payload"]
                assert payload.source == "task_failure"
                assert payload.ref == snapshot.task_id
                assert payload.urgency == "urgent"
                # Let the reactive follow-up Turn finish; it must not double-push.
                for _ in range(500):
                    timeline = await client.get("/api/timeline", headers=headers)
                    messages = timeline.json()["messages"]
                    if any(m["role"] == "assistant" for m in messages):
                        break
                    await asyncio.sleep(0.02)
                await asyncio.sleep(0.1)
                sources = [item["payload"].source for item in transport.sent]
                assert sources == ["task_failure"]
        with contextlib.suppress(Exception):
            app.state.push.shutdown()


class _FakeDeviceServiceSocket:
    def __init__(self, *, fail_send: bool = False) -> None:
        self.frames: list[dict[str, Any]] = []
        self._fail_send = fail_send

    async def send_json(self, payload: dict[str, Any]) -> None:
        if self._fail_send:
            raise RuntimeError("socket closed")
        self.frames.append(payload)


class TestWebSocketNotificationTransport:
    async def test_fans_out_to_web_push_and_capable_device_service_without_double_delivery(
        self, push_fx: _PushFixture
    ) -> None:
        await _insert_device(push_fx.db, "dev_web")
        await _insert_device(push_fx.db, "dev_android")
        await _insert_device(push_fx.db, "dev_dual")
        await _insert_device(push_fx.db, "dev_no_cap")

        await push_fx.subscribe("dev_web")
        await push_fx.subscribe("dev_dual")

        android_ws = _FakeDeviceServiceSocket()
        dual_ws = _FakeDeviceServiceSocket()
        no_cap_ws = _FakeDeviceServiceSocket()

        push_fx.ws_manager.register(
            "dev_android",
            cast(Any, android_ws),
            client_role="device_service",
            capabilities=["native_notifications"],
        )
        push_fx.ws_manager.register(
            "dev_dual",
            cast(Any, dual_ws),
            client_role="device_service",
            capabilities=["native_notifications", "device_tools"],
        )
        push_fx.ws_manager.register(
            "dev_no_cap",
            cast(Any, no_cap_ws),
            client_role="device_service",
            capabilities=["device_tools"],
        )

        sent = await push_fx.service.deliver(push_fx.notification("fanout-1"))
        assert sent == 3
        # dev_web received Web Push; dev_dual was NOT double-delivered via Web Push.
        assert [item["endpoint"] for item in push_fx.transport.sent] == [
            "https://push.example.com/dev_web"
        ]
        # dev_android and dev_dual received notification.deliver over WS; dev_no_cap did not.
        assert len(android_ws.frames) == 1
        assert android_ws.frames[0]["type"] == "notification.deliver"
        assert android_ws.frames[0]["notification"]["dedupe_key"] == "fanout-1"
        assert len(dual_ws.frames) == 1
        assert dual_ws.frames[0]["type"] == "notification.deliver"
        assert no_cap_ws.frames == []

    async def test_presence_suppression_applies_to_device_service_when_ui_socket_visible(
        self, push_fx: _PushFixture
    ) -> None:
        await _insert_device(push_fx.db, "dev_android")
        svc_ws = _FakeDeviceServiceSocket()
        ui_ws = cast(Any, object())

        push_fx.ws_manager.register(
            "dev_android",
            cast(Any, svc_ws),
            client_role="device_service",
            capabilities=["native_notifications"],
        )
        push_fx.ws_manager.register("dev_android", ui_ws, client_role="ui")
        push_fx.ws_manager.set_presence("dev_android", ui_ws, "visible")

        # Suppressed while UI socket on the same Paired Device is visible.
        assert await push_fx.service.deliver(push_fx.notification("vis-1")) == 0
        assert svc_ws.frames == []

        # Backgrounding the UI hands delivery cleanly to the device_service socket.
        push_fx.ws_manager.set_presence("dev_android", ui_ws, "hidden")
        assert await push_fx.service.deliver(push_fx.notification("vis-2")) == 1
        assert len(svc_ws.frames) == 1
        assert svc_ws.frames[0]["notification"]["dedupe_key"] == "vis-2"

    async def test_quiet_hours_private_detail_and_rate_cap_apply_to_ws_transport(
        self, tmp_path: Path
    ) -> None:
        fx = _PushFixture(transport=_FakeTransport(), now_local=datetime(2026, 1, 1, 23, 30))
        await fx.open(tmp_path)
        try:
            await _insert_device(fx.db, "dev_android")
            svc_ws = _FakeDeviceServiceSocket()
            fx.ws_manager.register(
                "dev_android",
                cast(Any, svc_ws),
                client_role="device_service",
                capabilities=["native_notifications"],
            )
            await fx.service.update_settings(
                PushSettingsUpdateRequest(
                    quiet_hours_start="22:00",
                    quiet_hours_end="08:00",
                    rate_limit_per_hour=2,
                    detail="private",
                )
            )
            # Normal notification suppressed during Quiet Hours.
            assert await fx.service.deliver(fx.notification("qh-normal")) == 0
            assert svc_ws.frames == []

            # Urgent notification bypasses Quiet Hours and respects private detail.
            await fx.service.notify_task_failed(
                task_id="bg_priv", title="Secret", status="failed", error_message="boom"
            )
            assert len(svc_ws.frames) == 1
            assert svc_ws.frames[0]["notification"]["body"] == "Purrcy has something for you."

            # Rate cap (2/hour) suppresses 3rd notification.
            assert await fx.service.deliver(fx.notification("u2", urgency="urgent")) == 1
            assert await fx.service.deliver(fx.notification("u3", urgency="urgent")) == 0
            assert fx.service.overflow_count == 1
        finally:
            await fx.close()

    async def test_interactive_turn_notifies_device_service_when_no_ui_connected(
        self, push_fx: _PushFixture
    ) -> None:
        from purrcy.contracts import TimelineMessageItem

        await _insert_device(push_fx.db, "dev_android")
        svc_ws = _FakeDeviceServiceSocket()
        push_fx.ws_manager.register(
            "dev_android",
            cast(Any, svc_ws),
            client_role="device_service",
            capabilities=["native_notifications"],
        )
        item = TimelineMessageItem(
            seq=11,
            message_id="msg_11",
            turn_id="turn_11",
            role="assistant",
            content="All done!",
            caption="Done!",
            client_msg_id=None,
            created_at="2026-01-01T00:00:00+00:00",
        )
        # Only device_service is connected (no UI): interactive turn still notifies.
        await push_fx.service.notify_turn_message(item)
        assert len(svc_ws.frames) == 1
        assert svc_ws.frames[0]["notification"]["ref"] == "11"

        # Test push also works for a capable device_service device without a Web Push sub.
        await push_fx.service.send_test("dev_android")
        assert len(svc_ws.frames) == 2
        assert svc_ws.frames[1]["notification"]["source"] == "test"

    async def test_reconnect_race_prefers_newest_device_service_socket(
        self, push_fx: _PushFixture
    ) -> None:
        await _insert_device(push_fx.db, "dev_android")
        stale_ws = _FakeDeviceServiceSocket()
        fresh_ws = _FakeDeviceServiceSocket()
        push_fx.ws_manager.register(
            "dev_android",
            cast(Any, stale_ws),
            client_role="device_service",
            capabilities=["native_notifications"],
        )
        push_fx.ws_manager.register(
            "dev_android",
            cast(Any, fresh_ws),
            client_role="device_service",
            capabilities=["native_notifications"],
        )

        sent = await push_fx.service.deliver(push_fx.notification("race-1"))
        assert sent == 1
        assert len(fresh_ws.frames) == 1
        assert stale_ws.frames == []
