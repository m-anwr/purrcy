"""Canonical Pydantic v2 contracts and deterministic schema export."""

from __future__ import annotations

import json
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator


class MascotState(StrEnum):
    GREETING = "greeting"
    THINKING = "thinking"
    EXECUTING = "executing"
    ALERT = "alert"
    COMPLETED = "completed"
    DOZING = "dozing"
    EMBARRASSED = "embarrassed"


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    protocol_version: int


class HostEndpoint(BaseModel):
    url: str
    label: str
    source: Literal["config", "tailscale_funnel", "tailscale_serve", "lan", "tailnet_http", "local"]
    scope: Literal["public", "tailnet", "lan", "local"]


class IngressDiagnostics(BaseModel):
    bind_host: str
    bind_port: int
    public_url: str | None = None
    tailscale_status: Literal["not_installed", "stopped", "running", "serving", "funneling"] = (
        "not_installed"
    )
    tailscale_dns_name: str | None = None
    endpoints: list[HostEndpoint] = Field(default_factory=list[HostEndpoint])


class DatabaseDiagnostics(BaseModel):
    ready: bool
    schema_version: int = 0
    error: str | None = None


class QdrantDiagnostics(BaseModel):
    ready: bool
    error: str | None = None


class EmbedderDiagnostics(BaseModel):
    ready: bool
    provider: Literal["fastembed", "litellm"]
    model_name: str
    dimension: int | None = None
    error: str | None = None


class SecretStoreDiagnostics(BaseModel):
    backend: str
    ready: bool
    error: str | None = None


class ModelDiagnostics(BaseModel):
    active_provider: str | None = None
    active_model: str = ""
    has_configured_provider: bool = False


class MemoryQueueDiagnostics(BaseModel):
    extraction_queue_depth: int = 0
    summarization_pending: bool = False


class BrowserDiagnostics(BaseModel):
    status: Literal["ready", "not_installed", "running", "handed_off", "disabled"]
    channel: Literal["chromium", "chrome", "msedge"] = "chromium"
    install_hint: str | None = None
    active_lease_owner: str | None = None
    allowed_origins: list[str] = Field(default_factory=list)
    blocked_origins: list[str] = Field(default_factory=list)


class AttachmentDiagnostics(BaseModel):
    count: int = 0
    total_bytes: int = 0


class WebDiagnostics(BaseModel):
    enabled: bool = True
    search_provider: str = "ddgs"
    search_status: Literal["ok", "open", "unknown"] = "unknown"
    search_error: str | None = None
    searxng_configured: bool = False
    tier3_enabled: bool = True
    tier3_available: bool = False


class ExtensionDiagnostics(BaseModel):
    skills_enabled: bool = True
    skills_installed: int = 0
    mcp_enabled: bool = True
    mcp_installed: int = 0
    mcp_enabled_servers: int = 0
    mcp_tool_count: int = 0
    npx_available: bool = False
    uvx_available: bool = False


