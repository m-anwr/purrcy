"""Thin HTTP route adapters for Web Push subscriptions and settings."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from purrcy.contracts import (
    Notification,
    PushSettingsResponse,
    PushSettingsUpdateRequest,
    PushSubscriptionRequest,
    PushSubscriptionResponse,
    PushVapidKeyResponse,
    SettingsUpdatedEvent,
)
from purrcy.push import PushEndpointError, PushSubscriptionMissingError
from purrcy.runtime import PairedDeviceDep, RuntimeDep

router = APIRouter(tags=["push"])


@router.get(
    "/api/push/vapid-key",
    response_model=PushVapidKeyResponse,
    operation_id="getPushVapidKey",
)
async def get_push_vapid_key(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> PushVapidKeyResponse:
    if not runtime.config.push.enabled:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Web Push is disabled on this Host Node."
        )
    return await runtime.push.ensure_vapid_keys()


@router.put(
    "/api/push/subscription",
    response_model=PushSubscriptionResponse,
    operation_id="registerPushSubscription",
)
async def register_push_subscription(
    body: PushSubscriptionRequest,
    runtime: RuntimeDep,
    device_id: PairedDeviceDep,
) -> PushSubscriptionResponse:
    try:
        await runtime.push.upsert_subscription(
            device_id=device_id,
            endpoint=body.endpoint,
            p256dh=body.p256dh,
            auth=body.auth,
            user_agent=body.user_agent,
        )
    except PushEndpointError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return PushSubscriptionResponse(device_id=device_id, registered=True)


@router.delete(
    "/api/push/subscription",
    response_model=PushSubscriptionResponse,
    operation_id="deletePushSubscription",
)
async def delete_push_subscription(
    runtime: RuntimeDep,
    device_id: PairedDeviceDep,
) -> PushSubscriptionResponse:
    deleted = await runtime.push.delete_subscription(device_id)
    return PushSubscriptionResponse(device_id=device_id, registered=deleted)


@router.post(
    "/api/push/test",
    response_model=Notification,
    operation_id="sendTestPush",
)
async def send_test_push(
    runtime: RuntimeDep,
    device_id: PairedDeviceDep,
) -> Notification:
    try:
        return await runtime.push.send_test(device_id)
    except PushSubscriptionMissingError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.get(
    "/api/push/settings",
    response_model=PushSettingsResponse,
    operation_id="getPushSettings",
)
async def get_push_settings(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> PushSettingsResponse:
    return await runtime.push.get_settings()


@router.put(
    "/api/push/settings",
    response_model=PushSettingsResponse,
    operation_id="updatePushSettings",
)
async def update_push_settings(
    body: PushSettingsUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> PushSettingsResponse:
    settings = await runtime.push.update_settings(body)
    await runtime.ws_manager.broadcast_json(
        SettingsUpdatedEvent(type="settings.updated", scope="push").model_dump(mode="json")
    )
    return settings
