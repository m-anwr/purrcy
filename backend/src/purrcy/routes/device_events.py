"""Thin HTTP route adapters for inbound Paired Device events."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from purrcy.contracts import (
    CapturedNotificationIngestRequest,
    CapturedNotificationIngestResponse,
    ContextSignalIngestRequest,
    DeviceEventIngestResponse,
    DeviceMissedCallEventRequest,
    DeviceSmsEventRequest,
)
from purrcy.runtime import PairedDeviceDep, RuntimeDep

router = APIRouter(tags=["device"])


@router.post(
    "/api/device/notifications/ingest",
    response_model=CapturedNotificationIngestResponse,
    operation_id="ingestCapturedNotifications",
)
async def ingest_captured_notifications(
    body: CapturedNotificationIngestRequest,
    runtime: RuntimeDep,
    device_id: PairedDeviceDep,
) -> CapturedNotificationIngestResponse:
    try:
        return await runtime.event_ingress.ingest_notifications(device_id, body.notifications)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.post(
    "/api/device/events/sms",
    response_model=DeviceEventIngestResponse,
    operation_id="ingestDeviceSmsEvent",
)
async def ingest_device_sms_event(
    body: DeviceSmsEventRequest,
    runtime: RuntimeDep,
    device_id: PairedDeviceDep,
) -> DeviceEventIngestResponse:
    return await runtime.event_ingress.ingest_sms(
        device_id=device_id,
        sender=body.sender,
        body=body.body,
        received_at=body.received_at,
    )


@router.post(
    "/api/device/events/missed-call",
    response_model=DeviceEventIngestResponse,
    operation_id="ingestDeviceMissedCallEvent",
)
async def ingest_device_missed_call_event(
    body: DeviceMissedCallEventRequest,
    runtime: RuntimeDep,
    device_id: PairedDeviceDep,
) -> DeviceEventIngestResponse:
    return await runtime.event_ingress.ingest_missed_call(
        device_id=device_id,
        number=body.number,
        caller_name=body.caller_name,
        occurred_at=body.occurred_at,
    )


@router.post(
    "/api/device/events/context-signal",
    response_model=DeviceEventIngestResponse,
    operation_id="ingestDeviceContextSignal",
)
async def ingest_device_context_signal(
    body: ContextSignalIngestRequest,
    runtime: RuntimeDep,
    device_id: PairedDeviceDep,
) -> DeviceEventIngestResponse:
    return await runtime.event_ingress.ingest_context_signal(
        device_id=device_id,
        signal_type=body.signal_type,
        target=body.target,
        occurred_at=body.occurred_at,
    )
