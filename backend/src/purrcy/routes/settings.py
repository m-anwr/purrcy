"""HTTP routes for Providers, Model Settings, Timezone Settings, and Autonomy Settings."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from purrcy.autonomy import (
    add_standing_approval,
    get_autonomy_level,
    get_standing_approvals,
    remove_standing_approval,
    set_autonomy_level,
)
from purrcy.contracts import (
    AutonomySettingsResponse,
    AutonomySettingsUpdateRequest,
    CatalogRefreshResponse,
    ModelSettingsResponse,
    ModelSettingsUpdateRequest,
    ProviderCreateRequest,
    ProviderInfo,
    ProviderKeyUpdateRequest,
    ProviderListResponse,
    ProviderModelsResponse,
    ProviderVerifyRequest,
    ProviderVerifyResponse,
    SettingsUpdatedEvent,
    StandingApprovalItem,
    StandingApprovalRequest,
    TimezoneSettingsResponse,
    TimezoneSettingsUpdateRequest,
)
from purrcy.runtime import PairedDeviceDep, RuntimeDep
from purrcy.shell_policy import SAFE_COMMANDS
from purrcy.timestamps import (
    effective_timezone_label,
    format_local_timestamp,
    load_timezone_setting,
    save_timezone_setting,
)

router = APIRouter()


@router.get(
    "/api/providers",
    response_model=ProviderListResponse,
    operation_id="listProviders",
    tags=["providers"],
)
async def list_providers(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ProviderListResponse:
    return await runtime.providers.list_providers()


@router.post(
    "/api/providers",
    response_model=ProviderInfo,
    operation_id="createProvider",
    tags=["providers"],
)
async def create_provider(
    body: ProviderCreateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ProviderInfo:
    return await runtime.providers.create_provider(body)


@router.post(
    "/api/providers/catalog/refresh",
    response_model=CatalogRefreshResponse,
    operation_id="refreshProviderCatalog",
    tags=["providers"],
)
async def refresh_provider_catalog(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> CatalogRefreshResponse:
    return await runtime.providers.refresh_catalog()


@router.post(
    "/api/providers/verify",
    response_model=ProviderVerifyResponse,
    operation_id="verifyProviderDraft",
    tags=["providers"],
)
async def verify_provider_draft(
    body: ProviderVerifyRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ProviderVerifyResponse:
    return await runtime.providers.verify_provider_draft(body)


@router.put(
    "/api/providers/{provider_id}/key",
    response_model=ProviderInfo,
    operation_id="setProviderKey",
    tags=["providers"],
)
async def set_provider_key(
    provider_id: str,
    body: ProviderKeyUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ProviderInfo:
    return await runtime.providers.set_provider_key(provider_id, body)


@router.delete(
    "/api/providers/{provider_id}/key",
    response_model=ProviderInfo,
    operation_id="deleteProviderKey",
    tags=["providers"],
)
async def delete_provider_key(
    provider_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ProviderInfo:
    return await runtime.providers.delete_provider_key(provider_id)


@router.post(
    "/api/providers/{provider_id}/verify",
    response_model=ProviderVerifyResponse,
    operation_id="verifyProvider",
    tags=["providers"],
)
async def verify_provider(
    provider_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
    body: ProviderVerifyRequest | None = None,
) -> ProviderVerifyResponse:
    return await runtime.providers.verify_provider(provider_id, body or ProviderVerifyRequest())


@router.get(
    "/api/providers/{provider_id}/models",
    response_model=ProviderModelsResponse,
    operation_id="listProviderModels",
    tags=["providers"],
)
async def list_provider_models(
    provider_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
    refresh: Annotated[bool, Query()] = False,
) -> ProviderModelsResponse:
    return await runtime.providers.list_provider_models(provider_id, refresh=refresh)


@router.get(
    "/api/settings/model",
    response_model=ModelSettingsResponse,
    operation_id="getModelSettings",
    tags=["settings"],
)
async def get_model_settings(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ModelSettingsResponse:
    return await runtime.providers.get_model_settings()


@router.put(
    "/api/settings/model",
    response_model=ModelSettingsResponse,
    operation_id="updateModelSettings",
    tags=["settings"],
)
async def update_model_settings(
    body: ModelSettingsUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ModelSettingsResponse:
    return await runtime.providers.update_model_settings(body)


@router.get(
    "/api/settings/timezone",
    response_model=TimezoneSettingsResponse,
    operation_id="getTimezoneSettings",
    tags=["settings"],
)
async def get_timezone_settings(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> TimezoneSettingsResponse:
    tz_name, updated_at = await load_timezone_setting(runtime.db)
    return TimezoneSettingsResponse(
        timezone=tz_name,
        effective_timezone=effective_timezone_label(),
        current_local_time=format_local_timestamp().strip("[]"),
        updated_at=updated_at,
    )


@router.put(
    "/api/settings/timezone",
    response_model=TimezoneSettingsResponse,
    operation_id="updateTimezoneSettings",
    tags=["settings"],
)
async def update_timezone_settings(
    body: TimezoneSettingsUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> TimezoneSettingsResponse:
    updated_at = await save_timezone_setting(runtime.db, body.timezone)
    await runtime.ws_manager.broadcast_json(
        SettingsUpdatedEvent(type="settings.updated", scope="timezone").model_dump(mode="json")
    )
    return TimezoneSettingsResponse(
        timezone=body.timezone,
        effective_timezone=effective_timezone_label(),
        current_local_time=format_local_timestamp().strip("[]"),
        updated_at=updated_at,
    )


async def _build_autonomy_response(
    runtime: RuntimeDep,
    *,
    level_override: str | None = None,
    updated_at_override: str | None = None,
) -> AutonomySettingsResponse:
    if level_override is None or updated_at_override is None:
        level, updated_at = await get_autonomy_level(runtime.db)
    else:
        level, updated_at = level_override, updated_at_override
    return AutonomySettingsResponse(
        level=level,  # type: ignore[arg-type]
        scratch_dir=str(runtime.tool_runner.scratch_dir),
        builtin_safe_commands=sorted(SAFE_COMMANDS),
        standing_approvals=await get_standing_approvals(runtime.db),
        config_allowlist_prefixes=runtime.tool_runner.config_allowlist_prefixes,
        updated_at=updated_at,
    )


@router.get(
    "/api/settings/autonomy",
    response_model=AutonomySettingsResponse,
    operation_id="getAutonomySettings",
    tags=["settings"],
)
async def get_autonomy_settings(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> AutonomySettingsResponse:
    return await _build_autonomy_response(runtime)


@router.put(
    "/api/settings/autonomy",
    response_model=AutonomySettingsResponse,
    operation_id="updateAutonomySettings",
    tags=["settings"],
)
async def update_autonomy_settings(
    body: AutonomySettingsUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> AutonomySettingsResponse:
    updated_at = await set_autonomy_level(runtime.db, body.level)
    await runtime.tool_runner.refresh_autonomy_level()
    await runtime.ws_manager.broadcast_json(
        SettingsUpdatedEvent(type="settings.updated", scope="autonomy").model_dump(mode="json")
    )
    return await _build_autonomy_response(
        runtime, level_override=body.level, updated_at_override=updated_at
    )


@router.post(
    "/api/settings/autonomy/standing-approvals",
    response_model=AutonomySettingsResponse,
    operation_id="addStandingApproval",
    tags=["settings"],
)
async def add_standing_approval_endpoint(
    body: StandingApprovalRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> AutonomySettingsResponse:
    await add_standing_approval(
        runtime.db, StandingApprovalItem(kind=body.kind, value=body.value.strip())
    )
    await runtime.tool_runner.refresh_autonomy_level()
    await runtime.ws_manager.broadcast_json(
        SettingsUpdatedEvent(type="settings.updated", scope="autonomy").model_dump(mode="json")
    )
    return await _build_autonomy_response(runtime)


@router.delete(
    "/api/settings/autonomy/standing-approvals",
    response_model=AutonomySettingsResponse,
    operation_id="removeStandingApproval",
    tags=["settings"],
)
async def remove_standing_approval_endpoint(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
    kind: Annotated[str, Query()],
    value: Annotated[str, Query()],
) -> AutonomySettingsResponse:
    await remove_standing_approval(runtime.db, kind, value)
    await runtime.tool_runner.refresh_autonomy_level()
    await runtime.ws_manager.broadcast_json(
        SettingsUpdatedEvent(type="settings.updated", scope="autonomy").model_dump(mode="json")
    )
    return await _build_autonomy_response(runtime)
