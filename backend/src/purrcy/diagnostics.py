"""Subsystem readiness diagnostics collector for REST and admin.sock IPC."""

from __future__ import annotations

import shutil
import time
from collections.abc import Mapping
from typing import Any, Literal

from purrcy import PROTOCOL_VERSION, __version__
from purrcy.browser_runtime import inspect_browser_runtime
from purrcy.config import HostConfig
from purrcy.contracts import (
    AttachmentDiagnostics,
    BrowserDiagnostics,
    DatabaseDiagnostics,
    DiagnosticsResponse,
    EmbedderDiagnostics,
    ExtensionDiagnostics,
    MemoryQueueDiagnostics,
    ModelDiagnostics,
    QdrantDiagnostics,
    SecretStoreDiagnostics,
    TunnelDiagnostics,
    WebDiagnostics,
)
from purrcy.db import Database
from purrcy.deps import Embedder, SecretStore
from purrcy.mcp_servers import McpServerService
from purrcy.memory import RollingSummaryService
from purrcy.paths import HostPaths
from purrcy.providers import ProviderSettingsService
from purrcy.secrets import SecretStoreError
from purrcy.skills import SkillManager
from purrcy.tier2_memory import (
    QdrantTier2MemoryStore,
    Tier2MemoryExtractor,
    resolve_embedding_provider,
)
from purrcy.tunnels import TunnelSupervisor


def probe_secret_store(
    secret_store: SecretStore,
    backend_name: str,
) -> SecretStoreDiagnostics:
    try:
        # Read-only probe verifies keyring/vault unlock state without mutating secrets.
        secret_store.get("__purrcy_diagnostics_probe__")
        return SecretStoreDiagnostics(backend=backend_name, ready=True, error=None)
    except SecretStoreError as exc:
        return SecretStoreDiagnostics(backend=backend_name, ready=False, error=exc.message)
    except Exception as exc:
        return SecretStoreDiagnostics(backend=backend_name, ready=False, error=str(exc))


