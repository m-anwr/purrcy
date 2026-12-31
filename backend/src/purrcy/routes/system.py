"""HTTP routes for System health/diagnostics and Paired Device authentication."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status

from purrcy import PROTOCOL_VERSION, __version__
from purrcy.auth import resolve_client_ip
from purrcy.contracts import (
    DeviceListResponse,
    DevicePruneResponse,
    DeviceRevokeResponse,
    DiagnosticsResponse,
    HealthResponse,
    PairRequest,
    RefreshRequest,
    TokenResponse,
)
from purrcy.runtime import PairedDeviceDep, RuntimeDep

router = APIRouter()


def _enforce_rate_limit(request: Request, runtime: RuntimeDep, bucket: str) -> None:
    client_ip = resolve_client_ip(request)
    retry_after = runtime.rate_limiter.check(f"{bucket}:{client_ip}")
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many authentication attempts. Try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )


@router.get(
    "/api/health",
    response_model=HealthResponse,
    operation_id="getHealth",
    tags=["system"],
)
async def get_health(request: Request) -> HealthResponse:
    runtime = getattr(request.app.state, "runtime", None)
    tier2_store = (
        runtime.tier2_store
        if runtime is not None
        else getattr(request.app.state, "tier2_store", None)
    )
    health_status = "ok"
    if tier2_store is not None and not tier2_store.is_open:
        health_status = "degraded"
    return HealthResponse(
        status=health_status,
        version=__version__,
        protocol_version=PROTOCOL_VERSION,
    )


@router.get(
    "/api/diagnostics",
    response_model=DiagnosticsResponse,
    operation_id="getDiagnostics",
    tags=["system"],
)
async def get_diagnostics(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> DiagnosticsResponse:
    return await runtime.get_diagnostics()


@router.post(
    "/api/auth/pair",
    response_model=TokenResponse,
    operation_id="pairDevice",
    tags=["auth"],
)
async def pair_device(
    body: PairRequest,
    request: Request,
    runtime: RuntimeDep,
) -> TokenResponse:
    _enforce_rate_limit(request, runtime, "pair")
    result = await runtime.auth.pair_device(
        code=body.code,
        device_name=body.device_name,
        platform=body.platform,
    )
    if body.platform == "android":
        await runtime.tool_runner.refresh_android_paired_status()
    return result


@router.post(
    "/api/auth/refresh",
    response_model=TokenResponse,
    operation_id="refreshTokens",
    tags=["auth"],
)
async def refresh_tokens(
    body: RefreshRequest,
    request: Request,
    runtime: RuntimeDep,
) -> TokenResponse:
    _enforce_rate_limit(request, runtime, "refresh")
    return await runtime.auth.refresh_tokens(refresh_token=body.refresh_token)


@router.get(
    "/api/auth/devices",
    response_model=DeviceListResponse,
    operation_id="listPairedDevices",
    tags=["auth"],
)
async def list_devices(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> DeviceListResponse:
    devices = await runtime.auth.list_devices()
    return DeviceListResponse(devices=devices)


@router.delete(
    "/api/auth/devices/revoked",
    response_model=DevicePruneResponse,
    operation_id="pruneRevokedDevices",
    tags=["auth"],
)
async def prune_revoked_devices(
    runtime: RuntimeDep,
    _caller_device_id: PairedDeviceDep,
) -> DevicePruneResponse:
    deleted_count = await runtime.auth.prune_revoked_devices()
    return DevicePruneResponse(deleted_count=deleted_count)


@router.delete(
    "/api/auth/devices/{device_id}",
    response_model=DeviceRevokeResponse,
    operation_id="revokePairedDevice",
    tags=["auth"],
)
async def revoke_device(
    device_id: str,
    runtime: RuntimeDep,
    _caller_device_id: PairedDeviceDep,
) -> DeviceRevokeResponse:
    revoked = await runtime.auth.revoke_device(device_id)
    if not revoked:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Paired Device not found.",
        )
    return DeviceRevokeResponse(device_id=device_id, revoked=True)