class DiagnosticsResponse(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    protocol_version: int
    uptime_seconds: int
    ingress: IngressDiagnostics
    sqlite: DatabaseDiagnostics
    qdrant: QdrantDiagnostics
    embedder: EmbedderDiagnostics
    secret_store: SecretStoreDiagnostics
    model: ModelDiagnostics
    memory_queue: MemoryQueueDiagnostics
    browser: BrowserDiagnostics
    attachments: AttachmentDiagnostics = Field(default_factory=AttachmentDiagnostics)
    web: WebDiagnostics = Field(default_factory=WebDiagnostics)
    extensions: ExtensionDiagnostics = Field(default_factory=ExtensionDiagnostics)


# --- Extensions (Skills & MCP Servers) REST contracts ---


class SkillExtensionItem(BaseModel):
    name: str
    description: str = ""
    bundled: bool = False
    disabled: bool = False
    source: str = ""
    commit: str = ""


class McpEnvVarStatus(BaseModel):
    name: str
    description: str = ""
    required: bool = False
    secret_set: bool = False


class McpServerExtensionItem(BaseModel):
    name: str
    registry_name: str
    description: str = ""
    version: str = ""
    transport: str
    command: str = ""
    args: list[str] = Field(default_factory=list)
    url: str = ""
    enabled: bool = True
    auto_approve_readonly: bool = False
    tool_count: int = 0
    env_vars: list[McpEnvVarStatus] = Field(default_factory=list[McpEnvVarStatus])


class ExtensionsListResponse(BaseModel):
    skills: list[SkillExtensionItem] = Field(default_factory=list[SkillExtensionItem])
    mcp_servers: list[McpServerExtensionItem] = Field(default_factory=list[McpServerExtensionItem])


class SkillDisabledRequest(BaseModel):
    disabled: bool


class McpEnabledRequest(BaseModel):
    enabled: bool


class McpAutoApproveRequest(BaseModel):
    auto_approve_readonly: bool


class McpSecretRequest(BaseModel):
    env_name: str = Field(min_length=1, max_length=128)
    value: str = Field(max_length=4096)


class ExtensionOperationResponse(BaseModel):
    status: str
    hint: str = ""


# --- Auth & Paired Device REST contracts ---


DevicePlatform = Literal["web", "android"]


class PairRequest(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    device_name: str = Field(min_length=1, max_length=120)
    platform: DevicePlatform = "web"


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class TokenResponse(BaseModel):
    device_id: str
    device_name: str
    access_token: str
    refresh_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_in: int


class PairedDeviceInfo(BaseModel):
    device_id: str
    device_name: str
    platform: DevicePlatform = "web"
    created_at: str
    last_seen_at: str
    revoked_at: str | None = None


class DeviceListResponse(BaseModel):
    devices: list[PairedDeviceInfo]


class DeviceRevokeResponse(BaseModel):
    device_id: str
    revoked: bool


class DevicePruneResponse(BaseModel):
    deleted_count: int


# --- Captured Notifications REST contracts (ADR-0019) ---


class CapturedNotificationIngestItem(BaseModel):
    package_name: str = Field(min_length=1, max_length=256)
    app_label: str = Field(default="", max_length=256)
    title: str = Field(default="", max_length=1024)
    text: str = Field(default="")
    posted_at: str = Field(min_length=1, max_length=64)
    notification_key: str = Field(min_length=1, max_length=512)
    can_reply: bool = False


class CapturedNotificationIngestRequest(BaseModel):
    notifications: list[CapturedNotificationIngestItem] = Field(
        default_factory=list[CapturedNotificationIngestItem], max_length=200
    )


class CapturedNotificationIngestResponse(BaseModel):
    accepted: int
    deduplicated: int
    pruned: int


# --- Timeline REST contracts ---


class AttachmentItem(BaseModel):
    attachment_id: str
    kind: Literal["image", "file"] = "image"
    filename: str = "image.jpg"
    mime_type: str = "image/jpeg"
    byte_size: int = 0
    width: int | None = None
    height: int | None = None


class AttachmentLibraryItem(AttachmentItem):
    role: Literal["user", "assistant"]
    message_seq: int
    created_at: str


class AttachmentLibraryResponse(BaseModel):
    attachments: list[AttachmentLibraryItem] = Field(default_factory=list[AttachmentLibraryItem])


class ReminderCardItem(BaseModel):
    kind: Literal["confirmation", "offer"]
    action: Literal["created", "updated", "completed", "snoozed", "deleted", "offer"] = "created"
    reminder_id: str | None = None
    title: str
    notes: str = ""
    remind_at: str | None = None
    recurrence: Literal["daily", "weekly", "monthly"] | None = None
    priority: Literal["urgent", "normal"] = "urgent"


class MiniAppCardItem(BaseModel):
    app_id: str
    title: str
    description: str = ""
    icon: str = "sparkles"
    action: Literal["created", "updated", "state_updated"] = "created"
    pinned: bool = False
    version: int = 1


class TimelineMessageItem(BaseModel):
    seq: int
    message_id: str
    turn_id: str | None = None
    role: Literal["user", "assistant"]
    content: str
    caption: str | None = None
    client_msg_id: str | None = None
    created_at: str
    attachments: list[AttachmentItem] = Field(default_factory=list[AttachmentItem])
    reminder_cards: list[ReminderCardItem] = Field(default_factory=list[ReminderCardItem])
    mini_app_cards: list[MiniAppCardItem] = Field(default_factory=list[MiniAppCardItem])


class TimelineResponse(BaseModel):
    messages: list[TimelineMessageItem]
    latest_seq: int
    has_more: bool


# --- Turn Trace REST contracts ---


class BrowserToolRunMeta(BaseModel):
    redacted_url: str | None = None
    page_title: str | None = None
    action_label: str | None = None


class ScreenshotTraceMeta(BaseModel):
    path_id: str
    width: int
    height: int
    byte_size: int
    available: bool


ApprovalOrigin = Literal["user", "rule", "standing_approval", "turn_grant", "judge"]


class ToolRunTraceItem(BaseModel):
    tool_run_id: str
    ordinal: int
    tool_name: str
    args_json: str
    approval_status: Literal["auto", "approved", "rejected", "expired"]
    approval_origin: ApprovalOrigin | None = None
    approval_reason: str | None = None
    approval_id: str | None = None
    device_id: str | None = None
    exit_code: int | None = None
    duration_ms: int | None = None
    output_text: str | None = None
    truncated: bool = False
    created_at: str
    browser_meta: BrowserToolRunMeta | None = None
    screenshot: ScreenshotTraceMeta | None = None


def _empty_tool_run_list() -> list[ToolRunTraceItem]:
    return []


class TurnTraceResponse(BaseModel):
    turn_id: str
    status: Literal["running", "completed", "cancelled", "error", "backgrounded"]
    started_at: str
    completed_at: str | None = None
    model_provider: str | None = None
    model_id: str | None = None
    fallback_used: bool = False
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    memory_trace: dict[str, Any] | None = None
    tool_runs: list[ToolRunTraceItem] = Field(default_factory=_empty_tool_run_list)


# --- Memory & Rolling Summary REST contracts ---


MemoryCategory = Literal["fact", "preference", "project", "person", "rule"]


class MemoryEntryItem(BaseModel):
    id: str
    text: str
    category: MemoryCategory
    source_turn_id: str | None = None
    created_at: str
    updated_at: str
    active: bool = True
    invalidated_at: str | None = None
    invalidated_reason: str | None = None
    score: float | None = None


class MemoryListResponse(BaseModel):
    entries: list[MemoryEntryItem]
    total: int


class MemoryUpdateRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    category: MemoryCategory | None = None


class RollingSummaryResponse(BaseModel):
    summary_text: str
    last_summarized_turn_seq: int
    updated_at: str | None = None
    chunk_count: int = 0


# --- Provider & Model Routing REST contracts ---


WireFormat = Literal["openai_compatible", "anthropic", "gemini", "openrouter", "ollama"]
ProviderType = str
ProviderId = str


class ProviderHeaderMask(BaseModel):
    name: str
    masked_value: str


class ProviderTypeInfo(BaseModel):
    id: str
    name: str
    wire_format: WireFormat
    requires_api_key: bool
    default_base_url: str | None = None
    is_custom: bool = False
    is_local: bool = False
    pinned: bool = False
    doc_url: str | None = None
    model_count: int = 0


class ProviderInfo(BaseModel):
    id: str
    provider_type: str
    wire_format: WireFormat
    name: str
    requires_api_key: bool
    configured: bool
    masked_suffix: str | None = None
    base_url: str | None = None
    custom_headers: list[ProviderHeaderMask] = Field(default_factory=list[ProviderHeaderMask])


class ProviderListResponse(BaseModel):
    providers: list[ProviderInfo]
    provider_types: list[ProviderTypeInfo]
    has_configured_provider: bool
    catalog_source: Literal["bundled", "cache", "live"] = "bundled"
    catalog_updated_at: str | None = None


class ProviderCreateRequest(BaseModel):
    provider_type: str = Field(min_length=1, max_length=80)
    wire_format: WireFormat | None = None
    name: str = Field(min_length=1, max_length=80)
    api_key: str | None = None
    base_url: str | None = None
    custom_headers: dict[str, str] | None = None


class ProviderKeyUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    api_key: str | None = None
    base_url: str | None = None
    custom_headers: dict[str, str] | None = None
    remove_headers: list[str] | None = None


class ProviderVerifyRequest(BaseModel):
    provider_type: str | None = None
    wire_format: WireFormat | None = None
    api_key: str | None = None
    base_url: str | None = None
    custom_headers: dict[str, str] | None = None


class ProviderVerifyResponse(BaseModel):
    provider_id: str
    ok: bool
    message: str
    model_count: int | None = None
    warning: bool = False


class CatalogRefreshResponse(BaseModel):
    ok: bool
    source: Literal["bundled", "cache", "live"]
    provider_count: int
    updated_at: str | None = None
    message: str


class ModelOption(BaseModel):
    id: str
    label: str
    provider_id: str | None = None
    provider_name: str | None = None
    supports_vision: bool | None = None
    supports_pdf: bool | None = None


class ProviderModelsResponse(BaseModel):
    provider_id: str
    provider_type: str
    source: Literal["live", "catalog", "registry", "cache"]
    models: list[ModelOption]
    allows_custom: bool = True
    warning: str | None = None


class ModelRoleRouting(BaseModel):
    model_config = ConfigDict(extra="allow")

    chat: str = ""
    utility: str | None = None
    summarization: str | None = None
    memory_extraction: str | None = None
    browser: str | None = None
    vision: str | None = None
    approval_judge: str | None = None


def _empty_optional_str_list() -> list[str | None]:
    return []


class ModelSettingsResponse(BaseModel):
    roles: ModelRoleRouting
    role_providers: dict[str, str] = Field(default_factory=dict)
    effective_roles: dict[str, str]
    fallback_models: list[str]
    fallback_providers: list[str | None] = Field(default_factory=_empty_optional_str_list)
    updated_at: str | None = None


class ModelSettingsUpdateRequest(BaseModel):
    roles: ModelRoleRouting
    role_providers: dict[str, str] = Field(default_factory=dict)
    fallback_models: list[str] = Field(default_factory=list)
    fallback_providers: list[str | None] = Field(default_factory=_empty_optional_str_list)


class StandingApprovalItem(BaseModel):
    kind: Literal["shell_prefix", "write_path"]
    value: str


class AutonomySettingsResponse(BaseModel):
    level: Literal["careful", "balanced", "auto"]
    scratch_dir: str
    builtin_safe_commands: list[str] = Field(default_factory=list)
    standing_approvals: list[StandingApprovalItem] = Field(
        default_factory=list[StandingApprovalItem]
    )
    config_allowlist_prefixes: list[str] = Field(default_factory=list)
    updated_at: str | None = None


class AutonomySettingsUpdateRequest(BaseModel):
    level: Literal["careful", "balanced", "auto"]


class StandingApprovalRequest(BaseModel):
    kind: Literal["shell_prefix", "write_path"]
    value: str = Field(min_length=1, max_length=512)


# --- Mini-Apps (ADR-0018) ---


class MiniAppSummary(BaseModel):
    id: str
    title: str
    description: str = ""
    icon: str = "sparkles"
    pinned: bool = False
    version: int = 1
    has_previous_version: bool = False
    created_at: str
    updated_at: str


class MiniAppRecord(MiniAppSummary):
    html: str
    state: Any = Field(default_factory=dict)


def _empty_mini_app_list() -> list[MiniAppSummary]:
    return []


class MiniAppListResponse(BaseModel):
    apps: list[MiniAppSummary] = Field(default_factory=_empty_mini_app_list)


class MiniAppCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    icon: str = Field(default="sparkles", max_length=64)
    html: str = Field(min_length=1)
    state: Any = Field(default_factory=dict)
    pinned: bool = False


class MiniAppUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    icon: str | None = Field(default=None, max_length=64)
    html: str | None = Field(default=None, min_length=1)
    pinned: bool | None = None


class MiniAppStateUpdateRequest(BaseModel):
    state: Any = Field(default_factory=dict)


class MiniAppDeleteResponse(BaseModel):
    id: str
    deleted: bool = True


# --- Reminders (ADR-0017) ---

ReminderStatus = Literal["open", "done", "dismissed"]
ReminderRecurrence = Literal["daily", "weekly", "monthly"]
ReminderPriority = Literal["urgent", "normal"]
ReminderAlertMode = Literal["notification", "alarm"]
ReminderSource = Literal["user", "assistant", "routine"]


class ReminderRecord(BaseModel):
    id: str
    title: str
    notes: str = ""
    status: ReminderStatus = "open"
    remind_at: str | None = None
    snoozed_until: str | None = None
    effective_at: str | None = None
    recurrence: ReminderRecurrence | None = None
    priority: ReminderPriority = "urgent"
    alert_mode: ReminderAlertMode = "notification"
    escalate_every_minutes: int = Field(default=5, ge=1, le=60)
    max_escalation_minutes: int = Field(default=60, ge=5, le=240)
    escalation_started_at: str | None = None
    escalation_count: int = Field(default=0, ge=0)
    source: ReminderSource = "user"
    source_ref: str | None = None
    context_signal_type: str | None = None
    context_signal_target: str | None = None
    last_fired_at: str | None = None
    created_at: str
    updated_at: str
    completed_at: str | None = None


def _empty_reminder_list() -> list[ReminderRecord]:
    return []


class ReminderListResponse(BaseModel):
    open: list[ReminderRecord] = Field(default_factory=_empty_reminder_list)
    recent_completed: list[ReminderRecord] = Field(default_factory=_empty_reminder_list)
    due_count: int = 0


class ReminderCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    notes: str = Field(default="", max_length=2000)
    remind_at: str | None = None
    recurrence: ReminderRecurrence | None = None
    priority: ReminderPriority = "urgent"
    alert_mode: ReminderAlertMode = "notification"
    escalate_every_minutes: int = Field(default=5, ge=1, le=60)
    max_escalation_minutes: int = Field(default=60, ge=5, le=240)
    context_signal_type: str | None = Field(default=None, max_length=64)
    context_signal_target: str | None = Field(default=None, max_length=128)
    source: ReminderSource = "user"


class ReminderUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)
    remind_at: str | None = None
    clear_remind_at: bool = False
    recurrence: ReminderRecurrence | None = None
    clear_recurrence: bool = False
    priority: ReminderPriority | None = None
    alert_mode: ReminderAlertMode | None = None
    escalate_every_minutes: int | None = Field(default=None, ge=1, le=60)
    max_escalation_minutes: int | None = Field(default=None, ge=5, le=240)


class ReminderCompleteRequest(BaseModel):
    status: Literal["done", "dismissed"] = "done"


class ReminderSnoozeRequest(BaseModel):
    minutes: int | None = Field(default=None, ge=1, le=525600)
    until: str | None = None


class ReminderDeleteResponse(BaseModel):
    id: str
    deleted: bool = True


# --- Web Push (ADR-0014) ---

NotificationSource = Literal["approval", "turn", "task_failure", "routine", "reminder", "test"]
NotificationUrgency = Literal["normal", "urgent"]


class Notification(BaseModel):
    """Transport-agnostic outbound alert; the Web Push payload is this JSON verbatim.

    A Notification is a wake-up hint pointing at Timeline/snapshot state via ``ref``
    (a Timeline ``seq`` as string, an ``approval_id``, or a Background Task id),
    never a durable event log.
    """

    source: NotificationSource
    title: str = Field(max_length=80)
    body: str = Field(max_length=200)
    ref: str | None = None
    host_id: str
    tag: str
    urgency: NotificationUrgency = "normal"
    alert_mode: ReminderAlertMode = "notification"
    ttl_seconds: int = Field(default=86400, ge=0, le=86400)
    dedupe_key: str
    created_at: str


class PushVapidKeyResponse(BaseModel):
    public_key: str
    host_id: str


class PushSubscriptionRequest(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)
    p256dh: str = Field(min_length=1, max_length=256)
    auth: str = Field(min_length=1, max_length=256)
    user_agent: str = Field(default="", max_length=512)


class PushSubscriptionResponse(BaseModel):
    device_id: str
    registered: bool


class PushSettingsResponse(BaseModel):
    quiet_hours_start: str = "22:00"
    quiet_hours_end: str = "08:00"
    rate_limit_per_hour: int = Field(default=6, ge=1, le=60)
    detail: Literal["full", "private"] = "full"
    updated_at: str | None = None


class PushSettingsUpdateRequest(BaseModel):
    quiet_hours_start: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    quiet_hours_end: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    rate_limit_per_hour: int = Field(ge=1, le=60)
    detail: Literal["full", "private"]


class TimezoneSettingsResponse(BaseModel):
    timezone: str | None = None
    effective_timezone: str
    current_local_time: str
    updated_at: str | None = None


class TimezoneSettingsUpdateRequest(BaseModel):
    timezone: str | None = Field(default=None, max_length=100)

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            ZoneInfo(cleaned)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown IANA time zone: {cleaned}") from exc
        return cleaned


# --- Client -> Host WebSocket events ---


ClientRole = Literal["ui", "device_service"]


class AuthHelloEvent(BaseModel):
    type: Literal["auth.hello"]
    token: str
    client_role: ClientRole = "ui"
    capabilities: list[str] = Field(default_factory=list)


class PromptSendEvent(BaseModel):
    type: Literal["prompt.send"]
    client_msg_id: str
    text: str
    attachment_ids: list[str] = Field(default_factory=list, max_length=10)


class TurnCancelEvent(BaseModel):
    type: Literal["turn.cancel"]
    turn_id: str


class TurnBackgroundEvent(BaseModel):
    type: Literal["turn.background"]
    turn_id: str


class ApprovalRespondEvent(BaseModel):
    type: Literal["approval.respond"]
    approval_id: str
    decision: Literal["approve", "approve_site_task", "approve_standing", "approve_task", "reject"]


HandoffAction = Literal["open_workstation", "resume", "cancel"]


class HandoffActionEvent(BaseModel):
    type: Literal["handoff.action"]
    approval_id: str
    action: HandoffAction


class BackgroundCancelEvent(BaseModel):
    type: Literal["background.cancel"]
    task_id: str


class PingEvent(BaseModel):
    type: Literal["ping"]
    ts: int


class ClientPresenceEvent(BaseModel):
    type: Literal["client.presence"]
    state: Literal["visible", "hidden"]


class DeviceToolResultEvent(BaseModel):
    type: Literal["device_tool.result"]
    call_id: str = Field(min_length=1)
    ok: bool
    result: dict[str, Any] | None = None
    error: str | None = None


ClientEvent = Annotated[
    AuthHelloEvent
    | PromptSendEvent
    | TurnCancelEvent
    | TurnBackgroundEvent
    | ApprovalRespondEvent
    | HandoffActionEvent
    | BackgroundCancelEvent
    | PingEvent
    | ClientPresenceEvent
    | DeviceToolResultEvent,
    Field(discriminator="type"),
]


# --- Host -> Client WebSocket events ---


ApprovalSource = Literal["turn", "background_task"]
BackgroundTaskKind = Literal["agent", "shell"]
BackgroundTaskStatus = Literal[
    "running",
    "awaiting_approval",
    "completed",
    "failed",
    "cancelled",
    "timed_out",
    "interrupted",
]


class BackgroundTaskSnapshot(BaseModel):
    task_id: str
    kind: BackgroundTaskKind
    title: str
    status: BackgroundTaskStatus
    origin_turn_id: str | None = None
    progress_preview: str = ""
    result_summary: str | None = None
    exit_code: int | None = None
    error_message: str | None = None
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None


def _empty_background_task_list() -> list[BackgroundTaskSnapshot]:
    return []


class BackgroundTaskListResponse(BaseModel):
    tasks: list[BackgroundTaskSnapshot]
    total: int


class BackgroundTaskTraceResponse(BaseModel):
    task_id: str
    kind: BackgroundTaskKind
    title: str
    status: BackgroundTaskStatus
    origin_turn_id: str | None = None
    brief_or_command: str
    working_dir: str | None = None
    timeout_seconds: float | None = None
    model_used: str | None = None
    progress_preview: str = ""
    result_summary: str | None = None
    output_text: str | None = None
    exit_code: int | None = None
    error_message: str | None = None
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None
    tool_runs: list[ToolRunTraceItem] = Field(default_factory=_empty_tool_run_list)


class BackgroundTaskCancelResponse(BaseModel):
    task_id: str
    cancelled: bool
    status: BackgroundTaskStatus


ApprovalKind = Literal["approval", "browser_handoff"]
HandoffState = Literal["waiting", "handed_off"]


class PendingApprovalSnapshot(BaseModel):
    approval_id: str
    kind: ApprovalKind = "approval"
    source: ApprovalSource = "turn"
    turn_id: str | None = None
    background_task_id: str | None = None
    background_task_title: str | None = None
    tool_name: str = ""
    action_summary: str
    detail: str
    expires_at: str | None = None
    handoff_state: HandoffState | None = None
    handoff_error: str | None = None
    grant_scope_label: str | None = None
    standing_grant_label: str | None = None
    task_grant_label: str | None = None
    risk_badge: str | None = None


def _empty_pending_approval_list() -> list[PendingApprovalSnapshot]:
    return []


class SessionSnapshotEvent(BaseModel):
    type: Literal["session.snapshot"]
    latest_seq: int
    turn_id: str | None = None
    mascot_state: MascotState | None = None
    stage_text: str | None = None
    buffered_text: str | None = None
    pending_approvals: list[PendingApprovalSnapshot] = Field(
        default_factory=_empty_pending_approval_list
    )
    active_background_tasks: list[BackgroundTaskSnapshot] = Field(
        default_factory=_empty_background_task_list
    )
    due_reminders: list[ReminderRecord] = Field(default_factory=_empty_reminder_list)


class StatusUpdateEvent(BaseModel):
    type: Literal["status.update"]
    turn_id: str
    mascot_state: MascotState
    stage_text: str
    started_at: str


class TokenDeltaEvent(BaseModel):
    type: Literal["token.delta"]
    turn_id: str
    delta: str


class TimelineMessageEvent(BaseModel):
    type: Literal["timeline.message"]
    seq: int
    message_id: str
    turn_id: str | None = None
    role: Literal["user", "assistant"]
    content: str
    caption: str | None = None
    created_at: str
    client_msg_id: str | None = None
    is_final: bool = True
    attachments: list[AttachmentItem] = Field(default_factory=list[AttachmentItem])
    reminder_cards: list[ReminderCardItem] = Field(default_factory=list[ReminderCardItem])
    mini_app_cards: list[MiniAppCardItem] = Field(default_factory=list[MiniAppCardItem])


class ApprovalRequestEvent(PendingApprovalSnapshot):
    type: Literal["approval.request"]


class ApprovalResolvedEvent(BaseModel):
    type: Literal["approval.resolved"]
    approval_id: str
    decision: Literal[
        "approve", "approve_site_task", "approve_standing", "approve_task", "reject", "expired"
    ]
    source: ApprovalSource = "turn"
    turn_id: str | None = None
    background_task_id: str | None = None
    background_task_title: str | None = None


class TurnErrorEvent(BaseModel):
    type: Literal["turn.error"]
    turn_id: str | None = None
    code: str
    message: str
    retryable: bool


class PongEvent(BaseModel):
    type: Literal["pong"]
    ts: int


class BackgroundUpdatedEvent(BaseModel):
    type: Literal["background.updated"]
    task: BackgroundTaskSnapshot


class SettingsUpdatedEvent(BaseModel):
    type: Literal["settings.updated"]
    scope: Literal["providers", "model", "autonomy", "push", "timezone"]


class ReminderUpdatedEvent(BaseModel):
    type: Literal["reminder.updated"]
    reminder: ReminderRecord


class ReminderDeletedEvent(BaseModel):
    type: Literal["reminder.deleted"]
    reminder_id: str


class ReminderFiredEvent(BaseModel):
    type: Literal["reminder.fired"]
    reminder: ReminderRecord


class AlarmSyncItem(BaseModel):
    id: str
    title: str
    notes: str = ""
    effective_at: str
    escalate_every_minutes: int = Field(default=5, ge=1, le=60)
    max_escalation_minutes: int = Field(default=60, ge=5, le=240)


def _empty_alarm_sync_list() -> list[AlarmSyncItem]:
    return []


class ReminderAlarmSyncEvent(BaseModel):
    type: Literal["reminder.alarm_sync"]
    alarms: list[AlarmSyncItem] = Field(default_factory=_empty_alarm_sync_list)


class ReminderAlarmStopEvent(BaseModel):
    type: Literal["reminder.alarm_stop"]
    reminder_id: str | None = None


class MiniAppUpdatedEvent(BaseModel):
    type: Literal["mini_app.updated"]
    mini_app: MiniAppSummary
    state_changed: bool = False
    code_changed: bool = False


class MiniAppDeletedEvent(BaseModel):
    type: Literal["mini_app.deleted"]
    mini_app_id: str


class NotificationDeliverEvent(BaseModel):
    type: Literal["notification.deliver"]
    notification: Notification


class DeviceToolCallEvent(BaseModel):
    type: Literal["device_tool.call"]
    call_id: str = Field(min_length=1)
    tool_name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)


