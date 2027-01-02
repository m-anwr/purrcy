"""FastAPI Host Node application factory and lifespan management."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from typing import Any, cast

from fastapi import FastAPI, Request, WebSocket, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from purrcy import __version__
from purrcy.admin_ipc import AdminSocketServer
from purrcy.approvals import ApprovalCoordinator
from purrcy.attachments import AttachmentStore
from purrcy.auth import (
    AuthService,
    SlidingWindowRateLimiter,
    is_origin_allowed,
)
from purrcy.autonomy import ensure_scratch_dir
from purrcy.background_tasks import BackgroundTaskManager
from purrcy.browser_handoff import CLI_LOGIN_LEASE_OWNER, ProductionHeadedBrowserLauncher
from purrcy.captured_notifications import CapturedNotificationStore
from purrcy.config import HostConfig, load_config_readonly, load_or_create_config
from purrcy.contracts import (
    DiagnosticsResponse,
    IngressDiagnostics,
    SettingsUpdatedEvent,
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
from purrcy.mini_apps import MiniAppService
from purrcy.paths import HostPaths, resolve_paths
from purrcy.providers import ProviderSettingsService
from purrcy.push import PushService
from purrcy.quarantined_reader import QuarantinedReader
from purrcy.reminders import ReminderService
from purrcy.routes import (
    automation_router,
    device_events_router,
    extensions_router,
    memory_router,
    push_router,
    settings_router,
    system_router,
    timeline_router,
)
from purrcy.routines import RoutineService
from purrcy.runtime import DeviceEventIngress, HostNodeRuntime
from purrcy.saved_places import SavedPlaceService
from purrcy.secrets import SecretStoreError
from purrcy.skills import SkillManager
from purrcy.tier2_memory import QdrantTier2MemoryStore, Tier2MemoryExtractor
from purrcy.timestamps import load_timezone_setting
from purrcy.tools import LocalToolRunner
from purrcy.traces import StructuredTraceLogger, TurnTraceService
from purrcy.turns import TurnOrchestrator
from purrcy.watched_folders import WatchedFolderService
from purrcy.web_access import McpWebRenderer, WebAccess
from purrcy.ws import ConnectionManager, handle_agent_websocket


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
                catalog_cache_path=paths.data_dir / "models-catalog.json",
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
            event_ingress = DeviceEventIngress(
                captured_notifications=captured_notifications,
                auth=auth,
                tool_runner=tool_runner,
                reminders=reminders,
                routines=routines,
                trace_logger=trace_logger,
            )
            app.state.runtime = HostNodeRuntime(
                auth=auth,
                config=config,
                db=db,
                paths=paths,
                rate_limiter=rate_limiter,
                ws_manager=ws_manager,
                turns=turns,
                traces=traces,
                attachments=attachments,
                background_tasks=background_tasks,
                tier2_store=tier2_store,
                rolling_summary=rolling_summary,
                skill_manager=skill_manager,
                mcp_servers=mcp_servers,
                providers=providers,
                captured_notifications=captured_notifications,
                tool_runner=tool_runner,
                saved_places=saved_places,
                push=push_service,
                mini_apps=mini_apps,
                reminders=reminders,
                routines=routines,
                trace_logger=trace_logger,
                event_ingress=event_ingress,
                get_diagnostics=_get_diagnostics,
            )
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
            async with AsyncExitStack() as stack:
                stack.callback(lock.release)
                if trace_logger is not None:
                    stack.callback(trace_logger.close)
                stack.push_async_callback(db.close)
                if tier2_store is not None:
                    stack.push_async_callback(tier2_store.close)
                if admin_server is not None:
                    stack.push_async_callback(admin_server.stop)
                stack.push_async_callback(ws_manager.close_all)
                if rolling_summary is not None:
                    stack.push_async_callback(rolling_summary.shutdown)
                if tier2_extractor is not None:
                    stack.push_async_callback(tier2_extractor.shutdown, drain_timeout=5.0)
                if mcp_client is not None:
                    stack.push_async_callback(mcp_client.shutdown)
                if push_service is not None:
                    stack.callback(push_service.shutdown)
                if approvals is not None:
                    stack.callback(approvals.shutdown)
                if background_tasks is not None:
                    stack.push_async_callback(background_tasks.shutdown)
                if turns is not None:
                    stack.push_async_callback(turns.shutdown)

                async def _cancel_task(task: asyncio.Task[None] | None) -> None:
                    if task is not None and not task.done():
                        task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task

                stack.push_async_callback(_cancel_task, retention_task)
                stack.push_async_callback(_cancel_task, warmup_task)
                if routines is not None:
                    stack.push_async_callback(routines.shutdown)
                if reminders is not None:
                    stack.push_async_callback(reminders.shutdown)
                if getattr(app.state, "watched_folders", None) is not None:
                    stack.push_async_callback(app.state.watched_folders.stop)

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

    app.include_router(system_router)
    app.include_router(device_events_router)
    app.include_router(automation_router)
    app.include_router(push_router)
    app.include_router(timeline_router)
    app.include_router(extensions_router)
    app.include_router(memory_router)
    app.include_router(settings_router)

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
