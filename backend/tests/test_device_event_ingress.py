"""In-process interface tests for DeviceEventIngress (zero FastAPI/ASGI overhead)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from purrcy.contracts import (
    CapturedNotificationIngestItem,
    CapturedNotificationIngestResponse,
)
from purrcy.runtime import DeviceEventIngress


class _FakeNotificationStore:
    def __init__(self, accepted: list[Any]) -> None:
        self._accepted = accepted

    async def ingest_batch_with_accepted(
        self,
        device_id: str,
        items: list[CapturedNotificationIngestItem],
    ) -> tuple[CapturedNotificationIngestResponse, list[Any]]:
        return (
            CapturedNotificationIngestResponse(
                accepted=len(self._accepted),
                deduplicated=0,
                pruned=0,
            ),
            self._accepted,
        )


class _FakeAuth:
    def __init__(self, changed: bool) -> None:
        self._changed = changed
        self.marked: list[tuple[str, str]] = []

    async def mark_device_platform(self, device_id: str, platform: str) -> bool:
        self.marked.append((device_id, platform))
        return self._changed


class _FakeToolRunner:
    def __init__(self) -> None:
        self.refreshed = 0

    async def refresh_android_paired_status(self) -> bool:
        self.refreshed += 1
        return True


class _FakeReminders:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def on_context_signal(self, *, signal_type: str, target: str) -> list[Any]:
        self.calls.append((signal_type, target))
        return ["rem_1", "rem_2"]


class _FakeRoutines:
    def __init__(self) -> None:
        self.notifications: list[list[Any]] = []
        self.sms: list[dict[str, Any]] = []
        self.missed_calls: list[dict[str, Any]] = []
        self.signals: list[dict[str, Any]] = []

    async def on_notifications_ingested(self, records: list[Any]) -> int:
        self.notifications.append(records)
        return len(records)

    async def on_sms_received(
        self,
        *,
        device_id: str,
        sender: str,
        body: str,
        received_at: datetime | None,
    ) -> int:
        self.sms.append(
            {"device_id": device_id, "sender": sender, "body": body, "received_at": received_at}
        )
        return 1

    async def on_missed_call(
        self,
        *,
        device_id: str,
        number: str,
        caller_name: str | None,
        occurred_at: datetime | None,
    ) -> int:
        self.missed_calls.append(
            {
                "device_id": device_id,
                "number": number,
                "caller_name": caller_name,
                "occurred_at": occurred_at,
            }
        )
        return 1

    async def on_context_signal(
        self,
        *,
        device_id: str,
        signal_type: str,
        target: str,
        occurred_at: datetime | None,
    ) -> int:
        self.signals.append(
            {
                "device_id": device_id,
                "signal_type": signal_type,
                "target": target,
                "occurred_at": occurred_at,
            }
        )
        return 3


class _FakeTraceLogger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def emit(self, event: str, **fields: Any) -> None:
        self.events.append((event, fields))


@pytest.mark.asyncio
async def test_device_event_ingress_fans_out_notifications_and_context_signals() -> None:
    auth = _FakeAuth(changed=True)
    runner = _FakeToolRunner()
    reminders = _FakeReminders()
    routines = _FakeRoutines()
    traces = _FakeTraceLogger()
    ingress = DeviceEventIngress(
        captured_notifications=_FakeNotificationStore(accepted=["rec_1"]),
        auth=auth,
        tool_runner=runner,
        reminders=reminders,
        routines=routines,
        trace_logger=traces,
    )

    notif_res = await ingress.ingest_notifications("dev_1", [])
    assert notif_res.accepted == 1
    assert auth.marked == [("dev_1", "android")]
    assert runner.refreshed == 1
    assert routines.notifications == [["rec_1"]]

    sig_res = await ingress.ingest_context_signal(
        device_id="dev_1",
        signal_type="geofence_enter",
        target="Home",
        occurred_at="2026-12-31T10:00:00Z",
    )
    assert sig_res.accepted is True
    assert sig_res.triggered_reminders == 2
    assert sig_res.triggered_routines == 3
    assert reminders.calls == [("geofence_enter", "Home")]
    assert routines.signals[0]["occurred_at"] is not None
    assert traces.events[0][0] == "context_signal.ingested"

    sms_res = await ingress.ingest_sms(
        device_id="dev_1",
        sender="+1555",
        body="OTP 1234",
        received_at="not-a-timestamp",
    )
    assert sms_res.triggered_routines == 1
    assert routines.sms[0]["received_at"] is None