ServerEvent = Annotated[
    SessionSnapshotEvent
    | StatusUpdateEvent
    | TokenDeltaEvent
    | TimelineMessageEvent
    | ApprovalRequestEvent
    | ApprovalResolvedEvent
    | BackgroundUpdatedEvent
    | TurnErrorEvent
    | PongEvent
    | SettingsUpdatedEvent
    | ReminderUpdatedEvent
    | ReminderDeletedEvent
    | ReminderFiredEvent
    | ReminderAlarmSyncEvent
    | ReminderAlarmStopEvent
    | MiniAppUpdatedEvent
    | MiniAppDeletedEvent
    | NotificationDeliverEvent
    | DeviceToolCallEvent,
    Field(discriminator="type"),
]


class WebSocketEventEnvelope(BaseModel):
    """Combined schema container for standalone WebSocket JSON Schema export."""

    client_event: ClientEvent
    server_event: ServerEvent


class DeviceSmsEventRequest(BaseModel):
    sender: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=4000)
    received_at: str | None = None


class DeviceMissedCallEventRequest(BaseModel):
    number: str = Field(min_length=1, max_length=64)
    caller_name: str | None = Field(default=None, max_length=120)
    occurred_at: str | None = None


class DeviceEventIngestResponse(BaseModel):
    accepted: bool = True
    triggered_routines: int = 0
    triggered_reminders: int = 0


