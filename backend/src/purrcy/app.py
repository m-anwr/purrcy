"""FastAPI Host Node application factory and lifespan management."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi

from purrcy import PROTOCOL_VERSION, __version__
from purrcy.config import HostConfig, load_config_readonly, load_or_create_config
from purrcy.contracts import HealthResponse, attach_ws_schemas_to_openapi
from purrcy.db import Database
from purrcy.deps import HostNodeDeps, build_production_deps
from purrcy.lock import InstanceLock
from purrcy.paths import HostPaths, resolve_paths


def create_app(deps: HostNodeDeps | None = None) -> FastAPI:
    """Create the FastAPI Host Node application with injectable dependencies."""
    resolved_deps = build_production_deps() if deps is None else deps

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        paths: HostPaths = resolve_paths(resolved_deps.env)
        paths.ensure_dirs()

        lock = InstanceLock(paths.lock_file)
        lock.acquire()
        db = Database(paths.db_file)
        try:
            config: HostConfig = load_or_create_config(paths.config_file, env=resolved_deps.env)
            await db.open()
            await resolved_deps.tunnel_provider.start()

            app.state.deps = resolved_deps
            app.state.paths = paths
            app.state.config = config
            app.state.db = db
            yield
        finally:
            try:
                await resolved_deps.tunnel_provider.stop()
            finally:
                try:
                    await db.close()
                finally:
                    lock.release()

    app = FastAPI(
        title="Purrcy Host Node API",
        version=__version__,
        lifespan=lifespan,
    )

    boot_paths = resolve_paths(resolved_deps.env)
    boot_config = load_config_readonly(boot_paths.config_file, env=resolved_deps.env)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=boot_config.security.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.get(
        "/api/health",
        response_model=HealthResponse,
        operation_id="getHealth",
        tags=["system"],
    )
    async def get_health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            version=__version__,
            protocol_version=PROTOCOL_VERSION,
        )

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
