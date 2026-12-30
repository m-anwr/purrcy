"""FastAPI Host Node application factory and lifespan management."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from typing import Annotated, Any, cast

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from purrcy import PROTOCOL_VERSION, __version__
from purrcy.admin_ipc import AdminSocketServer
from purrcy.approvals import ApprovalCoordinator
from purrcy.attachments import MAX_UPLOAD_BYTES, AttachmentError, AttachmentStore
from purrcy.auth import (
    AuthService,
    SlidingWindowRateLimiter,
    is_origin_allowed,
    resolve_client_ip,
)
from purrcy.autonomy import (
    add_standing_approval,
    ensure_scratch_dir,
    get_autonomy_level,
    get_standing_approvals,
    remove_standing_approval,
    set_autonomy_level,
)
from purrcy.background_tasks import BackgroundTaskManager
from purrcy.browser_handoff import CLI_LOGIN_LEASE_OWNER, ProductionHeadedBrowserLauncher
from purrcy.browser_screenshots import (
    parse_stored_screenshot_meta,
    resolve_screenshot_file,
)
from purrcy.captured_notifications import CapturedNotificationStore
from purrcy.config import HostConfig, load_config_readonly, load_or_create_config
from purrcy.contracts import (
    AttachmentItem,
    AttachmentLibraryResponse,
    AutonomySettingsResponse,
    AutonomySettingsUpdateRequest,
    BackgroundTaskCancelResponse,
    BackgroundTaskListResponse,
    BackgroundTaskStatus,
    BackgroundTaskTraceResponse,
    CapturedNotificationIngestRequest,
    CapturedNotificationIngestResponse,
    ContextSignalIngestRequest,
    DeviceEventIngestResponse,
    DeviceListResponse,
    DeviceMissedCallEventRequest,
    DevicePruneResponse,
    DeviceRevokeResponse,
    DeviceSmsEventRequest,
    DiagnosticsResponse,
    ExtensionOperationResponse,
    ExtensionsListResponse,
    HealthResponse,
    IngressDiagnostics,
    McpAutoApproveRequest,
    McpEnabledRequest,
    McpEnvVarStatus,
    McpSecretRequest,
    McpServerExtensionItem,
    MemoryCategory,
    MemoryEntryItem,
    MemoryListResponse,
    MemoryUpdateRequest,
    MiniAppCreateRequest,
    MiniAppDeleteResponse,
    MiniAppListResponse,
    MiniAppRecord,
    MiniAppStateUpdateRequest,
    MiniAppUpdateRequest,
    ModelSettingsResponse,
    ModelSettingsUpdateRequest,
    Notification,
    PairRequest,
    ProviderCreateRequest,
    ProviderInfo,
    ProviderKeyUpdateRequest,
    ProviderListResponse,
    ProviderModelsResponse,
    ProviderVerifyRequest,
    ProviderVerifyResponse,
    PushSettingsResponse,
    PushSettingsUpdateRequest,
    PushSubscriptionRequest,
    PushSubscriptionResponse,
    PushVapidKeyResponse,
    RefreshRequest,
    ReminderCompleteRequest,
    ReminderCreateRequest,
    ReminderDeleteResponse,
    ReminderListResponse,
    ReminderRecord,
    ReminderSnoozeRequest,
    ReminderUpdateRequest,
    RollingSummaryResponse,
    SavedPlaceCreateRequest,
    SavedPlaceRecord,
    SavedPlaceUpdateRequest,
    SettingsUpdatedEvent,
    SkillDisabledRequest,
    SkillExtensionItem,
    StandingApprovalItem,
    StandingApprovalRequest,
    TimelineResponse,
    TimezoneSettingsResponse,
    TimezoneSettingsUpdateRequest,
    TokenResponse,
    TurnTraceResponse,
    attach_ws_schemas_to_openapi,
)
from purrcy.db import Database
from purrcy.deps import HostNodeDeps, build_production_deps
from purrcy.device_tools import DeviceToolDispatcher
from purrcy.diagnostics import collect_diagnostics
from purrcy.ingress import discover_ingress
from purrcy.lock import InstanceLock
from purrcy.mcp_client import (
    PLAYWRIGHT_SERVER_NAME,
    WEB_RENDERER_SERVER_NAME,
    BrowserLeaseManager,
    McpClientManager,
    McpClientManagerProtocol,
    build_playwright_server_config,
    build_web_renderer_server_config,
)
from purrcy.mcp_servers import McpServerService
from purrcy.memory import RollingSummaryService
from purrcy.mini_apps import MiniAppNotFoundError, MiniAppService, MiniAppValidationError
from purrcy.paths import HostPaths, resolve_paths
from purrcy.providers import ProviderSettingsService
from purrcy.push import PushEndpointError, PushService, PushSubscriptionMissingError
from purrcy.quarantined_reader import QuarantinedReader
from purrcy.reminders import ReminderNotFoundError, ReminderService, ReminderValidationError
from purrcy.routines import RoutineBusyError, RoutineEnabledRequest, RoutineService, RoutineSnapshot
from purrcy.saved_places import (
    SavedPlaceNotFoundError,
    SavedPlaceService,
    SavedPlaceValidationError,
)
from purrcy.secrets import SecretStoreError
from purrcy.shell_policy import SAFE_COMMANDS
from purrcy.skills import SkillInstallError, SkillManager
from purrcy.tier2_memory import QdrantTier2MemoryStore, Tier2MemoryExtractor, Tier2MemoryStore
from purrcy.timestamps import (
    effective_timezone_label,
    format_local_timestamp,
    load_timezone_setting,
    save_timezone_setting,
)
from purrcy.tools import LocalToolRunner
from purrcy.traces import StructuredTraceLogger, TurnTraceService
from purrcy.turns import TurnOrchestrator
from purrcy.watched_folders import WatchedFolderService
from purrcy.web_access import McpWebRenderer, WebAccess
from purrcy.ws import ConnectionManager, handle_agent_websocket

_bearer_scheme = HTTPBearer(auto_error=False)


async def require_paired_device(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
) -> str:
    """Authenticate an HTTP request via Bearer JWT and return the active device_id."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Bearer authorization token.",
        )
    auth: AuthService = request.app.state.auth
    return await auth.verify_access_token(credentials.credentials)


def _enforce_rate_limit(request: Request, bucket: str) -> None:
    limiter: SlidingWindowRateLimiter = request.app.state.rate_limiter
    client_ip = resolve_client_ip(request)
    retry_after = limiter.check(f"{bucket}:{client_ip}")
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many authentication attempts. Try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )


def create_app(deps: HostNodeDeps | None = None) -> FastAPI:
    """Create the FastAPI Host Node application with injectable dependencies."""
    resolved_deps = build_production_deps() if deps is None else deps

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        paths: HostPaths = resolve_paths(resolved_deps.env)
        paths.ensure_dirs()

        lock = InstanceLock(paths.lock_file)
        lock.acquire()
        started_monotonic = time.monotonic()
        db = Database(paths.db_file)
        admin_server: AdminSocketServer | None = None
        turns: TurnOrchestrator | None = None
        approvals: ApprovalCoordinator | None = None
        push_service: PushService | None = None
        background_tasks: BackgroundTaskManager | None = None
        routines: RoutineService | None = None
        reminders: ReminderService | None = None
        mcp_client: McpClientManagerProtocol | None = None
        browser_lease: BrowserLeaseManager | None = None
        rolling_summary: RollingSummaryService | None = None
        tier2_store: QdrantTier2MemoryStore | None = None
        tier2_extractor: Tier2MemoryExtractor | None = None
        warmup_task: asyncio.Task[None] | None = None
        trace_logger: StructuredTraceLogger | None = None
        retention_task: asyncio.Task[None] | None = None
        ws_manager = ConnectionManager()
        try:
            config: HostConfig = load_or_create_config(paths.config_file, env=resolved_deps.env)
            await db.open()
            trace_logger = StructuredTraceLogger(
                log_file=paths.logs_dir / "host-node.jsonl",
                to_file=config.logging.to_file,
                level=config.logging.level,
            )
            traces = TurnTraceService(
                db=db,
                trace_logger=trace_logger,
                browser_traces_dir=paths.browser_traces_dir,
                screenshot_retention_days=config.browser.trace_screenshot_retention_days,
                screenshot_max_mb=config.browser.trace_screenshot_max_mb,
            )
            await traces.prune_expired_traces(config.memory.trace_retention_days)

            async def _retention_loop() -> None:
                while True:
                    await asyncio.sleep(24 * 60 * 60)
                    with suppress(Exception):
                        await traces.prune_expired_traces(config.memory.trace_retention_days)

            if (
                config.memory.trace_retention_days > 0
                or config.browser.trace_screenshot_retention_days > 0
            ):
                retention_task = asyncio.create_task(_retention_loop())

            push = PushService(
                db=db,
                secret_store=resolved_deps.secret_store,
                ws_manager=ws_manager,
                config=config.push,
                transport=resolved_deps.push_transport,
                trace_logger=trace_logger,
            )
            push_service = push

            async def _on_device_revoked(device_id: str) -> None:
                await ws_manager.disconnect_device(device_id)
                await push.delete_subscription(device_id)
                if hasattr(app.state, "captured_notifications"):
                    await app.state.captured_notifications.delete_device(device_id)
                if hasattr(app.state, "tool_runner"):
                    await app.state.tool_runner.refresh_android_paired_status()

            auth = AuthService(
                db=db,
                secret_store=resolved_deps.secret_store,
                on_device_revoked=_on_device_revoked,
            )
            auth.ensure_signing_key()
            rolling_summary = RollingSummaryService(
                db=db,
                llm_router=resolved_deps.llm_router,
                trace_logger=trace_logger,
            )
            rolling_summary.start()

            tier2_store = QdrantTier2MemoryStore(
                qdrant_dir=paths.qdrant_dir,
                embedder=resolved_deps.embedder,
                embedding_model_name=config.memory.embedding_model,
                trace_logger=trace_logger,
            )
            await tier2_store.open()

            tier2_extractor = Tier2MemoryExtractor(
                db=db,
                store=tier2_store,
                llm_router=resolved_deps.llm_router,
                trace_logger=trace_logger,
            )
            tier2_extractor.start()
            await load_timezone_setting(db)

            async def _warmup_embedder() -> None:
                warmup_fn: Any = getattr(resolved_deps.embedder, "warmup", None)
                if callable(warmup_fn):
                    with suppress(Exception):
                        await cast(Any, warmup_fn)()
                        await tier2_store.ensure_embedding_index()

            if callable(getattr(resolved_deps.embedder, "warmup", None)):
                warmup_task = asyncio.create_task(_warmup_embedder())

            browser_lease = BrowserLeaseManager()
            mcp_client = resolved_deps.mcp_client_manager or McpClientManager(
                browser_config=config.browser,
                browser_lease=browser_lease,
            )
            if config.browser.enabled and not mcp_client.is_registered(PLAYWRIGHT_SERVER_NAME):
                pw_cfg = build_playwright_server_config(paths, config, env=resolved_deps.env)
                if pw_cfg is not None:
                    mcp_client.register_server(pw_cfg)
            if (
                config.web.enabled
                and config.web.tier3_enabled
                and not mcp_client.is_registered(WEB_RENDERER_SERVER_NAME)
            ):
                web_cfg = build_web_renderer_server_config(paths, config, env=resolved_deps.env)
                if web_cfg is not None:
                    mcp_client.register_server(web_cfg)
            web_renderer = (
                McpWebRenderer(mcp_client)
                if (
                    config.web.enabled
                    and config.web.tier3_enabled
                    and mcp_client.is_registered(WEB_RENDERER_SERVER_NAME)
                )
                else None
            )
            web_access = WebAccess(
                config=config.web,
                browser_config=config.browser,
                db=db,
                renderer=web_renderer,
            )
            headed_browser_launcher = (
                resolved_deps.headed_browser_launcher or ProductionHeadedBrowserLauncher()
            )
            mcp_servers = McpServerService(
                db,
                mcp_client,
                secret_store=resolved_deps.secret_store,
                enabled=config.mcp.enabled,
            )
            if config.mcp.enabled:
                await mcp_servers.initialize()
            app.state.mcp_servers = mcp_servers
            skill_manager = SkillManager(paths.skills_dir)
            if config.skills.enabled:
                skill_manager.seed_bundled()
            app.state.skill_manager = skill_manager
            captured_notifications = CapturedNotificationStore(db)
            app.state.captured_notifications = captured_notifications
            saved_places = SavedPlaceService(db)
            app.state.saved_places = saved_places
            device_tool_dispatcher = DeviceToolDispatcher(db, ws_manager)
            app.state.device_tool_dispatcher = device_tool_dispatcher
            tool_runner = LocalToolRunner(
                db=db,
                config=config.tools,
                mcp_client=mcp_client,
                browser_lease=browser_lease,
                browser_config=config.browser,
                browser_traces_dir=paths.browser_traces_dir,
                llm_router=resolved_deps.llm_router,
                headed_browser_launcher=headed_browser_launcher,
                paths=paths,
                env=resolved_deps.env,
                web_config=config.web,
                web_access=web_access,
                skills_config=config.skills,
                skill_manager=skill_manager,
                mcp_config=config.mcp,
                mcp_servers=mcp_servers,
                captured_notifications=captured_notifications,
                device_tool_dispatcher=device_tool_dispatcher,
            )
            ensure_scratch_dir(tool_runner.scratch_dir)
            await tool_runner.refresh_autonomy_level()
            await tool_runner.refresh_android_paired_status()
            app.state.tool_runner = tool_runner

            approvals = ApprovalCoordinator(
                ws_manager=ws_manager,
                default_turn_timeout_seconds=resolved_deps.approval_timeout_seconds,
            )
            quarantined_reader = QuarantinedReader(resolved_deps.llm_router)
            app.state.quarantined_reader = quarantined_reader
            background_tasks = BackgroundTaskManager(
                db=db,
                ws_manager=ws_manager,
                config=config,
                llm_router=resolved_deps.llm_router,
                approvals=approvals,
                tier2_store=tier2_store,
                tool_runner=tool_runner,
                browser_lease=browser_lease,
                browser_traces_dir=paths.browser_traces_dir,
                trace_logger=trace_logger,
                quarantined_reader=quarantined_reader,
            )
            await background_tasks.reconcile_interrupted_on_startup()
            attachments = AttachmentStore(db, paths.attachments_dir)
            app.state.attachments = attachments
            turns = TurnOrchestrator(
                db=db,
                llm_router=resolved_deps.llm_router,
                ws_manager=ws_manager,
                config=config,
                approval_timeout_seconds=resolved_deps.approval_timeout_seconds,
                approvals=approvals,
                background_tasks=background_tasks,
                tool_runner=tool_runner,
                browser_lease=browser_lease,
                trace_logger=trace_logger,
                rolling_summary=rolling_summary,
                tier2_store=tier2_store,
                tier2_extractor=tier2_extractor,
                attachments=attachments,
            )
            approvals.set_on_approval_opened(push.notify_approval_opened)
            background_tasks.set_on_task_failed(
                lambda task_id, title, status, error: push.notify_task_failed(
                    task_id=task_id, title=title, status=status, error_message=error
                )
            )
            turns.set_on_final_assistant_message(
                lambda item, task_ids: push.notify_turn_message(item, reactive_task_ids=task_ids)
            )
            turns.set_on_routine_report(push.notify_routine_report)
            routines = RoutineService(
                db,
                background_tasks,
                scratch_dir=tool_runner.scratch_dir,
                now=resolved_deps.routine_clock,
                notify_failure=push.notify_routine_failure,
            )
            turns.set_routines(routines)
            reminders = ReminderService(
                db,
                broadcast=ws_manager.broadcast_json,
                notify_due=push.notify_reminder_due,
                now=resolved_deps.reminder_clock,
            )
            turns.set_reminders(reminders)
            background_tasks.set_reminders(reminders)
            mini_apps = MiniAppService(db, broadcast=ws_manager.broadcast_json)
            turns.set_mini_apps(mini_apps)
            background_tasks.set_mini_apps(mini_apps)
            app.state.routines = routines
            app.state.reminders = reminders
            app.state.mini_apps = mini_apps
            app.state.push = push

            async def _broadcast_settings_update(event: SettingsUpdatedEvent) -> None:
                await ws_manager.broadcast_json(event.model_dump(mode="json"))

            providers = ProviderSettingsService(
                db=db,
                secret_store=resolved_deps.secret_store,
                llm_router=resolved_deps.llm_router,
                config=config,
                discovery=resolved_deps.provider_discovery,
                on_settings_updated=_broadcast_settings_update,
            )
            await providers.initialize()
            rate_limiter = SlidingWindowRateLimiter()

            async def _get_ingress() -> IngressDiagnostics:
                if resolved_deps.ingress_probe is not None:
                    return await resolved_deps.ingress_probe(config)
                return await discover_ingress(config, env=resolved_deps.env)

            async def _get_diagnostics() -> DiagnosticsResponse:
                return await collect_diagnostics(
                    started_monotonic=started_monotonic,
                    config=config,
                    paths=paths,
                    db=db,
                    tier2_store=tier2_store,
                    tier2_extractor=tier2_extractor,
                    rolling_summary=rolling_summary,
                    embedder=resolved_deps.embedder,
                    secret_store=resolved_deps.secret_store,
                    providers=providers,
                    ingress_probe=resolved_deps.ingress_probe,
                    env=resolved_deps.env,
                    browser_active_lease_owner=browser_lease.active_owner,
                    browser_live_status=(
                        "handed_off"
                        if (
                            approvals.has_active_headed_handoff
                            or browser_lease.active_owner == CLI_LOGIN_LEASE_OWNER
                        )
                        else ("running" if mcp_client.is_running(PLAYWRIGHT_SERVER_NAME) else None)
                    ),
                    web_access=web_access,
                    skill_manager=skill_manager,
                    mcp_servers=mcp_servers,
                )

            async def _acquire_browser_lease(owner: str, stop_headless: bool) -> dict[str, Any]:
                if not browser_lease.acquire(owner):
                    active_owner = browser_lease.active_owner or "unknown"
                    return {
                        "ok": False,
                        "error": (
                            f"Browser is currently in use by '{active_owner}'. "
                            "Wait for it to finish before running 'purrcy browser login'."
                        ),
                        "active_owner": active_owner,
                    }
                if stop_headless and mcp_client.is_running(PLAYWRIGHT_SERVER_NAME):
                    await mcp_client.close_server(PLAYWRIGHT_SERVER_NAME)
                return {"ok": True, "owner": owner}

            async def _release_browser_lease(owner: str) -> dict[str, Any]:
                released = browser_lease.release(owner)
                return {"ok": True, "released": released}

            async def _reset_push_keys() -> dict[str, Any]:
                deleted = await push.reset_keys()
                return {"ok": True, "deleted_subscriptions": deleted}

            admin_server = AdminSocketServer(
                sock_path=paths.admin_sock,
                auth=auth,
                config=config,
                get_ingress=_get_ingress,
                get_diagnostics=_get_diagnostics,
                acquire_browser_lease=_acquire_browser_lease,
                release_browser_lease=_release_browser_lease,
                reset_push_keys=_reset_push_keys,
            )
            await admin_server.start()

            app.state.deps = resolved_deps
            app.state.paths = paths
            app.state.config = config
            app.state.db = db
            app.state.auth = auth
            app.state.approvals = approvals
            app.state.background_tasks = background_tasks
            app.state.turns = turns
            app.state.mcp_client = mcp_client
            app.state.browser_lease = browser_lease
            app.state.rolling_summary = rolling_summary
            app.state.tier2_store = tier2_store
            app.state.tier2_extractor = tier2_extractor
            app.state.traces = traces
            app.state.trace_logger = trace_logger
            app.state.providers = providers
            app.state.ws_manager = ws_manager
            app.state.admin_server = admin_server
            app.state.rate_limiter = rate_limiter
            app.state.get_diagnostics = _get_diagnostics
            app.state.started_monotonic = started_monotonic
            trace_logger.emit(
                "host.started",
                host=config.server.host,
                port=config.server.port,
            )
            await routines.start()
            watched_folders = WatchedFolderService(routines)
            app.state.watched_folders = watched_folders
            await watched_folders.start()
            await reminders.start()
            await turns.notify_background_completion()
            yield
        finally:
            if getattr(app.state, "watched_folders", None) is not None:
                await app.state.watched_folders.stop()
            if reminders is not None:
                await reminders.shutdown()
            if routines is not None:
                await routines.shutdown()
            if warmup_task is not None and not warmup_task.done():
                warmup_task.cancel()
                with suppress(asyncio.CancelledError):
                    await warmup_task
            if retention_task is not None and not retention_task.done():
                retention_task.cancel()
                with suppress(asyncio.CancelledError):
                    await retention_task
            try:
                if turns is not None:
                    await turns.shutdown()
                if background_tasks is not None:
                    await background_tasks.shutdown()
                if approvals is not None:
                    approvals.shutdown()
                if push_service is not None:
                    push_service.shutdown()
                if mcp_client is not None:
                    await mcp_client.shutdown()
            finally:
                if tier2_extractor is not None:
                    await tier2_extractor.shutdown(drain_timeout=5.0)
                if rolling_summary is not None:
                    await rolling_summary.shutdown()
                try:
                    await ws_manager.close_all()
                finally:
                    try:
                        if admin_server is not None:
                            await admin_server.stop()
                    finally:
                        try:
                            if tier2_store is not None:
                                await tier2_store.close()
                        finally:
                            try:
                                await db.close()
                            finally:
                                if trace_logger is not None:
                                    trace_logger.close()
                                lock.release()

    app = FastAPI(
        title="Purrcy Host Node API",
        version=__version__,
        lifespan=lifespan,
    )

    @app.exception_handler(SecretStoreError)
    async def handle_secret_store_error(
        _request: Request,
        exc: SecretStoreError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"code": exc.code, "detail": exc.message},
        )

    boot_paths = resolve_paths(resolved_deps.env)
    boot_config = load_config_readonly(boot_paths.config_file, env=resolved_deps.env)

    @app.middleware("http")
    async def enforce_allowed_origins(
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        origin = request.headers.get("origin")
        config: HostConfig = getattr(request.app.state, "config", boot_config)
        if not is_origin_allowed(origin, config.security.allowed_origins):
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": "Origin is not allowed by Host Node policy."},
            )
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=boot_config.security.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Attachment-Filename"],
    )

    @app.get(
        "/api/health",
        response_model=HealthResponse,
        operation_id="getHealth",
        tags=["system"],
    )
    async def get_health(request: Request) -> HealthResponse:
        tier2_store: QdrantTier2MemoryStore | None = getattr(request.app.state, "tier2_store", None)
        health_status = "ok"
        if tier2_store is not None and not tier2_store.is_open:
            health_status = "degraded"
        return HealthResponse(
            status=health_status,
            version=__version__,
            protocol_version=PROTOCOL_VERSION,
        )

    @app.get(
        "/api/diagnostics",
        response_model=DiagnosticsResponse,
        operation_id="getDiagnostics",
        tags=["system"],
    )
    async def get_diagnostics(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> DiagnosticsResponse:
        collector = request.app.state.get_diagnostics
        return cast(DiagnosticsResponse, await collector())

    @app.post(
        "/api/auth/pair",
        response_model=TokenResponse,
        operation_id="pairDevice",
        tags=["auth"],
    )
    async def pair_device(body: PairRequest, request: Request) -> TokenResponse:
        _enforce_rate_limit(request, "pair")
        auth: AuthService = request.app.state.auth
        result = await auth.pair_device(
            code=body.code,
            device_name=body.device_name,
            platform=body.platform,
        )
        if body.platform == "android":
            await request.app.state.tool_runner.refresh_android_paired_status()
        return result

    @app.post(
        "/api/auth/refresh",
        response_model=TokenResponse,
        operation_id="refreshTokens",
        tags=["auth"],
    )
    async def refresh_tokens(body: RefreshRequest, request: Request) -> TokenResponse:
        _enforce_rate_limit(request, "refresh")
        auth: AuthService = request.app.state.auth
        return await auth.refresh_tokens(refresh_token=body.refresh_token)

    @app.get(
        "/api/auth/devices",
        response_model=DeviceListResponse,
        operation_id="listPairedDevices",
        tags=["auth"],
    )
    async def list_devices(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> DeviceListResponse:
        auth: AuthService = request.app.state.auth
        devices = await auth.list_devices()
        return DeviceListResponse(devices=devices)

    @app.delete(
        "/api/auth/devices/revoked",
        response_model=DevicePruneResponse,
        operation_id="pruneRevokedDevices",
        tags=["auth"],
    )
    async def prune_revoked_devices(
        request: Request,
        _caller_device_id: Annotated[str, Depends(require_paired_device)],
    ) -> DevicePruneResponse:
        auth: AuthService = request.app.state.auth
        deleted_count = await auth.prune_revoked_devices()
        return DevicePruneResponse(deleted_count=deleted_count)

    @app.delete(
        "/api/auth/devices/{device_id}",
        response_model=DeviceRevokeResponse,
        operation_id="revokePairedDevice",
        tags=["auth"],
    )
    async def revoke_device(
        device_id: str,
        request: Request,
        _caller_device_id: Annotated[str, Depends(require_paired_device)],
    ) -> DeviceRevokeResponse:
        auth: AuthService = request.app.state.auth
        revoked = await auth.revoke_device(device_id)
        if not revoked:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Paired Device not found.",
            )
        return DeviceRevokeResponse(device_id=device_id, revoked=True)

    @app.post(
        "/api/device/notifications/ingest",
        response_model=CapturedNotificationIngestResponse,
        operation_id="ingestCapturedNotifications",
        tags=["device"],
    )
    async def ingest_captured_notifications(
        body: CapturedNotificationIngestRequest,
        request: Request,
        device_id: Annotated[str, Depends(require_paired_device)],
    ) -> CapturedNotificationIngestResponse:
        store: CapturedNotificationStore = request.app.state.captured_notifications
        auth: AuthService = request.app.state.auth
        try:
            result, accepted_records = await store.ingest_batch_with_accepted(
                device_id, body.notifications
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        if await auth.mark_device_platform(device_id, "android"):
            await request.app.state.tool_runner.refresh_android_paired_status()
        if accepted_records:
            routines_svc = getattr(request.app.state, "routines", None)
            if routines_svc is not None:
                await routines_svc.on_notifications_ingested(accepted_records)
        return result

    @app.post(
        "/api/device/events/sms",
        response_model=DeviceEventIngestResponse,
        operation_id="ingestDeviceSmsEvent",
        tags=["device"],
    )
    async def ingest_device_sms_event(
        body: DeviceSmsEventRequest,
        request: Request,
        device_id: Annotated[str, Depends(require_paired_device)],
    ) -> DeviceEventIngestResponse:
        routines_svc = getattr(request.app.state, "routines", None)
        triggered = 0
        if routines_svc is not None:
            parsed_at = None
            if body.received_at:
                try:
                    parsed_at = datetime.fromisoformat(body.received_at.replace("Z", "+00:00"))
                except ValueError:
                    parsed_at = None
            triggered = await routines_svc.on_sms_received(
                device_id=device_id,
                sender=body.sender,
                body=body.body,
                received_at=parsed_at,
            )
        return DeviceEventIngestResponse(accepted=True, triggered_routines=triggered)

    @app.post(
        "/api/device/events/missed-call",
        response_model=DeviceEventIngestResponse,
        operation_id="ingestDeviceMissedCallEvent",
        tags=["device"],
    )
    async def ingest_device_missed_call_event(
        body: DeviceMissedCallEventRequest,
        request: Request,
        device_id: Annotated[str, Depends(require_paired_device)],
    ) -> DeviceEventIngestResponse:
        routines_svc = getattr(request.app.state, "routines", None)
        triggered = 0
        if routines_svc is not None:
            parsed_at = None
            if body.occurred_at:
                try:
                    parsed_at = datetime.fromisoformat(body.occurred_at.replace("Z", "+00:00"))
                except ValueError:
                    parsed_at = None
            triggered = await routines_svc.on_missed_call(
                device_id=device_id,
                number=body.number,
                caller_name=body.caller_name,
                occurred_at=parsed_at,
            )
        return DeviceEventIngestResponse(accepted=True, triggered_routines=triggered)

    @app.post(
        "/api/device/events/context-signal",
        response_model=DeviceEventIngestResponse,
        operation_id="ingestDeviceContextSignal",
        tags=["device"],
    )
    async def ingest_device_context_signal(
        body: ContextSignalIngestRequest,
        request: Request,
        device_id: Annotated[str, Depends(require_paired_device)],
    ) -> DeviceEventIngestResponse:
        parsed_at = None
        if body.occurred_at:
            try:
                parsed_at = datetime.fromisoformat(body.occurred_at.replace("Z", "+00:00"))
            except ValueError:
                parsed_at = None
        triggered_reminders = 0
        reminders_svc = getattr(request.app.state, "reminders", None)
        if reminders_svc is not None:
            fired = await reminders_svc.on_context_signal(
                signal_type=body.signal_type,
                target=body.target,
            )
            triggered_reminders = len(fired)
        triggered_routines = 0
        routines_svc = getattr(request.app.state, "routines", None)
        if routines_svc is not None:
            triggered_routines = await routines_svc.on_context_signal(
                device_id=device_id,
                signal_type=body.signal_type,
                target=body.target,
                occurred_at=parsed_at,
            )
        trace_logger = getattr(request.app.state, "trace_logger", None)
        if trace_logger is not None:
            trace_logger.emit(
                "context_signal.ingested",
                device_id=device_id,
                signal_type=body.signal_type,
                target=body.target,
                triggered_routines=triggered_routines,
                triggered_reminders=triggered_reminders,
            )
        return DeviceEventIngestResponse(
            accepted=True,
            triggered_routines=triggered_routines,
            triggered_reminders=triggered_reminders,
        )

    @app.get(
        "/api/saved-places",
        response_model=list[SavedPlaceRecord],
        operation_id="listSavedPlaces",
        tags=["settings"],
    )
    async def list_saved_places(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> list[SavedPlaceRecord]:
        svc: SavedPlaceService = request.app.state.saved_places
        return await svc.list_places()

    @app.post(
        "/api/saved-places",
        response_model=SavedPlaceRecord,
        status_code=status.HTTP_201_CREATED,
        operation_id="createSavedPlace",
        tags=["settings"],
    )
    async def create_saved_place(
        body: SavedPlaceCreateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> SavedPlaceRecord:
        svc: SavedPlaceService = request.app.state.saved_places
        try:
            return await svc.create_place(
                name=body.name,
                latitude=body.latitude,
                longitude=body.longitude,
                radius_meters=body.radius_meters,
            )
        except SavedPlaceValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

    @app.patch(
        "/api/saved-places/{place_id}",
        response_model=SavedPlaceRecord,
        operation_id="updateSavedPlace",
        tags=["settings"],
    )
    async def update_saved_place(
        place_id: str,
        body: SavedPlaceUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> SavedPlaceRecord:
        svc: SavedPlaceService = request.app.state.saved_places
        try:
            return await svc.update_place(
                place_id,
                name=body.name,
                latitude=body.latitude,
                longitude=body.longitude,
                radius_meters=body.radius_meters,
            )
        except SavedPlaceNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except SavedPlaceValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

    @app.delete(
        "/api/saved-places/{place_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        operation_id="deleteSavedPlace",
        tags=["settings"],
    )
    async def delete_saved_place(
        place_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> None:
        svc: SavedPlaceService = request.app.state.saved_places
        try:
            await svc.delete_place(place_id)
        except SavedPlaceNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    @app.get(
        "/api/timeline",
        response_model=TimelineResponse,
        operation_id="getTimeline",
        tags=["timeline"],
    )
    async def get_timeline(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
        after_seq: Annotated[int | None, Query(ge=0)] = None,
        before_seq: Annotated[int | None, Query(ge=1)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> TimelineResponse:
        turns: TurnOrchestrator = request.app.state.turns
        return await turns.list_timeline(
            after_seq=after_seq,
            before_seq=before_seq,
            limit=limit,
        )

    @app.get(
        "/api/push/vapid-key",
        response_model=PushVapidKeyResponse,
        operation_id="getPushVapidKey",
        tags=["push"],
    )
    async def get_push_vapid_key(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> PushVapidKeyResponse:
        push: PushService = request.app.state.push
        if not request.app.state.config.push.enabled:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "Web Push is disabled on this Host Node."
            )
        return await push.ensure_vapid_keys()

    @app.put(
        "/api/push/subscription",
        response_model=PushSubscriptionResponse,
        operation_id="registerPushSubscription",
        tags=["push"],
    )
    async def register_push_subscription(
        body: PushSubscriptionRequest,
        request: Request,
        device_id: Annotated[str, Depends(require_paired_device)],
    ) -> PushSubscriptionResponse:
        push: PushService = request.app.state.push
        try:
            await push.upsert_subscription(
                device_id=device_id,
                endpoint=body.endpoint,
                p256dh=body.p256dh,
                auth=body.auth,
                user_agent=body.user_agent,
            )
        except PushEndpointError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        return PushSubscriptionResponse(device_id=device_id, registered=True)

    @app.delete(
        "/api/push/subscription",
        response_model=PushSubscriptionResponse,
        operation_id="deletePushSubscription",
        tags=["push"],
    )
    async def delete_push_subscription(
        request: Request,
        device_id: Annotated[str, Depends(require_paired_device)],
    ) -> PushSubscriptionResponse:
        push: PushService = request.app.state.push
        deleted = await push.delete_subscription(device_id)
        return PushSubscriptionResponse(device_id=device_id, registered=deleted)

    @app.post(
        "/api/push/test",
        response_model=Notification,
        operation_id="sendTestPush",
        tags=["push"],
    )
    async def send_test_push(
        request: Request,
        device_id: Annotated[str, Depends(require_paired_device)],
    ) -> Notification:
        push: PushService = request.app.state.push
        try:
            return await push.send_test(device_id)
        except PushSubscriptionMissingError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    @app.get(
        "/api/push/settings",
        response_model=PushSettingsResponse,
        operation_id="getPushSettings",
        tags=["push"],
    )
    async def get_push_settings(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> PushSettingsResponse:
        push: PushService = request.app.state.push
        return await push.get_settings()

    @app.put(
        "/api/push/settings",
        response_model=PushSettingsResponse,
        operation_id="updatePushSettings",
        tags=["push"],
    )
    async def update_push_settings(
        body: PushSettingsUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> PushSettingsResponse:
        push: PushService = request.app.state.push
        settings = await push.update_settings(body)
        ws_manager: ConnectionManager = request.app.state.ws_manager
        await ws_manager.broadcast_json(
            SettingsUpdatedEvent(type="settings.updated", scope="push").model_dump(mode="json")
        )
        return settings

    @app.get("/api/routines", operation_id="listRoutines", tags=["routines"])
    async def list_routines(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> list[RoutineSnapshot]:
        service: RoutineService = request.app.state.routines
        return await service.list()

    @app.patch("/api/routines/{routine_id}", operation_id="setRoutineEnabled", tags=["routines"])
    async def set_routine_enabled(
        routine_id: str,
        body: RoutineEnabledRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> RoutineSnapshot:
        service: RoutineService = request.app.state.routines
        try:
            return await service.set_enabled(routine_id, body.enabled)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Routine not found.") from exc
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.post("/api/routines/{routine_id}/run", operation_id="runRoutine", tags=["routines"])
    async def run_routine(
        routine_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> RoutineSnapshot:
        service: RoutineService = request.app.state.routines
        try:
            return await service.run_now(routine_id)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Routine not found.") from exc
        except RoutineBusyError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    @app.delete(
        "/api/routines/{routine_id}",
        operation_id="deleteRoutine",
        status_code=status.HTTP_204_NO_CONTENT,
        tags=["routines"],
    )
    async def delete_routine(
        routine_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> None:
        service: RoutineService = request.app.state.routines
        try:
            await service.delete(routine_id)
        except KeyError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Routine not found.") from exc

    @app.get(
        "/api/reminders",
        response_model=ReminderListResponse,
        operation_id="listReminders",
        tags=["reminders"],
    )
    async def list_reminders(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ReminderListResponse:
        service: ReminderService = request.app.state.reminders
        return await service.list_all()

    @app.post(
        "/api/reminders",
        response_model=ReminderRecord,
        status_code=status.HTTP_201_CREATED,
        operation_id="createReminder",
        tags=["reminders"],
    )
    async def create_reminder(
        body: ReminderCreateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ReminderRecord:
        service: ReminderService = request.app.state.reminders
        try:
            return await service.create(
                title=body.title,
                notes=body.notes,
                remind_at=body.remind_at,
                recurrence=body.recurrence,
                priority=body.priority,
                alert_mode=body.alert_mode,
                escalate_every_minutes=body.escalate_every_minutes,
                max_escalation_minutes=body.max_escalation_minutes,
                source=body.source,
            )
        except ReminderValidationError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.patch(
        "/api/reminders/{reminder_id}",
        response_model=ReminderRecord,
        operation_id="updateReminder",
        tags=["reminders"],
    )
    async def update_reminder(
        reminder_id: str,
        body: ReminderUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ReminderRecord:
        service: ReminderService = request.app.state.reminders
        try:
            return await service.update(
                reminder_id,
                title=body.title,
                notes=body.notes,
                remind_at=body.remind_at,
                clear_remind_at=body.clear_remind_at,
                recurrence=body.recurrence,
                clear_recurrence=body.clear_recurrence,
                priority=body.priority,
                alert_mode=body.alert_mode,
                escalate_every_minutes=body.escalate_every_minutes,
                max_escalation_minutes=body.max_escalation_minutes,
            )
        except ReminderNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except ReminderValidationError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.post(
        "/api/reminders/{reminder_id}/complete",
        response_model=ReminderRecord,
        operation_id="completeReminder",
        tags=["reminders"],
    )
    async def complete_reminder(
        reminder_id: str,
        body: ReminderCompleteRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ReminderRecord:
        service: ReminderService = request.app.state.reminders
        try:
            return await service.complete(reminder_id, status=body.status)
        except ReminderNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except ReminderValidationError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.post(
        "/api/reminders/{reminder_id}/snooze",
        response_model=ReminderRecord,
        operation_id="snoozeReminder",
        tags=["reminders"],
    )
    async def snooze_reminder(
        reminder_id: str,
        body: ReminderSnoozeRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ReminderRecord:
        service: ReminderService = request.app.state.reminders
        try:
            return await service.snooze(reminder_id, minutes=body.minutes, until=body.until)
        except ReminderNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except ReminderValidationError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.post(
        "/api/reminders/{reminder_id}/reopen",
        response_model=ReminderRecord,
        operation_id="reopenReminder",
        tags=["reminders"],
    )
    async def reopen_reminder(
        reminder_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ReminderRecord:
        service: ReminderService = request.app.state.reminders
        try:
            return await service.reopen(reminder_id)
        except ReminderNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    @app.delete(
        "/api/reminders/{reminder_id}",
        response_model=ReminderDeleteResponse,
        operation_id="deleteReminder",
        tags=["reminders"],
    )
    async def delete_reminder(
        reminder_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ReminderDeleteResponse:
        service: ReminderService = request.app.state.reminders
        try:
            await service.delete(reminder_id)
            return ReminderDeleteResponse(id=reminder_id, deleted=True)
        except ReminderNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    @app.get(
        "/api/mini-apps",
        response_model=MiniAppListResponse,
        operation_id="listMiniApps",
        tags=["mini-apps"],
    )
    async def list_mini_apps(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> MiniAppListResponse:
        service: MiniAppService = request.app.state.mini_apps
        return await service.list_all()

    @app.get(
        "/api/mini-apps/{app_id}",
        response_model=MiniAppRecord,
        operation_id="getMiniApp",
        tags=["mini-apps"],
    )
    async def get_mini_app(
        app_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> MiniAppRecord:
        service: MiniAppService = request.app.state.mini_apps
        try:
            return await service.get(app_id)
        except MiniAppNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    @app.post(
        "/api/mini-apps",
        response_model=MiniAppRecord,
        status_code=status.HTTP_201_CREATED,
        operation_id="createMiniApp",
        tags=["mini-apps"],
    )
    async def create_mini_app(
        body: MiniAppCreateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> MiniAppRecord:
        service: MiniAppService = request.app.state.mini_apps
        try:
            return await service.create(
                title=body.title,
                html=body.html,
                description=body.description,
                icon=body.icon,
                state=body.state,
                pinned=body.pinned,
            )
        except MiniAppValidationError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.patch(
        "/api/mini-apps/{app_id}",
        response_model=MiniAppRecord,
        operation_id="updateMiniApp",
        tags=["mini-apps"],
    )
    async def update_mini_app(
        app_id: str,
        body: MiniAppUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> MiniAppRecord:
        service: MiniAppService = request.app.state.mini_apps
        try:
            return await service.update(
                app_id,
                title=body.title,
                description=body.description,
                icon=body.icon,
                html=body.html,
                pinned=body.pinned,
            )
        except MiniAppNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except MiniAppValidationError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.put(
        "/api/mini-apps/{app_id}/state",
        response_model=MiniAppRecord,
        operation_id="setMiniAppState",
        tags=["mini-apps"],
    )
    async def set_mini_app_state(
        app_id: str,
        body: MiniAppStateUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> MiniAppRecord:
        service: MiniAppService = request.app.state.mini_apps
        try:
            return await service.set_state(app_id, body.state)
        except MiniAppNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except MiniAppValidationError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.post(
        "/api/mini-apps/{app_id}/undo",
        response_model=MiniAppRecord,
        operation_id="undoMiniApp",
        tags=["mini-apps"],
    )
    async def undo_mini_app(
        app_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> MiniAppRecord:
        service: MiniAppService = request.app.state.mini_apps
        try:
            return await service.undo(app_id)
        except MiniAppNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        except MiniAppValidationError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.delete(
        "/api/mini-apps/{app_id}",
        response_model=MiniAppDeleteResponse,
        operation_id="deleteMiniApp",
        tags=["mini-apps"],
    )
    async def delete_mini_app(
        app_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> MiniAppDeleteResponse:
        service: MiniAppService = request.app.state.mini_apps
        try:
            await service.delete(app_id)
            return MiniAppDeleteResponse(id=app_id, deleted=True)
        except MiniAppNotFoundError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    @app.get(
        "/api/attachments",
        response_model=AttachmentLibraryResponse,
        operation_id="listAttachments",
        tags=["attachments"],
    )
    async def list_attachments(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
        role: Annotated[str, Query(pattern="^(assistant|user|all)$")] = "assistant",
        limit: Annotated[int, Query(ge=1, le=200)] = 100,
    ) -> AttachmentLibraryResponse:
        store: AttachmentStore = request.app.state.attachments
        role_filter = "all" if role == "all" else ("user" if role == "user" else "assistant")
        items = await store.list_library(role=role_filter, limit=limit)
        return AttachmentLibraryResponse(attachments=items)

    @app.post(
        "/api/attachments",
        response_model=AttachmentItem,
        status_code=status.HTTP_201_CREATED,
        operation_id="uploadAttachment",
        tags=["attachments"],
    )
    async def upload_attachment(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> AttachmentItem:
        """Upload one attachment as the raw request body; returns an id for prompt.send."""
        from urllib.parse import unquote

        store: AttachmentStore = request.app.state.attachments
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status.HTTP_413_CONTENT_TOO_LARGE, "Attachment is too large (max 25 MB)."
            )
        raw_filename = request.headers.get("x-attachment-filename")
        filename = unquote(raw_filename) if raw_filename else None
        content_type = request.headers.get("content-type")
        try:
            return await store.create(
                await request.body(),
                filename=filename,
                content_type=content_type,
            )
        except AttachmentError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    @app.get(
        "/api/attachments/{attachment_id}",
        operation_id="getAttachment",
        tags=["attachments"],
        response_class=Response,
    )
    async def get_attachment(
        attachment_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> Response:
        from urllib.parse import quote

        store: AttachmentStore = request.app.state.attachments
        loaded = await store.read_attachment(attachment_id)
        if loaded is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found.")
        data, mime_type, filename, kind = loaded
        headers = {
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        }
        if kind != "image":
            ascii_name = filename.encode("ascii", errors="ignore").decode("ascii").replace('"', "_")
            ascii_name = ascii_name or "attachment"
            headers["Content-Disposition"] = (
                f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename)}'
            )
        return Response(
            content=data,
            media_type=mime_type,
            headers=headers,
        )

    @app.delete(
        "/api/attachments/{attachment_id}",
        status_code=status.HTTP_204_NO_CONTENT,
        operation_id="deleteAttachment",
        tags=["attachments"],
    )
    async def delete_attachment(
        attachment_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> Response:
        store: AttachmentStore = request.app.state.attachments
        if not await store.delete(attachment_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Attachment not found.")
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get(
        "/api/extensions",
        response_model=ExtensionsListResponse,
        operation_id="listExtensions",
        tags=["extensions"],
    )
    async def list_extensions(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ExtensionsListResponse:
        skill_manager: SkillManager = request.app.state.skill_manager
        mcp_servers: McpServerService = request.app.state.mcp_servers
        skills = [SkillExtensionItem(**item) for item in skill_manager.snapshot()]
        servers: list[McpServerExtensionItem] = []
        for item in mcp_servers.snapshot():
            servers.append(
                McpServerExtensionItem(
                    name=str(item["name"]),
                    registry_name=str(item["registry_name"]),
                    description=str(item["description"]),
                    version=str(item["version"]),
                    transport=str(item["transport"]),
                    command=str(item["command"]),
                    args=cast(list[str], item["args"]),
                    url=str(item["url"]),
                    enabled=bool(item["enabled"]),
                    auto_approve_readonly=bool(item["auto_approve_readonly"]),
                    tool_count=int(item["tool_count"]),
                    env_vars=[
                        McpEnvVarStatus(**var)
                        for var in cast(list[dict[str, Any]], item["env_vars"])
                    ],
                )
            )
        return ExtensionsListResponse(skills=skills, mcp_servers=servers)

    @app.post(
        "/api/extensions/skills/{name}/disabled",
        response_model=ExtensionOperationResponse,
        operation_id="setSkillDisabled",
        tags=["extensions"],
    )
    async def set_skill_disabled(
        name: str,
        body: SkillDisabledRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ExtensionOperationResponse:
        skill_manager: SkillManager = request.app.state.skill_manager
        try:
            skill_manager.set_disabled(name, body.disabled)
        except SkillInstallError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, exc.hint) from exc
        return ExtensionOperationResponse(status="ok")

    @app.delete(
        "/api/extensions/skills/{name}",
        status_code=status.HTTP_204_NO_CONTENT,
        operation_id="removeSkill",
        tags=["extensions"],
    )
    async def remove_skill(
        name: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> Response:
        skill_manager: SkillManager = request.app.state.skill_manager
        try:
            skill_manager.remove(name)
        except SkillInstallError as exc:
            code = (
                status.HTTP_409_CONFLICT
                if exc.status.value == "name_conflict"
                else status.HTTP_404_NOT_FOUND
            )
            raise HTTPException(code, exc.hint) from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post(
        "/api/extensions/mcp/{name}/enabled",
        response_model=ExtensionOperationResponse,
        operation_id="setMcpServerEnabled",
        tags=["extensions"],
    )
    async def set_mcp_server_enabled(
        name: str,
        body: McpEnabledRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ExtensionOperationResponse:
        mcp_servers: McpServerService = request.app.state.mcp_servers
        payload = json.loads(await mcp_servers.set_enabled(name, body.enabled))
        if payload["status"] == "not_found":
            raise HTTPException(status.HTTP_404_NOT_FOUND, payload["hint"])
        if payload["status"] != "ok":
            raise HTTPException(status.HTTP_409_CONFLICT, payload["hint"])
        return ExtensionOperationResponse(status="ok")

    @app.post(
        "/api/extensions/mcp/{name}/auto-approve",
        response_model=ExtensionOperationResponse,
        operation_id="setMcpAutoApprove",
        tags=["extensions"],
    )
    async def set_mcp_auto_approve(
        name: str,
        body: McpAutoApproveRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ExtensionOperationResponse:
        mcp_servers: McpServerService = request.app.state.mcp_servers
        if mcp_servers.server_record(name) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "MCP server not installed.")
        await mcp_servers.set_auto_approve_readonly(name, body.auto_approve_readonly)
        return ExtensionOperationResponse(status="ok")

    @app.post(
        "/api/extensions/mcp/{name}/secrets",
        response_model=ExtensionOperationResponse,
        operation_id="setMcpSecret",
        tags=["extensions"],
    )
    async def set_mcp_secret(
        name: str,
        body: McpSecretRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ExtensionOperationResponse:
        mcp_servers: McpServerService = request.app.state.mcp_servers
        record = mcp_servers.server_record(name)
        if record is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "MCP server not installed.")
        known = {
            str(var.get("name") or "")
            for var in cast(list[dict[str, Any]], json.loads(str(record["env_json"])))
        }
        if body.env_name not in known:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Server '{name}' does not request env var '{body.env_name}'.",
            )
        await mcp_servers.set_secret(name, body.env_name, body.value)
        return ExtensionOperationResponse(status="ok")

    @app.post(
        "/api/extensions/mcp/{name}/refresh-tools",
        response_model=ExtensionOperationResponse,
        operation_id="refreshMcpTools",
        tags=["extensions"],
    )
    async def refresh_mcp_tools(
        name: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ExtensionOperationResponse:
        mcp_servers: McpServerService = request.app.state.mcp_servers
        payload = json.loads(await mcp_servers.refresh_tools(name))
        if payload["status"] == "not_found":
            raise HTTPException(status.HTTP_404_NOT_FOUND, payload["hint"])
        return ExtensionOperationResponse(status=payload["status"], hint=payload["hint"])

    @app.delete(
        "/api/extensions/mcp/{name}",
        status_code=status.HTTP_204_NO_CONTENT,
        operation_id="removeMcpServer",
        tags=["extensions"],
    )
    async def remove_mcp_server(
        name: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> Response:
        mcp_servers: McpServerService = request.app.state.mcp_servers
        if mcp_servers.server_record(name) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "MCP server not installed.")
        await mcp_servers.remove(name)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get(
        "/api/turns/{turn_id}/trace",
        response_model=TurnTraceResponse,
        operation_id="getTurnTrace",
        tags=["traces"],
    )
    async def get_turn_trace(
        turn_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> TurnTraceResponse:
        traces: TurnTraceService = request.app.state.traces
        trace = await traces.get_trace(turn_id)
        if trace is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Turn Trace not found.",
            )
        return trace

    @app.get(
        "/api/browser/traces/{tool_run_id}/screenshot",
        operation_id="getBrowserTraceScreenshot",
        tags=["traces"],
        responses={
            200: {"content": {"image/jpeg": {}}},
            404: {"description": "Screenshot not found."},
            410: {"description": "Screenshot expired or pruned."},
        },
    )
    async def get_browser_trace_screenshot(
        tool_run_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> Response:
        db: Database = request.app.state.db
        paths: HostPaths = request.app.state.paths
        cursor = await db.connection.execute(
            "SELECT screenshot_meta_json FROM tool_runs WHERE tool_run_id = ?",
            (tool_run_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None or row["screenshot_meta_json"] is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Screenshot not found.",
            )
        meta = parse_stored_screenshot_meta(row["screenshot_meta_json"])
        if meta is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Screenshot metadata is invalid.",
            )
        file_path = resolve_screenshot_file(paths.browser_traces_dir, meta.relative_path)
        if file_path is None or not file_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Screenshot expired or pruned.",
            )
        data = await asyncio.to_thread(file_path.read_bytes)
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get(
        "/api/background-tasks",
        response_model=BackgroundTaskListResponse,
        operation_id="listBackgroundTasks",
        tags=["background-tasks"],
    )
    async def list_background_tasks(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        offset: Annotated[int, Query(ge=0)] = 0,
        task_status: Annotated[BackgroundTaskStatus | None, Query(alias="status")] = None,
        active_only: Annotated[bool, Query()] = False,
    ) -> BackgroundTaskListResponse:
        manager: BackgroundTaskManager = request.app.state.background_tasks
        tasks, total = await manager.list_tasks(
            limit=limit,
            offset=offset,
            status=task_status,
            active_only=active_only,
        )
        return BackgroundTaskListResponse(tasks=tasks, total=total)

    @app.get(
        "/api/background-tasks/{task_id}",
        response_model=BackgroundTaskTraceResponse,
        operation_id="getBackgroundTaskTrace",
        tags=["background-tasks"],
    )
    async def get_background_task_trace(
        task_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> BackgroundTaskTraceResponse:
        manager: BackgroundTaskManager = request.app.state.background_tasks
        trace = await manager.get_task_trace(task_id)
        if trace is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Background Task not found.",
            )
        return trace

    @app.post(
        "/api/background-tasks/{task_id}/cancel",
        response_model=BackgroundTaskCancelResponse,
        operation_id="cancelBackgroundTask",
        tags=["background-tasks"],
    )
    async def cancel_background_task(
        task_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> BackgroundTaskCancelResponse:
        manager: BackgroundTaskManager = request.app.state.background_tasks
        cancelled = await manager.cancel_task(task_id)
        trace = await manager.get_task_trace(task_id)
        if trace is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Background Task not found.",
            )
        return BackgroundTaskCancelResponse(
            task_id=task_id,
            cancelled=cancelled,
            status=trace.status,
        )

    @app.get(
        "/api/memories",
        response_model=MemoryListResponse,
        operation_id="listMemories",
        tags=["memory"],
    )
    async def list_memories(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
        q: Annotated[str | None, Query()] = None,
        category: Annotated[MemoryCategory | None, Query()] = None,
        include_invalidated: Annotated[bool, Query()] = False,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> MemoryListResponse:
        store: Tier2MemoryStore = request.app.state.tier2_store
        entries, total = await store.list_entries(
            query=q,
            category=category,
            include_invalidated=include_invalidated,
            limit=limit,
            offset=offset,
        )
        return MemoryListResponse(entries=entries, total=total)

    @app.get(
        "/api/memories/summary",
        response_model=RollingSummaryResponse,
        operation_id="getRollingSummary",
        tags=["memory"],
    )
    async def get_rolling_summary(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> RollingSummaryResponse:
        rolling_summary: RollingSummaryService = request.app.state.rolling_summary
        return await rolling_summary.get_summary()

    @app.delete(
        "/api/memories/summary",
        response_model=RollingSummaryResponse,
        operation_id="resetRollingSummary",
        tags=["memory"],
    )
    async def reset_rolling_summary(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> RollingSummaryResponse:
        rolling_summary: RollingSummaryService = request.app.state.rolling_summary
        return await rolling_summary.reset_summary()

    @app.patch(
        "/api/memories/{memory_id}",
        response_model=MemoryEntryItem,
        operation_id="updateMemory",
        tags=["memory"],
    )
    async def update_memory(
        memory_id: str,
        body: MemoryUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> MemoryEntryItem:
        store: Tier2MemoryStore = request.app.state.tier2_store
        existing = await store.get_entry(memory_id)
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Memory Entry not found.",
            )
        updated, _redactions = await store.update_entry(
            memory_id,
            text=body.text,
            category=body.category,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Memory Entry cannot be empty or contain only secrets.",
            )
        return updated

    @app.delete(
        "/api/memories/{memory_id}",
        response_model=MemoryEntryItem,
        operation_id="deleteMemory",
        tags=["memory"],
    )
    async def delete_memory(
        memory_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
        reason: Annotated[str | None, Query()] = None,
    ) -> MemoryEntryItem:
        store: Tier2MemoryStore = request.app.state.tier2_store
        invalidated = await store.invalidate_entry(
            memory_id,
            reason=(reason or "").strip() or "Forgotten by user",
        )
        if invalidated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Memory Entry not found.",
            )
        return invalidated

    @app.get(
        "/api/providers",
        response_model=ProviderListResponse,
        operation_id="listProviders",
        tags=["providers"],
    )
    async def list_providers(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ProviderListResponse:
        providers: ProviderSettingsService = request.app.state.providers
        return await providers.list_providers()

    @app.post(
        "/api/providers",
        response_model=ProviderInfo,
        operation_id="createProvider",
        tags=["providers"],
    )
    async def create_provider(
        body: ProviderCreateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ProviderInfo:
        providers: ProviderSettingsService = request.app.state.providers
        return await providers.create_provider(body)

    @app.post(
        "/api/providers/verify",
        response_model=ProviderVerifyResponse,
        operation_id="verifyProviderDraft",
        tags=["providers"],
    )
    async def verify_provider_draft(
        body: ProviderVerifyRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ProviderVerifyResponse:
        providers: ProviderSettingsService = request.app.state.providers
        return await providers.verify_provider_draft(body)

    @app.put(
        "/api/providers/{provider_id}/key",
        response_model=ProviderInfo,
        operation_id="setProviderKey",
        tags=["providers"],
    )
    async def set_provider_key(
        provider_id: str,
        body: ProviderKeyUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ProviderInfo:
        providers: ProviderSettingsService = request.app.state.providers
        return await providers.set_provider_key(provider_id, body)

    @app.delete(
        "/api/providers/{provider_id}/key",
        response_model=ProviderInfo,
        operation_id="deleteProviderKey",
        tags=["providers"],
    )
    async def delete_provider_key(
        provider_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ProviderInfo:
        providers: ProviderSettingsService = request.app.state.providers
        return await providers.delete_provider_key(provider_id)

    @app.post(
        "/api/providers/{provider_id}/verify",
        response_model=ProviderVerifyResponse,
        operation_id="verifyProvider",
        tags=["providers"],
    )
    async def verify_provider(
        provider_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
        body: ProviderVerifyRequest | None = None,
    ) -> ProviderVerifyResponse:
        providers: ProviderSettingsService = request.app.state.providers
        return await providers.verify_provider(provider_id, body or ProviderVerifyRequest())

    @app.get(
        "/api/providers/{provider_id}/models",
        response_model=ProviderModelsResponse,
        operation_id="listProviderModels",
        tags=["providers"],
    )
    async def list_provider_models(
        provider_id: str,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
        refresh: Annotated[bool, Query()] = False,
    ) -> ProviderModelsResponse:
        providers: ProviderSettingsService = request.app.state.providers
        return await providers.list_provider_models(provider_id, refresh=refresh)

    @app.get(
        "/api/settings/model",
        response_model=ModelSettingsResponse,
        operation_id="getModelSettings",
        tags=["settings"],
    )
    async def get_model_settings(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ModelSettingsResponse:
        providers: ProviderSettingsService = request.app.state.providers
        return await providers.get_model_settings()

    @app.put(
        "/api/settings/model",
        response_model=ModelSettingsResponse,
        operation_id="updateModelSettings",
        tags=["settings"],
    )
    async def update_model_settings(
        body: ModelSettingsUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> ModelSettingsResponse:
        providers: ProviderSettingsService = request.app.state.providers
        return await providers.update_model_settings(body)

    @app.get(
        "/api/settings/timezone",
        response_model=TimezoneSettingsResponse,
        operation_id="getTimezoneSettings",
        tags=["settings"],
    )
    async def get_timezone_settings(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> TimezoneSettingsResponse:
        tz_name, updated_at = await load_timezone_setting(request.app.state.db)
        return TimezoneSettingsResponse(
            timezone=tz_name,
            effective_timezone=effective_timezone_label(),
            current_local_time=format_local_timestamp().strip("[]"),
            updated_at=updated_at,
        )

    @app.put(
        "/api/settings/timezone",
        response_model=TimezoneSettingsResponse,
        operation_id="updateTimezoneSettings",
        tags=["settings"],
    )
    async def update_timezone_settings(
        body: TimezoneSettingsUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> TimezoneSettingsResponse:
        updated_at = await save_timezone_setting(request.app.state.db, body.timezone)
        await request.app.state.ws_manager.broadcast_json(
            SettingsUpdatedEvent(type="settings.updated", scope="timezone").model_dump(mode="json")
        )
        return TimezoneSettingsResponse(
            timezone=body.timezone,
            effective_timezone=effective_timezone_label(),
            current_local_time=format_local_timestamp().strip("[]"),
            updated_at=updated_at,
        )

    @app.get(
        "/api/settings/autonomy",
        response_model=AutonomySettingsResponse,
        operation_id="getAutonomySettings",
        tags=["settings"],
    )
    async def get_autonomy_settings(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> AutonomySettingsResponse:
        tool_runner: LocalToolRunner = request.app.state.tool_runner
        level, updated_at = await get_autonomy_level(request.app.state.db)
        return AutonomySettingsResponse(
            level=level,
            scratch_dir=str(tool_runner.scratch_dir),
            builtin_safe_commands=sorted(SAFE_COMMANDS),
            standing_approvals=await get_standing_approvals(request.app.state.db),
            config_allowlist_prefixes=tool_runner.config_allowlist_prefixes,
            updated_at=updated_at,
        )

    @app.put(
        "/api/settings/autonomy",
        response_model=AutonomySettingsResponse,
        operation_id="updateAutonomySettings",
        tags=["settings"],
    )
    async def update_autonomy_settings(
        body: AutonomySettingsUpdateRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> AutonomySettingsResponse:
        tool_runner: LocalToolRunner = request.app.state.tool_runner
        updated_at = await set_autonomy_level(request.app.state.db, body.level)
        await tool_runner.refresh_autonomy_level()
        await request.app.state.ws_manager.broadcast_json(
            SettingsUpdatedEvent(type="settings.updated", scope="autonomy").model_dump(mode="json")
        )
        return AutonomySettingsResponse(
            level=body.level,
            scratch_dir=str(tool_runner.scratch_dir),
            builtin_safe_commands=sorted(SAFE_COMMANDS),
            standing_approvals=await get_standing_approvals(request.app.state.db),
            config_allowlist_prefixes=tool_runner.config_allowlist_prefixes,
            updated_at=updated_at,
        )

    @app.post(
        "/api/settings/autonomy/standing-approvals",
        response_model=AutonomySettingsResponse,
        operation_id="addStandingApproval",
        tags=["settings"],
    )
    async def add_standing_approval_endpoint(
        body: StandingApprovalRequest,
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
    ) -> AutonomySettingsResponse:
        tool_runner: LocalToolRunner = request.app.state.tool_runner
        await add_standing_approval(
            request.app.state.db, StandingApprovalItem(kind=body.kind, value=body.value.strip())
        )
        await tool_runner.refresh_autonomy_level()
        await request.app.state.ws_manager.broadcast_json(
            SettingsUpdatedEvent(type="settings.updated", scope="autonomy").model_dump(mode="json")
        )
        level, updated_at = await get_autonomy_level(request.app.state.db)
        return AutonomySettingsResponse(
            level=level,
            scratch_dir=str(tool_runner.scratch_dir),
            builtin_safe_commands=sorted(SAFE_COMMANDS),
            standing_approvals=await get_standing_approvals(request.app.state.db),
            config_allowlist_prefixes=tool_runner.config_allowlist_prefixes,
            updated_at=updated_at,
        )

    @app.delete(
        "/api/settings/autonomy/standing-approvals",
        response_model=AutonomySettingsResponse,
        operation_id="removeStandingApproval",
        tags=["settings"],
    )
    async def remove_standing_approval_endpoint(
        request: Request,
        _device_id: Annotated[str, Depends(require_paired_device)],
        kind: Annotated[str, Query()],
        value: Annotated[str, Query()],
    ) -> AutonomySettingsResponse:
        tool_runner: LocalToolRunner = request.app.state.tool_runner
        await remove_standing_approval(request.app.state.db, kind, value)
        await tool_runner.refresh_autonomy_level()
        await request.app.state.ws_manager.broadcast_json(
            SettingsUpdatedEvent(type="settings.updated", scope="autonomy").model_dump(mode="json")
        )
        level, updated_at = await get_autonomy_level(request.app.state.db)
        return AutonomySettingsResponse(
            level=level,
            scratch_dir=str(tool_runner.scratch_dir),
            builtin_safe_commands=sorted(SAFE_COMMANDS),
            standing_approvals=await get_standing_approvals(request.app.state.db),
            config_allowlist_prefixes=tool_runner.config_allowlist_prefixes,
            updated_at=updated_at,
        )

    @app.websocket("/ws/agent")
    async def ws_agent(websocket: WebSocket) -> None:
        await handle_agent_websocket(websocket)

    def custom_openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            routes=app.routes,
            openapi_version="3.1.0",
        )
        attach_ws_schemas_to_openapi(schema)
        app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = custom_openapi  # type: ignore[method-assign]
    return app