ContextSignalType = Literal[
    "entered_place",
    "left_place",
    "bluetooth_connected",
    "bluetooth_disconnected",
    "activity_changed",
    "call_started",
    "call_ended",
]


class ContextSignalIngestRequest(BaseModel):
    signal_type: ContextSignalType
    target: str = Field(default="", max_length=128)
    occurred_at: str | None = None


class SavedPlaceRecord(BaseModel):
    id: str
    name: str
    latitude: float
    longitude: float
    radius_meters: int
    created_at: str
    updated_at: str


class SavedPlaceCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    radius_meters: int = Field(default=150, ge=50, le=5000)


class SavedPlaceUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    latitude: float | None = Field(default=None, ge=-90.0, le=90.0)
    longitude: float | None = Field(default=None, ge=-180.0, le=180.0)
    radius_meters: int | None = Field(default=None, ge=50, le=5000)


class MascotAssetEntry(BaseModel):
    webp: str = Field(min_length=1)


class MascotIconEntry(BaseModel):
    files: list[str] = Field(default_factory=list)


class MascotManifest(BaseModel):
    states: dict[str, MascotAssetEntry]
    alternates: dict[str, MascotAssetEntry] = Field(default_factory=dict)
    icon: MascotIconEntry = Field(default_factory=MascotIconEntry)


