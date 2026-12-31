"""LocalToolRunner: facade composing ToolRegistry, tool families, and ApprovalPolicyEngine."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from purrcy.approval_policy import (
    ApprovalPolicyEngine,
    PolicyToolMetadata,
    PreparedArtifact,
    RoutinePolicyScope,
)
from purrcy.autonomy import AutonomyLevel, resolve_scratch_dir
from purrcy.browser_handoff import HeadedBrowserLauncher, HeadedBrowserProcess
from purrcy.browser_policy import (
    BrowserApprovalPreview,
    BrowserExecutionContext,
    redact_browser_tool_args,
    redact_url_query,
)
from purrcy.captured_notifications import CapturedNotificationRecord, CapturedNotificationStore
from purrcy.config import BrowserConfig, McpConfig, SkillsConfig, ToolsConfig, WebConfig
from purrcy.contracts import StandingApprovalItem
from purrcy.db import Database
from purrcy.device_tools import DeviceToolDispatcher
from purrcy.mcp_client import BrowserLeaseManager, McpClientManagerProtocol
from purrcy.mcp_servers import McpServerService
from purrcy.paths import HostPaths
from purrcy.quarantined_reader import QuarantinedReader
from purrcy.skills import SkillManager
from purrcy.tools.browser import BrowserTools
from purrcy.tools.device import DeviceToolsAdapter
from purrcy.tools.extensions import ExtensionTools
from purrcy.tools.registry import ToolCallContext, ToolRegistry
from purrcy.tools.schemas import (
    AGENT_TASK_TOOL_SCHEMAS,
    ALL_BROWSER_TOOL_SCHEMAS,
    ALL_BROWSER_TOOLS,
    ANDROID_CALL_PHONE_TOOL_NAME,
    ANDROID_REPLY_NOTIFICATION_SCHEMA,
    ANDROID_REPLY_NOTIFICATION_TOOL_NAME,
    ANDROID_RING_ALARM_TOOL_NAME,
    ANDROID_SEND_SMS_TOOL_NAME,
    ANDROID_TOOL_TO_CAPABILITY,
    AUTO_APPROVED_TOOLS,
    BROWSER_HANDOFF_TOOL_NAME,
    BROWSER_HANDOFF_TOOL_SCHEMA,
    CAPTURED_NOTIFICATION_TOOL_NAMES,
    CAPTURED_NOTIFICATION_TOOL_SCHEMAS,
    DEVICE_TOOL_MUTATING_NAMES,
    DEVICE_TOOL_READ_ONLY_NAMES,
    DEVICE_TOOL_SCHEMAS,
    FOREGROUND_TOOL_SCHEMAS,
    MCP_INSTALL_TOOL_NAME,
    MCP_MANAGEMENT_TOOL_SCHEMAS,
    MEMORY_SEARCH_ROUTINE_SCHEMA,
    READ_ONLY_BROWSER_TOOLS,
    REMINDER_ROUTINE_LIST_SCHEMA,
    REMINDER_ROUTINE_UPSERT_SCHEMA,
    ROUTINE_FOREGROUND_ONLY,
    ROUTINE_MUTATION_VERBS,
    ROUTINE_TOOL_NAMES,
    SKILL_AGENT_TASK_TOOL_SCHEMAS,
    SKILL_FOREGROUND_TOOL_SCHEMAS,
    SKILL_INSTALL_TOOL_NAME,
    SKILL_LOAD_TOOL_NAME,
    TOOL_SCHEMAS,
    WEB_TAINT_ESCALATED_READ_TOOLS,
    WEB_TOOL_SCHEMAS,
    ToolExecutionResult,
    build_approval_preview,
    is_shell_command_allowlisted,
    truncate_head_tail,
)
from purrcy.tools.web import WebTools
from purrcy.tools.workstation import WorkstationTools
from purrcy.web_access import WebAccess


class LocalToolRunner:
    """Composes ToolRegistry, deep tool-family modules, and ApprovalPolicyEngine."""

    def __init__(
        self,
        db: Database,
        config: ToolsConfig,
        *,
        mcp_client: McpClientManagerProtocol | None = None,
        browser_lease: BrowserLeaseManager | None = None,
        browser_config: BrowserConfig | None = None,
        browser_traces_dir: Path | None = None,
        llm_router: Any = None,
        headed_browser_launcher: HeadedBrowserLauncher | None = None,
        paths: HostPaths | None = None,
        host_paths: HostPaths | None = None,
        env: Mapping[str, str] | None = None,
        web_config: WebConfig | None = None,
        web_access: WebAccess | None = None,
        skills_config: SkillsConfig | None = None,
        skill_manager: SkillManager | None = None,
        mcp_config: McpConfig | None = None,
        mcp_servers: McpServerService | None = None,
        captured_notifications: CapturedNotificationStore | None = None,
        device_tool_dispatcher: DeviceToolDispatcher | None = None,
        scratch_dir: Path | None = None,
    ) -> None:
        self._db = db
        self._config = config
        self._mcp_client = mcp_client
        self._browser_config = browser_config or BrowserConfig()
        self._web_config = web_config or WebConfig()
        if web_access is not None:
            resolved_web_access: WebAccess | None = web_access
        elif self._web_config.enabled:
            resolved_web_access = WebAccess(
                config=self._web_config,
                browser_config=self._browser_config,
                db=db,
            )
        else:
            resolved_web_access = None
        self._browser_traces_dir = browser_traces_dir
        resolved_paths = paths or host_paths
        self._paths = resolved_paths
        self._host_paths = resolved_paths
        self._skills_config = skills_config or SkillsConfig()
        if skill_manager is not None:
            self._skill_manager: SkillManager | None = skill_manager
        elif self._skills_config.enabled and resolved_paths is not None:
            self._skill_manager = SkillManager(resolved_paths.skills_dir)
        else:
            self._skill_manager = None
        self._mcp_config = mcp_config or McpConfig()
        self._mcp_servers = mcp_servers
        self._legacy_prepared: tuple[str, str, PreparedArtifact] | None = None
        self._scratch_dir = (scratch_dir or resolve_scratch_dir(env)).expanduser().resolve()
        self._captured_notifications: CapturedNotificationStore | None = (
            captured_notifications or CapturedNotificationStore(db)
        )
        self._device_tool_dispatcher: DeviceToolDispatcher | None = device_tool_dispatcher
        self._has_android_paired_device: bool = False

        self._device_tools = DeviceToolsAdapter(
            captured_notifications=self._captured_notifications,
            device_tool_dispatcher=self._device_tool_dispatcher,
            refresh_android_paired_status=self.refresh_android_paired_status,
            is_captured_notifications_enabled=lambda: self.captured_notifications_enabled,
            is_device_tools_enabled=lambda: self.device_tools_enabled,
        )
        self._policy = ApprovalPolicyEngine(
            db=db,
            config=config,
            browser_config=self._browser_config,
            scratch_dir=self._scratch_dir,
            host_paths=resolved_paths,
            metadata=PolicyToolMetadata(
                auto_approved_tools=AUTO_APPROVED_TOOLS,
                all_browser_tools=ALL_BROWSER_TOOLS,
                read_only_browser_tools=READ_ONLY_BROWSER_TOOLS,
                browser_handoff_tool_name=BROWSER_HANDOFF_TOOL_NAME,
                web_taint_escalated_read_tools=WEB_TAINT_ESCALATED_READ_TOOLS,
                routine_tool_names=ROUTINE_TOOL_NAMES,
                routine_mutation_verbs=frozenset(ROUTINE_MUTATION_VERBS),
                routine_foreground_only=ROUTINE_FOREGROUND_ONLY,
                skill_install_tool_name=SKILL_INSTALL_TOOL_NAME,
                skill_load_tool_name=SKILL_LOAD_TOOL_NAME,
                mcp_install_tool_name=MCP_INSTALL_TOOL_NAME,
                captured_notification_tool_names=CAPTURED_NOTIFICATION_TOOL_NAMES,
                device_tool_read_only_names=DEVICE_TOOL_READ_ONLY_NAMES,
                device_tool_mutating_names=DEVICE_TOOL_MUTATING_NAMES,
                android_tool_to_capability=dict(ANDROID_TOOL_TO_CAPABILITY),
                android_reply_notification_tool_name=ANDROID_REPLY_NOTIFICATION_TOOL_NAME,
                android_ring_alarm_tool_name=ANDROID_RING_ALARM_TOOL_NAME,
                android_send_sms_tool_name=ANDROID_SEND_SMS_TOOL_NAME,
                android_call_phone_tool_name=ANDROID_CALL_PHONE_TOOL_NAME,
                build_preview=build_approval_preview,
                truncate_head_tail=truncate_head_tail,
                is_shell_command_allowlisted=is_shell_command_allowlisted,
            ),
            mcp_config=self._mcp_config,
            mcp_servers=self._mcp_servers,
            skill_manager=self._skill_manager,
            resolve_reply_notification=self._device_tools.resolve_reply_notification,
            get_browser_downloads_dir=lambda: self.browser_downloads_dir,
            get_browser_traces_dir=lambda: self.browser_traces_dir,
            get_active_browser_url=lambda: self._browser_tools.active_browser_url,
            get_latest_snapshot_refs=lambda: self._browser_tools.snapshot_refs_ref,
            is_web_enabled=lambda: self.web_enabled,
            is_skills_enabled=lambda: self.skills_enabled,
            is_captured_notifications_enabled=lambda: self.captured_notifications_enabled,
            is_device_tools_enabled=lambda: self.device_tools_enabled,
        )
        self._workstation_tools = WorkstationTools(
            db=db,
            resolve_path=self._policy.resolve_path,
            get_default_working_dir=lambda: self._policy.default_working_dir,
        )
        self._web_tools = WebTools(web_access=resolved_web_access)
        self._extension_tools = ExtensionTools(
            skills_config=self._skills_config,
            skill_manager=self._skill_manager,
            mcp_config=self._mcp_config,
            mcp_servers=self._mcp_servers,
        )
        self._browser_tools = BrowserTools(
            browser_config=self._browser_config,
            mcp_client=mcp_client,
            browser_lease=browser_lease,
            check_pre_approval_block=self._policy.check_pre_approval_block,
            get_downloads_dir=lambda: self.browser_downloads_dir,
            get_traces_dir=lambda: self.browser_traces_dir,
            llm_router=llm_router,
            headed_browser_launcher=headed_browser_launcher,
            paths=resolved_paths,
            env=env,
        )
        self._registry = ToolRegistry(
            [
                self._workstation_tools,
                self._extension_tools,
                self._web_tools,
                self._device_tools,
                self._browser_tools,
            ]
        )

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    @property
    def policy(self) -> ApprovalPolicyEngine:
        return self._policy

    @property
    def browser_tools(self) -> BrowserTools:
        return self._browser_tools

    @property
    def device_tools(self) -> DeviceToolsAdapter:
        return self._device_tools

    async def refresh_android_paired_status(self) -> bool:
        cursor = await self._db.connection.execute(
            """
            SELECT 1
            FROM paired_devices
            WHERE platform = 'android' AND revoked_at IS NULL
            LIMIT 1
            """
        )
        row = await cursor.fetchone()
        await cursor.close()
        self._has_android_paired_device = row is not None
        return self._has_android_paired_device

    @property
    def captured_notifications_enabled(self) -> bool:
        return bool(self._captured_notifications is not None and self._has_android_paired_device)

    @property
    def device_tools_enabled(self) -> bool:
        return bool(self._device_tool_dispatcher is not None and self._has_android_paired_device)

    async def refresh_autonomy_level(self) -> AutonomyLevel:
        return await self._policy.refresh()

    @property
    def autonomy_level(self) -> AutonomyLevel:
        return self._policy.autonomy_level

    @property
    def scratch_dir(self) -> Path:
        return self._scratch_dir

    @property
    def config_allowlist_prefixes(self) -> list[str]:
        return list(self._config.shell_allowlist_prefixes)

    def scratch_prompt_block(self) -> str:
        return (
            f"Scratch space: a dedicated Scratch Directory at {self._scratch_dir} is available "
            "for throwaway files and temporary command output; prefer it for temporary work.\n\n"
        )

    @property
    def active_browser_url(self) -> str | None:
        return self._browser_tools.active_browser_url

    @property
    def latest_snapshot_refs(self) -> dict[str, str]:
        return self._browser_tools.latest_snapshot_refs

    @property
    def browser_enabled(self) -> bool:
        return bool(self._browser_config.enabled and self._mcp_client is not None)

    @property
    def web_enabled(self) -> bool:
        return bool(self._web_config.enabled and self._web_tools.web_access is not None)

    @property
    def web_access(self) -> WebAccess | None:
        return self._web_tools.web_access

    @property
    def skills_enabled(self) -> bool:
        return bool(self._skills_config.enabled and self._skill_manager is not None)

    @property
    def skill_manager(self) -> SkillManager | None:
        return self._skill_manager

    @property
    def mcp_servers_enabled(self) -> bool:
        return bool(self._mcp_config.enabled and self._mcp_servers is not None)

    @property
    def mcp_servers(self) -> McpServerService | None:
        return self._mcp_servers

    def _mcp_tool_schemas(self) -> list[dict[str, Any]]:
        if not self.mcp_servers_enabled or self._mcp_servers is None:
            return []
        return self._mcp_servers.tool_schemas()

    def skill_catalog_block(self) -> str:
        if not self.skills_enabled or self._skill_manager is None:
            return ""
        catalog = self._skill_manager.catalog_text()
        return f"\n\n{catalog}" if catalog else ""

    def get_foreground_tool_schemas(self) -> list[dict[str, Any]]:
        extra_web = WEB_TOOL_SCHEMAS if self.web_enabled else []
        extra_skills = SKILL_FOREGROUND_TOOL_SCHEMAS if self.skills_enabled else []
        extra_mcp = MCP_MANAGEMENT_TOOL_SCHEMAS if self.mcp_servers_enabled else []
        extra_captured = (
            CAPTURED_NOTIFICATION_TOOL_SCHEMAS if self.captured_notifications_enabled else []
        )
        extra_device = DEVICE_TOOL_SCHEMAS if self.device_tools_enabled else []
        extra_browser = (
            [*ALL_BROWSER_TOOL_SCHEMAS, BROWSER_HANDOFF_TOOL_SCHEMA] if self.browser_enabled else []
        )
        return [
            *FOREGROUND_TOOL_SCHEMAS,
            *extra_web,
            *extra_skills,
            *extra_mcp,
            *extra_captured,
            *extra_device,
            *self._mcp_tool_schemas(),
            *extra_browser,
        ]

    def get_agent_task_tool_schemas(self) -> list[dict[str, Any]]:
        extra_web = WEB_TOOL_SCHEMAS if self.web_enabled else []
        extra_skills = SKILL_AGENT_TASK_TOOL_SCHEMAS if self.skills_enabled else []
        extra_captured = (
            CAPTURED_NOTIFICATION_TOOL_SCHEMAS if self.captured_notifications_enabled else []
        )
        extra_device = DEVICE_TOOL_SCHEMAS if self.device_tools_enabled else []
        extra_browser = (
            [*ALL_BROWSER_TOOL_SCHEMAS, BROWSER_HANDOFF_TOOL_SCHEMA] if self.browser_enabled else []
        )
        return [
            *AGENT_TASK_TOOL_SCHEMAS,
            *extra_web,
            *extra_skills,
            *extra_captured,
            *extra_device,
            *self._mcp_tool_schemas(),
            *extra_browser,
        ]

    def get_routine_tool_schemas(
        self,
        *,
        allowed_mcp_servers: Sequence[str] = (),
        allowed_android_capabilities: Sequence[str] = (),
        allow_memory_context: bool = False,
        allow_reminders: bool = False,
        allow_notification_reply: bool = False,
        allow_emergency_ring: bool = False,
    ) -> list[dict[str, Any]]:
        allowed_caps = frozenset(allowed_android_capabilities)
        base = [
            schema
            for schema in TOOL_SCHEMAS
            if schema.get("function", {}).get("name") in ("file_read", "shell_run")
        ]
        extra_web = WEB_TOOL_SCHEMAS if self.web_enabled else []
        extra_skills = SKILL_AGENT_TASK_TOOL_SCHEMAS if self.skills_enabled else []
        extra_captured = (
            CAPTURED_NOTIFICATION_TOOL_SCHEMAS
            if self.captured_notifications_enabled and "notifications" in allowed_caps
            else []
        )
        extra_device: list[dict[str, Any]] = []
        if self.device_tools_enabled:
            extra_device.extend(
                s
                for s in DEVICE_TOOL_SCHEMAS
                if (tool_name := s.get("function", {}).get("name")) in DEVICE_TOOL_READ_ONLY_NAMES
                and ANDROID_TOOL_TO_CAPABILITY.get(str(tool_name)) in allowed_caps
            )
            if allow_notification_reply:
                extra_device.append(ANDROID_REPLY_NOTIFICATION_SCHEMA)
            if allow_emergency_ring:
                ring_schema = next(
                    (
                        s
                        for s in DEVICE_TOOL_SCHEMAS
                        if s.get("function", {}).get("name") == ANDROID_RING_ALARM_TOOL_NAME
                    ),
                    None,
                )
                if ring_schema is not None:
                    extra_device.append(ring_schema)
        extra_mcp = (
            self._mcp_servers.readonly_tool_schemas(allowed_mcp_servers)
            if self._mcp_servers is not None and allowed_mcp_servers
            else []
        )
        extra_reminders = [REMINDER_ROUTINE_LIST_SCHEMA]
        if allow_reminders:
            extra_reminders.append(REMINDER_ROUTINE_UPSERT_SCHEMA)
        extra_memory = [MEMORY_SEARCH_ROUTINE_SCHEMA] if allow_memory_context else []
        return [
            *base,
            *extra_web,
            *extra_skills,
            *extra_captured,
            *extra_device,
            *extra_mcp,
            *extra_reminders,
            *extra_memory,
        ]

    @property
    def default_working_dir(self) -> Path:
        return self._policy.default_working_dir

    @property
    def browser_downloads_dir(self) -> Path | None:
        configured = self._browser_config.downloads_dir.strip()
        if configured:
            return Path(configured).expanduser().resolve()
        if self._paths is not None:
            return self._paths.browser_downloads_dir.expanduser().resolve()
        return None

    @property
    def browser_traces_dir(self) -> Path | None:
        if self._browser_traces_dir is not None:
            return self._browser_traces_dir
        if self._paths is not None:
            return self._paths.browser_traces_dir
        return None

    def resolve_path(self, raw_path: str) -> Path:
        return self._policy.resolve_path(raw_path)

    def routine_tool_allowed(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        allowed_commands: Sequence[str],
        allowed_mcp_servers: Sequence[str],
        web_tainted: bool,
        allowed_android_capabilities: Sequence[str] = (),
        allow_memory_context: bool = False,
        allow_reminders: bool = False,
        allow_alarm_reminders: bool = False,
        allow_notification_reply: bool = False,
        allow_emergency_ring: bool = False,
    ) -> tuple[bool, str | None]:
        scope = RoutinePolicyScope(
            allowed_commands=allowed_commands,
            allowed_mcp_servers=allowed_mcp_servers,
            allowed_android_capabilities=allowed_android_capabilities,
            allow_memory_context=allow_memory_context,
            allow_reminders=allow_reminders,
            allow_alarm_reminders=allow_alarm_reminders,
            allow_notification_reply=allow_notification_reply,
            allow_emergency_ring=allow_emergency_ring,
        )
        return self._policy.routine_tool_allowed(
            tool_name, args, scope=scope, web_tainted=web_tainted
        )

    def check_pre_approval_block(self, tool_name: str, args: dict[str, Any]) -> str | None:
        return self._policy.check_pre_approval_block(tool_name, args)

    @staticmethod
    def _legacy_prepare_key(tool_name: str, args: dict[str, Any]) -> str:
        return json.dumps({"tool": tool_name, "args": args}, sort_keys=True, default=str)

    def _matching_legacy_prepared(
        self, tool_name: str, args: dict[str, Any]
    ) -> PreparedArtifact | None:
        if self._legacy_prepared is None:
            return None
        cached_tool, cached_key, artifact = self._legacy_prepared
        if cached_tool == tool_name and cached_key == self._legacy_prepare_key(tool_name, args):
            return artifact
        return None

    async def prepare_approval_preview(self, tool_name: str, args: dict[str, Any]) -> None:
        artifact = await self._policy.prepare(tool_name, args)
        self._legacy_prepared = (tool_name, self._legacy_prepare_key(tool_name, args), artifact)

    def needs_approval(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        browser_context: BrowserExecutionContext | None = None,
        prepared: PreparedArtifact | None = None,
    ) -> bool:
        effective_prepared = prepared or self._matching_legacy_prepared(tool_name, args)
        return self._policy.needs_approval(
            tool_name, args, browser_context=browser_context, prepared=effective_prepared
        )

    def gate_decision(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        browser_context: BrowserExecutionContext | None = None,
        prepared: PreparedArtifact | None = None,
    ) -> tuple[bool, str]:
        effective_prepared = prepared or self._matching_legacy_prepared(tool_name, args)
        return self._policy.gate_decision(
            tool_name, args, browser_context=browser_context, prepared=effective_prepared
        )

    def standing_grant_for(
        self, tool_name: str, args: dict[str, Any]
    ) -> StandingApprovalItem | None:
        return self._policy.standing_grant_for(tool_name, args)

    def turn_grant_keys(self, tool_name: str, args: dict[str, Any]) -> list[str]:
        return self._policy.turn_grant_keys(tool_name, args)

    def turn_grant_key(self, tool_name: str, args: dict[str, Any]) -> str | None:
        keys = self._policy.turn_grant_keys(tool_name, args)
        return keys[0] if keys else None

    def grant_labels(self, tool_name: str, args: dict[str, Any]) -> tuple[str | None, str | None]:
        return self._policy.grant_labels(tool_name, args)

    def is_hard_floor(
        self,
        tool_name: str,
        args: dict[str, Any],
        browser_context: BrowserExecutionContext | None = None,
    ) -> bool:
        return self._policy.is_hard_floor(tool_name, args, browser_context)

    def build_approval_request(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        browser_context: BrowserExecutionContext | None = None,
        prepared: PreparedArtifact | None = None,
    ) -> BrowserApprovalPreview:
        effective_prepared = prepared or self._matching_legacy_prepared(tool_name, args)
        return self._policy.build_approval_request(
            tool_name, args, browser_context=browser_context, prepared=effective_prepared
        )

    def redact_args_for_trace(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        if tool_name in ALL_BROWSER_TOOLS:
            return redact_browser_tool_args(
                tool_name, args, ref_map=self._browser_tools.snapshot_refs_ref
            )
        if tool_name in ("web_fetch", "android_open_url"):
            raw_url = str(args.get("url", ""))
            return {**args, "url": redact_url_query(raw_url)}
        return args

    async def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        lease_owner: str | None = None,
        browser_context: BrowserExecutionContext | None = None,
        request_redirect_approval: Callable[[BrowserApprovalPreview], Awaitable[bool]]
        | None = None,
        execution_id: str | None = None,
        tool_run_id: str | None = None,
        active_llm_role: str = "chat",
        progress_callback: Callable[[str], Awaitable[None]] | None = None,
        is_foreground: bool = True,
        quarantined_reader: QuarantinedReader | None = None,
        prepared: PreparedArtifact | None = None,
    ) -> ToolExecutionResult:
        started = time.monotonic()
        effective_prepared = prepared or self._matching_legacy_prepared(tool_name, args)
        if prepared is None and effective_prepared is not None:
            self._legacy_prepared = None
        ctx = ToolCallContext(
            started=started,
            lease_owner=lease_owner,
            browser_context=browser_context,
            request_redirect_approval=request_redirect_approval,
            execution_id=execution_id,
            tool_run_id=tool_run_id,
            active_llm_role=active_llm_role,
            progress_callback=progress_callback,
            is_foreground=is_foreground,
            quarantined_reader=quarantined_reader,
            prepared=effective_prepared,
        )
        return await self._registry.execute(tool_name, args, ctx)

    async def resolve_reply_notification(
        self, args: dict[str, Any]
    ) -> tuple[CapturedNotificationRecord | None, str, str | None]:
        return await self._device_tools.resolve_reply_notification(args)

    def prepare_browser_handoff(
        self,
        args: dict[str, Any],
        *,
        lease_owner: str | None,
        started: float,
    ) -> tuple[str, str | None, str | None, ToolExecutionResult | None]:
        return self._browser_tools.prepare_browser_handoff(
            args, lease_owner=lease_owner, started=started
        )

    async def open_workstation_browser_for_handoff(
        self,
        url: str | None,
    ) -> HeadedBrowserProcess:
        return await self._browser_tools.open_workstation_browser_for_handoff(url)

    async def resume_after_browser_handoff(
        self,
        url: str | None,
        *,
        lease_owner: str | None,
        started: float,
        browser_context: BrowserExecutionContext | None = None,
    ) -> ToolExecutionResult:
        return await self._browser_tools.resume_after_browser_handoff(
            url,
            lease_owner=lease_owner,
            started=started,
            browser_context=browser_context,
        )
