"""Typed HostNodeRuntime and DeviceEventIngress seam (FastAPI Annotated Depends pattern)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Protocol

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from purrcy.contracts import (
    CapturedNotificationIngestItem,
    CapturedNotificationIngestResponse,
    DeviceEventIngestResponse,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from purrcy.attachments import AttachmentStore
    from purrcy.auth import AuthService, SlidingWindowRateLimiter
    from purrcy.background_tasks import BackgroundTaskManager
    from purrcy.captured_notifications import CapturedNotificationStore
    from purrcy.config import HostConfig
    from purrcy.contracts import DiagnosticsResponse
    from purrcy.db import Database
    from purrcy.mcp_servers import McpServerService
    from purrcy.memory import RollingSummaryService
    from purrcy.mini_apps import MiniAppService
    from purrcy.paths import HostPaths
    from purrcy.providers import ProviderSettingsService
    from purrcy.push import PushService
    from purrcy.reminders import ReminderService
    from purrcy.routines import RoutineService
    from purrcy.saved_places import SavedPlaceService
    from purrcy.skills import SkillManager
    from purrcy.tier2_memory import QdrantTier2MemoryStore
    from purrcy.tools import LocalToolRunner
    from purrcy.traces import StructuredTraceLogger, TurnTraceService
    from purrcy.turns import TurnOrchestrator
    from purrcy.ws import ConnectionManager

_bearer_scheme = HTTPBearer(auto_error=False)


class _NotificationStoreProto(Protocol):
    async def ingest_batch_with_accepted(
        self,
        device_id: str,
        items: list[CapturedNotificationIngestItem],
    ) -> tuple[CapturedNotificationIngestResponse, list[Any]]:
        ...


class _AuthPlatformProto(Protocol):
    async def mark_device_platform(self, device_id: str, platform: str) -> bool:
        ...


class _AndroidStatusRefresher(Protocol):
    async def refresh_android_paired_status(self) -> bool:
        ...


class _ReminderSignalSink(Protocol):
    async def on_context_signal(
        self, *, signal_type: str, target: str
    ) -> list[Any]:
        ...


class _RoutineEventSink(Protocol):
    async def on_notifications_ingested(self, records: list[Any]) -> int:
        ...

    async def on_sms_received(
        self,
        *,
        device_id: str,
        sender: str,
        body: str,
        received_at: datetime | None,
    ) -> int:
        ...

    async def on_missed_call(
        self,
        *,
        device_id: str,
        number: str,
        caller_name: str | None,
        occurred_at: datetime | None,
    ) -> int:
        ...

    async def on_context_signal(
        self,
        *,
        device_id: str,
        signal_type: str,
        target: str,
        occurred_at: datetime | None,
    ) -> int:
        ...


class _TraceEmitter(Protocol):
    def emit(self, event: str, **fields: Any) -> None:
        ...


def _parse_iso_timestamp(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


class DeviceEventIngress:
    """Deep module owning inbound Paired Device event validation and cross-module fan-out."""

    def __init__(
        self,
        *,
        captured_notifications: _NotificationStoreProto,
        auth: _AuthPlatformProto,
        tool_runner: _AndroidStatusRefresher,
        reminders: _ReminderSignalSink | None = None,
        routines: _RoutineEventSink | None = None,
        trace_logger: _TraceEmitter | None = None,
    ) -> None:
        self._captured_notifications = captured_notifications
        self._auth = auth
        self._tool_runner = tool_runner
        self._reminders = reminders
        self._routines = routines
        self._trace_logger = trace_logger

    async def ingest_notifications(
        self,
        device_id: str,
        notifications: list[CapturedNotificationIngestItem],
    ) -> CapturedNotificationIngestResponse:
        result, accepted_records = await self._captured_notifications.ingest_batch_with_accepted(
            device_id, notifications
        )
        if await self._auth.mark_device_platform(device_id, "android"):
            await self._tool_runner.refresh_android_paired_status()
        if accepted_records and self._routines is not None:
            await self._routines.on_notifications_ingested(accepted_records)
        return result

    async def ingest_sms(
        self,
        *,
        device_id: str,
        sender: str,
        body: str,
        received_at: str | None,
    ) -> DeviceEventIngestResponse:
        triggered = 0
        if self._routines is not None:
            triggered = await self._routines.on_sms_received(
                device_id=device_id,
                sender=sender,
                body=body,
                received_at=_parse_iso_timestamp(received_at),
            )
        return DeviceEventIngestResponse(accepted=True, triggered_routines=triggered)

    async def ingest_missed_call(
        self,
        *,
        device_id: str,
        number: str,
        caller_name: str | None,
        occurred_at: str | None,
    ) -> DeviceEventIngestResponse:
        triggered = 0
        if self._routines is not None:
            triggered = await self._routines.on_missed_call(
                device_id=device_id,
                number=number,
                caller_name=caller_name,
                occurred_at=_parse_iso_timestamp(occurred_at),
            )
        return DeviceEventIngestResponse(accepted=True, triggered_routines=triggered)

    async def ingest_context_signal(
        self,
        *,
        device_id: str,
        signal_type: str,
        target: str,
        occurred_at: str | None,
    ) -> DeviceEventIngestResponse:
        parsed_at = _parse_iso_timestamp(occurred_at)
        triggered_reminders = 0
        if self._reminders is not None:
            fired = await self._reminders.on_context_signal(
                signal_type=signal_type,
                target=target,
            )
            triggered_reminders = len(fired)
        triggered_routines = 0
        if self._routines is not None:
            triggered_routines = await self._routines.on_context_signal(
                device_id=device_id,
                signal_type=signal_type,
                target=target,
                occurred_at=parsed_at,
            )
        if self._trace_logger is not None:
            self._trace_logger.emit(
                "context_signal.ingested",
                device_id=device_id,
                signal_type=signal_type,
                target=target,
                triggered_routines=triggered_routines,
                triggered_reminders=triggered_reminders,
            )
        return DeviceEventIngestResponse(
            accepted=True,
            triggered_routines=triggered_routines,
            triggered_reminders=triggered_reminders,
        )


@dataclass(slots=True)
class HostNodeRuntime:
    """Typed composition container for Host Node runtime modules."""

    auth: AuthService
    config: HostConfig
    db: Database
    paths: HostPaths
    rate_limiter: SlidingWindowRateLimiter
    ws_manager: ConnectionManager
    turns: TurnOrchestrator
    traces: TurnTraceService
    attachments: AttachmentStore
    background_tasks: BackgroundTaskManager
    tier2_store: QdrantTier2MemoryStore
    rolling_summary: RollingSummaryService
    skill_manager: SkillManager
    mcp_servers: McpServerService
    providers: ProviderSettingsService
    captured_notifications: CapturedNotificationStore
    tool_runner: LocalToolRunner
    saved_places: SavedPlaceService
    push: PushService
    mini_apps: MiniAppService
    reminders: ReminderService
    routines: RoutineService
    trace_logger: StructuredTraceLogger
    event_ingress: DeviceEventIngress
    get_diagnostics: Callable[[], Awaitable[DiagnosticsResponse]]


def get_runtime(request: Request) -> HostNodeRuntime:
    """FastAPI dependency returning the typed HostNodeRuntime from app state."""
    runtime: HostNodeRuntime = request.app.state.runtime
    return runtime


async def require_paired_device_dep(
    runtime: Annotated[HostNodeRuntime, Depends(get_runtime)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
) -> str:
    """Authenticate an HTTP request via Bearer JWT using the typed HostNodeRuntime."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer authorization token.",
        )
    return await runtime.auth.verify_access_token(credentials.credentials)


RuntimeDep = Annotated[HostNodeRuntime, Depends(get_runtime)]
PairedDeviceDep = Annotated[str, Depends(require_paired_device_dep)]