def _rewrite_defs_refs(node: Any) -> Any:
    """Rewrite JSON Schema $defs references to OpenAPI components/schemas references."""
    if isinstance(node, dict):
        mapping = cast(dict[str, Any], node)
        result: dict[str, Any] = {}
        for key, value in mapping.items():
            if key == "$ref" and isinstance(value, str) and value.startswith("#/$defs/"):
                result[key] = value.replace("#/$defs/", "#/components/schemas/", 1)
            else:
                result[key] = _rewrite_defs_refs(value)
        return result
    if isinstance(node, list):
        items = cast(list[Any], node)
        return [_rewrite_defs_refs(item) for item in items]
    return node


def attach_ws_schemas_to_openapi(openapi_schema: dict[str, Any]) -> dict[str, Any]:
    """Attach MascotState, ClientEvent, and ServerEvent under OpenAPI components.schemas."""
    components = openapi_schema.setdefault("components", {})
    schemas: dict[str, Any] = components.setdefault("schemas", {})

    client_schema = TypeAdapter(ClientEvent).json_schema(
        ref_template="#/components/schemas/{model}"
    )
    server_schema = TypeAdapter(ServerEvent).json_schema(
        ref_template="#/components/schemas/{model}"
    )
    mascot_schema = TypeAdapter(MascotState).json_schema(
        ref_template="#/components/schemas/{model}"
    )

    for raw in (client_schema, server_schema, mascot_schema):
        defs = raw.pop("$defs", {})
        if isinstance(defs, dict):
            typed_defs = cast(dict[str, Any], defs)
            for def_name, def_schema in typed_defs.items():
                schemas[def_name] = _rewrite_defs_refs(def_schema)

    schemas["MascotState"] = _rewrite_defs_refs(mascot_schema)
    schemas["ClientEvent"] = _rewrite_defs_refs(client_schema)
    schemas["ServerEvent"] = _rewrite_defs_refs(server_schema)
    return openapi_schema