async def collect_diagnostics(
    *,
    started_monotonic: float,
    config: HostConfig,
    paths: HostPaths,
    db: Database,
    tier2_store: QdrantTier2MemoryStore | None,
    tier2_extractor: Tier2MemoryExtractor | None,
    rolling_summary: RollingSummaryService | None,
    embedder: Embedder,
    secret_store: SecretStore,
    providers: ProviderSettingsService,
    tunnel_supervisor: TunnelSupervisor,
    env: Mapping[str, str] | None = None,
    browser_active_lease_owner: str | None = None,
    browser_live_status: Literal["running", "handed_off"] | None = None,
    web_access: Any = None,
    skill_manager: SkillManager | None = None,
    mcp_servers: McpServerService | None = None,
) -> DiagnosticsResponse:
    """Gather full Host Node subsystem readiness for GET /api/diagnostics and admin.sock."""
    uptime_seconds = max(0, int(time.monotonic() - started_monotonic))

    # Tunnel diagnostics
    t_snap = tunnel_supervisor.snapshot()
    tunnel_diag = TunnelDiagnostics(
        provider=config.tunnel.provider,
        status=t_snap.status,
        ready=t_snap.ready,
        public_url=t_snap.public_url,
        startup_latency_ms=t_snap.startup_latency_ms,
        restart_count=t_snap.restart_count,
        error=t_snap.error,
    )

    # SQLite diagnostics
    try:
        raw_version = await db.get_pragma("user_version")
        schema_version = int(raw_version) if isinstance(raw_version, int) else 0
        sqlite_diag = DatabaseDiagnostics(ready=True, schema_version=schema_version, error=None)
    except Exception as exc:
        sqlite_diag = DatabaseDiagnostics(ready=False, schema_version=0, error=str(exc))

    # Qdrant diagnostics
    if tier2_store is not None and tier2_store.is_open:
        qdrant_diag = QdrantDiagnostics(ready=True, error=None)
    else:
        qdrant_diag = QdrantDiagnostics(ready=False, error="Embedded Qdrant store is not open.")

    # Embedder diagnostics
    embed_provider = resolve_embedding_provider(
        config.memory.embedding_model,
        config.memory.embedding_provider,
    )
    embed_model_name = str(getattr(embedder, "model_name", config.memory.embedding_model))
    raw_dim: Any = getattr(embedder, "dimension", None)
    embed_dim = int(raw_dim) if isinstance(raw_dim, int) else None
    embed_ready = bool(getattr(embedder, "ready", True))
    embedder_diag = EmbedderDiagnostics(
        ready=embed_ready,
        provider=embed_provider,
        model_name=embed_model_name,
        dimension=embed_dim,
        error=None if embed_ready else "Embedding model warming up or not ready.",
    )

    # SecretStore diagnostics
    secret_diag = probe_secret_store(secret_store, config.security.secret_store)

    # Model / Provider diagnostics
    try:
        model_settings = await providers.get_model_settings()
        provider_list = await providers.list_providers()
        active_model = model_settings.effective_roles.get("chat") or model_settings.roles.chat
        active_provider = model_settings.role_providers.get("chat")
        model_diag = ModelDiagnostics(
            active_provider=active_provider,
            active_model=active_model,
            has_configured_provider=provider_list.has_configured_provider,
        )
    except Exception:
        model_diag = ModelDiagnostics(
            active_provider=None,
            active_model="",
            has_configured_provider=False,
        )

    # Memory queue diagnostics
    extraction_depth = tier2_extractor.queue_depth if tier2_extractor is not None else 0
    summarization_pending = rolling_summary.is_pending if rolling_summary is not None else False
    memory_queue_diag = MemoryQueueDiagnostics(
        extraction_queue_depth=extraction_depth,
        summarization_pending=summarization_pending,
    )

    # Browser automation diagnostics (optional subsystem; missing runtime does not degrade host)
    browser_runtime = inspect_browser_runtime(
        paths,
        config,
        env=env,
        active_lease_owner=browser_active_lease_owner,
        live_status=browser_live_status,
    )
    browser_diag = BrowserDiagnostics(
        status=browser_runtime.status,
        channel=browser_runtime.channel,
        install_hint=browser_runtime.install_hint,
        active_lease_owner=browser_runtime.active_lease_owner,
        allowed_origins=list(config.browser.allowed_origins),
        blocked_origins=list(config.browser.blocked_origins),
    )

    raw_web_diag: Any = web_access.diagnostics() if web_access is not None else None
    if raw_web_diag is not None:
        search_status_raw = str(raw_web_diag.search_status)
        web_diag = WebDiagnostics(
            enabled=bool(raw_web_diag.enabled),
            search_provider=str(raw_web_diag.search_provider),
            search_status=(
                search_status_raw if search_status_raw in ("ok", "open", "unknown") else "unknown"
            ),
            search_error=raw_web_diag.search_error,
            searxng_configured=bool(raw_web_diag.searxng_configured),
            tier3_enabled=bool(raw_web_diag.tier3_enabled),
            tier3_available=bool(raw_web_diag.tier3_available),
        )
    else:
        from purrcy.web_access import provider_for_config

        web_diag = WebDiagnostics(
            enabled=config.web.enabled,
            search_provider=provider_for_config(config.web),
            searxng_configured=bool(config.web.searxng_url.strip()),
            tier3_enabled=config.web.tier3_enabled,
        )

    tunnel_ok = tunnel_diag.provider == "none" or tunnel_diag.ready
    overall_ok = sqlite_diag.ready and qdrant_diag.ready and secret_diag.ready and tunnel_ok
    overall_status: Literal["ok", "degraded"] = "ok" if overall_ok else "degraded"

    attachment_diag = AttachmentDiagnostics()
    try:
        cursor = await db.connection.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(byte_size), 0) AS total FROM attachments"
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is not None:
            attachment_diag = AttachmentDiagnostics(
                count=int(row["n"]), total_bytes=int(row["total"])
            )
    except Exception:
        pass

    extension_diag = ExtensionDiagnostics(
        skills_enabled=config.skills.enabled,
        skills_installed=len(skill_manager.scan()) if skill_manager is not None else 0,
        mcp_enabled=config.mcp.enabled,
        npx_available=shutil.which("npx") is not None,
        uvx_available=shutil.which("uvx") is not None,
    )
    if mcp_servers is not None:
        snapshot = mcp_servers.snapshot()
        extension_diag.mcp_installed = len(snapshot)
        extension_diag.mcp_enabled_servers = sum(1 for item in snapshot if item["enabled"])
        extension_diag.mcp_tool_count = len(mcp_servers.tool_schemas())

    return DiagnosticsResponse(
        status=overall_status,
        version=__version__,
        protocol_version=PROTOCOL_VERSION,
        uptime_seconds=uptime_seconds,
        tunnel=tunnel_diag,
        sqlite=sqlite_diag,
        qdrant=qdrant_diag,
        embedder=embedder_diag,
        secret_store=secret_diag,
        model=model_diag,
        memory_queue=memory_queue_diag,
        browser=browser_diag,
        attachments=attachment_diag,
        web=web_diag,
        extensions=extension_diag,
    )