def build_ws_events_json_schema() -> dict[str, Any]:
    """Build standalone JSON Schema 2020-12 for WebSocket ClientEvent and ServerEvent."""
    schema = TypeAdapter(WebSocketEventEnvelope).json_schema(mode="serialization")
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["title"] = "PurrcyWebSocketEvents"
    return schema


def export_contracts(output_dir: Path) -> tuple[Path, Path]:
    """Deterministically export OpenAPI 3.1 and WebSocket JSON Schema files."""
    from purrcy.app import create_app

    output_dir.mkdir(parents=True, exist_ok=True)
    app = create_app()
    openapi_schema = app.openapi()
    ws_schema = build_ws_events_json_schema()

    openapi_path = output_dir / "openapi.json"
    ws_path = output_dir / "ws-events.schema.json"

    openapi_path.write_text(
        json.dumps(openapi_schema, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    ws_path.write_text(
        json.dumps(ws_schema, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return openapi_path, ws_path


def validate_mascot_manifest(manifest_path: Path) -> None:
    """Validate exported mascot manifest against MascotState and verify all asset files."""
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Mascot manifest not found: {manifest_path}")

    manifest = MascotManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    assets_dir = manifest_path.parent

    expected_states = {state.value for state in MascotState}
    actual_states = set(manifest.states.keys())
    missing_states = expected_states - actual_states
    extra_states = actual_states - expected_states
    if missing_states or extra_states:
        raise ValueError(
            f"Mascot manifest states mismatch: missing={sorted(missing_states)}, "
            f"extra={sorted(extra_states)}"
        )

    def _check_asset(filename: str, label: str) -> None:
        if not filename:
            raise ValueError(f"Invalid asset filename for {label}")
        asset_path = (assets_dir / filename).resolve()
        if not asset_path.is_file() or asset_path.stat().st_size == 0:
            raise ValueError(f"Missing or empty mascot asset for {label}: {asset_path}")

    for state_name, entry in manifest.states.items():
        _check_asset(entry.webp, f"states.{state_name}.webp")

    for alt_name, entry in manifest.alternates.items():
        _check_asset(entry.webp, f"alternates.{alt_name}.webp")

    for idx, filename in enumerate(manifest.icon.files):
        _check_asset(filename, f"icon.files[{idx}]")
