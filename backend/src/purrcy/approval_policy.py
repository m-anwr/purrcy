"""Deep Approval Gate policy module (ADR-0011, ADR-0015, ADR-0025).

Consolidates pre-approval hard blocks, Routine-scoped pre-approval checks,
async preview staging (returned by value, with zero shared singleton state),
single-pass gate evaluation (rule / Standing Approval / Turn Grant / user),
Approval Judge consultation, and post-decision grant application behind one
stateless-per-call interface.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from purrcy.approval_judge import judge_action
from purrcy.autonomy import (
    DEFAULT_AUTONOMY_LEVEL,
    AutonomyLevel,
    add_standing_approval,
    classify_path,
    get_autonomy_level,
    get_standing_approvals,
)
from purrcy.browser_policy import (
    HIGH_RISK_BROWSER_TOOLS,
    STANDARD_UI_BROWSER_TOOLS,
    WEB_TAINT_RISK_BADGE,
    BrowserApprovalPreview,
    BrowserExecutionContext,
    build_browser_approval_preview,
    check_credential_read_path,
    check_credential_upload_path,
    evaluate_navigation_url,
    is_path_within_dir,
    is_safe_downloads_glob,
    normalize_origin,
)
from purrcy.config import BrowserConfig, McpConfig, ToolsConfig
from purrcy.contracts import StandingApprovalItem
from purrcy.deps import LLMRouter
from purrcy.mcp_servers import (
    McpInstallError,
    McpInstallPlan,
    McpServerService,
    McpStatus,
    mcp_status_payload,
    parse_namespaced_tool_name,
)
from purrcy.paths import HostPaths
from purrcy.shell_policy import shell_gated_prefixes, shell_matches_floor, shell_needs_gate
from purrcy.skills import (
    PreparedSkillInstall,
    SkillInstallError,
    SkillManager,
    SkillStatus,
    skill_status_payload,
)
from purrcy.web_access import WebStatus, canonicalize_url, evaluate_web_url

if TYPE_CHECKING:
    from purrcy.captured_notifications import CapturedNotificationRecord
    from purrcy.db import Database

ApprovalPreview = BrowserApprovalPreview
PolicyOutcome = Literal["allow", "block", "gate"]
ApprovalDecisionKind = Literal[
    "approve",
    "approve_site_task",
    "approve_standing",
    "approve_task",
    "reject",
    "expired",
]


@dataclass(frozen=True, slots=True)
class PreparedArtifact:
    """Network- or DB-staged artifact carried by value from policy evaluation to execution."""

    skill_install: PreparedSkillInstall | None = None
    mcp_install: McpInstallPlan | None = None
    notification_reply: tuple[CapturedNotificationRecord, str] | None = None
    prepare_error: str | None = None


@dataclass(frozen=True, slots=True)
class RoutinePolicyScope:
    """Pre-approved capability scope for an unattended Routine run."""

    allowed_commands: Sequence[str] = ()
    allowed_mcp_servers: Sequence[str] = ()
    allowed_android_capabilities: Sequence[str] = ()
    allow_memory_context: bool = False
    allow_reminders: bool = False
    allow_alarm_reminders: bool = False
    allow_notification_reply: bool = False
    allow_emergency_ring: bool = False


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    """Single-call outcome of ApprovalPolicyEngine.evaluate()."""

    outcome: PolicyOutcome
    auto_origin: str = "rule"
    block_payload: str | None = None
    preview: ApprovalPreview | None = None
    standing_grant_label: str | None = None
    task_grant_label: str | None = None
    approval_reason: str | None = None
    prepared: PreparedArtifact = field(default_factory=PreparedArtifact)
    hard_floor: bool = False


@dataclass(frozen=True, slots=True)
class PolicyToolMetadata:
    """Tool-set constants injected from the tool definitions to avoid circular imports."""

    auto_approved_tools: frozenset[str]
    all_browser_tools: frozenset[str]
    read_only_browser_tools: frozenset[str]
    browser_handoff_tool_name: str
    web_taint_escalated_read_tools: frozenset[str]
    routine_tool_names: frozenset[str]
    routine_mutation_verbs: frozenset[str]
    routine_foreground_only: str
    skill_install_tool_name: str
    skill_load_tool_name: str
    mcp_install_tool_name: str
    captured_notification_tool_names: frozenset[str]
    device_tool_read_only_names: frozenset[str]
    device_tool_mutating_names: frozenset[str]
    android_tool_to_capability: dict[str, str]
    android_reply_notification_tool_name: str
    android_ring_alarm_tool_name: str
    android_send_sms_tool_name: str
    android_call_phone_tool_name: str
    build_preview: Callable[[str, dict[str, Any]], tuple[str, str]]
    truncate_head_tail: Callable[[str, int], tuple[str, bool]]
    is_shell_command_allowlisted: Callable[[str, Sequence[str]], bool]


class ApprovalPolicyEngine:
    """Deep module owning all Approval Gate policy decisions and grant mutations."""

    def __init__(
        self,
        *,
        db: Database,
        config: ToolsConfig,
        browser_config: BrowserConfig,
        scratch_dir: Path,
        host_paths: HostPaths | None,
        metadata: PolicyToolMetadata,
        mcp_config: McpConfig | None = None,
        mcp_servers: McpServerService | None = None,
        skill_manager: SkillManager | None = None,
        resolve_reply_notification: Callable[
            [dict[str, Any]], Awaitable[tuple[CapturedNotificationRecord | None, str, str | None]]
        ]
        | None = None,
        get_browser_downloads_dir: Callable[[], Path | None] | None = None,
        get_browser_traces_dir: Callable[[], Path | None] | None = None,
        get_active_browser_url: Callable[[], str | None] | None = None,
        get_latest_snapshot_refs: Callable[[], dict[str, str]] | None = None,
        is_web_enabled: Callable[[], bool] | None = None,
        is_skills_enabled: Callable[[], bool] | None = None,
        is_captured_notifications_enabled: Callable[[], bool] | None = None,
        is_device_tools_enabled: Callable[[], bool] | None = None,
    ) -> None:
        self._db = db
        self._config = config
        self._browser_config = browser_config
        self._scratch_dir = scratch_dir.expanduser().resolve()
        self._host_paths = host_paths
        self._meta = metadata
        self._mcp_config = mcp_config or McpConfig()
        self._mcp_servers = mcp_servers
        self._skill_manager = skill_manager
        self._resolve_reply_notification = resolve_reply_notification
        self._get_browser_downloads_dir = get_browser_downloads_dir or (lambda: None)
        self._get_browser_traces_dir = get_browser_traces_dir or (lambda: None)
        self._get_active_browser_url = get_active_browser_url or (lambda: None)
        def _empty_refs() -> dict[str, str]:
            return {}

        self._get_latest_snapshot_refs = get_latest_snapshot_refs or _empty_refs
        self._is_web_enabled = is_web_enabled or (lambda: False)
        self._is_skills_enabled = is_skills_enabled or (lambda: False)
        self._is_captured_notifications_enabled = is_captured_notifications_enabled or (
            lambda: False
        )
        self._is_device_tools_enabled = is_device_tools_enabled or (lambda: False)
        self._autonomy_level: AutonomyLevel = DEFAULT_AUTONOMY_LEVEL
        self._standing_approvals: list[StandingApprovalItem] = []

    @property
    def autonomy_level(self) -> AutonomyLevel:
        return self._autonomy_level

    @autonomy_level.setter
    def autonomy_level(self, value: AutonomyLevel) -> None:
        self._autonomy_level = value

    @property
    def standing_approvals(self) -> list[StandingApprovalItem]:
        return list(self._standing_approvals)

    @standing_approvals.setter
    def standing_approvals(self, items: list[StandingApprovalItem]) -> None:
        self._standing_approvals = list(items)

    @property
    def scratch_dir(self) -> Path:
        return self._scratch_dir

    @property
    def default_working_dir(self) -> Path:
        configured = self._config.default_working_dir.strip()
        if configured:
            return Path(configured).expanduser().resolve()
        return Path.home().resolve()

    async def refresh(self) -> AutonomyLevel:
        """Reload Autonomy Level and Standing Approvals from the Host Node DB."""
        level, _ = await get_autonomy_level(self._db)
        self._autonomy_level = level
        self._standing_approvals = await get_standing_approvals(self._db)
        return level

    def resolve_path(self, raw_path: str) -> Path:
        candidate = Path(raw_path.strip()).expanduser()
        if candidate.is_absolute():
            return candidate
        return (self.default_working_dir / candidate).resolve()

    def _path_zone(self, raw_path: str) -> str:
        return classify_path(
            self.resolve_path(raw_path),
            scratch_dir=self._scratch_dir,
            host_paths=self._host_paths,
        )

    def _shell_working_dir(self, args: dict[str, Any]) -> Path:
        raw_cwd = args.get("working_dir")
        if isinstance(raw_cwd, str) and raw_cwd.strip():
            return self.resolve_path(raw_cwd.strip())
        return self.default_working_dir

    def _credential_upload_block(self, raw_path: str) -> str | None:
        resolved = self.resolve_path(raw_path)
        reason = check_credential_upload_path(resolved, host_paths=self._host_paths)
        if reason is None:
            return None
        return json.dumps(
            {
                "error": "blocked_credential_path",
                "path": str(resolved),
                "message": reason,
            }
        )

    def _is_browser_managed_image(self, raw_path: str) -> bool:
        for root in (self._get_browser_downloads_dir(), self._get_browser_traces_dir()):
            if root is None:
                continue
            if is_path_within_dir(
                raw_path,
                root_dir=root,
                default_working_dir=self.default_working_dir,
                allow_root_dir=False,
            ):
                return True
        return False

    def _requires_approval_careful(self, tool_name: str, args: dict[str, Any]) -> bool:
        if tool_name == self._meta.browser_handoff_tool_name:
            return False
        if tool_name in self._meta.read_only_browser_tools:
            if tool_name == "browser_tabs":
                action = str(args.get("action", "list")).strip().lower()
                return action in ("create", "new")
            return False
        if tool_name in self._meta.auto_approved_tools:
            return False
        if tool_name in ("shell_run", "background_shell_spawn"):
            command = str(args.get("command", ""))
            return not self._meta.is_shell_command_allowlisted(
                command, self._config.shell_allowlist_prefixes
            )
        return True

    def check_pre_approval_block(self, tool_name: str, args: dict[str, Any]) -> str | None:
        """Return a structured JSON error if tool_name + args is unconditionally hard-blocked."""
        if tool_name in self._meta.routine_tool_names:
            return json.dumps(
                {"status": "policy_denied", "message": self._meta.routine_foreground_only}
            )
        if tool_name in ("file_read", "file_list"):
            raw = str(args.get("path", "")).strip()
            if not raw and tool_name == "file_list":
                raw = "."
            if raw:
                resolved = self.resolve_path(raw)
                reason = check_credential_read_path(resolved)
                if reason is not None:
                    return json.dumps(
                        {
                            "error": "blocked_credential_path",
                            "path": str(resolved),
                            "message": reason,
                        }
                    )
        if tool_name == "browser_navigate":
            raw_url = str(args.get("url", "")).strip()
            decision = evaluate_navigation_url(raw_url, self._browser_config)
            if decision.status == "hard_block":
                return json.dumps(
                    {
                        "error": "blocked_origin",
                        "origin": decision.origin,
                        "message": decision.reason or "Navigation target is blocked.",
                    }
                )
        elif tool_name == "browser_tabs":
            action = str(args.get("action", "list")).strip().lower()
            raw_url = args.get("url")
            if action in ("create", "new") and isinstance(raw_url, str) and raw_url.strip():
                decision = evaluate_navigation_url(raw_url, self._browser_config)
                if decision.status == "hard_block":
                    return json.dumps(
                        {
                            "error": "blocked_origin",
                            "origin": decision.origin,
                            "message": decision.reason or "Navigation target is blocked.",
                        }
                    )
        elif tool_name == "browser_file_upload":
            raw_paths = args.get("paths")
            candidates: list[str] = []
            if isinstance(raw_paths, list):
                candidates = [str(p) for p in cast(list[Any], raw_paths)]
            elif isinstance(raw_paths, str) and raw_paths.strip():
                candidates = [raw_paths]
            for raw_p in candidates:
                block = self._credential_upload_block(raw_p)
                if block is not None:
                    return block
        elif tool_name == "attach_image":
            raw_path = args.get("path")
            if (
                isinstance(raw_path, str)
                and raw_path.strip()
                and not self._is_browser_managed_image(raw_path)
            ):
                block = self._credential_upload_block(raw_path)
                if block is not None:
                    return block
        elif tool_name == "web_fetch":
            raw_url = str(args.get("url", "")).strip()
            decision = evaluate_web_url(raw_url, self._browser_config)
            if not decision.allowed or decision.url is None:
                return json.dumps(
                    {
                        "status": WebStatus.POLICY_DENIED.value,
                        "url": raw_url,
                        "retryable": False,
                        "hint": decision.reason or "URL is blocked by web fetch policy.",
                    },
                    sort_keys=True,
                )
        return None

    def routine_tool_allowed(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        scope: RoutinePolicyScope,
        web_tainted: bool = False,
    ) -> tuple[bool, str | None]:
        """Return (allowed, error_message) for a Routine tool call under its pre-approved scope."""
        allowed_caps = set(scope.allowed_android_capabilities)
        if tool_name == "memory_search":
            if not scope.allow_memory_context:
                return (
                    False,
                    "Error: This Routine is not authorized to search personal Memory Entries "
                    "(requires allow_memory_context opt-in).",
                )
            if web_tainted:
                return (
                    False,
                    "Error: Memory search is blocked after reading untrusted web content.",
                )
            return True, None
        if tool_name == "reminder_list":
            if web_tainted:
                return (
                    False,
                    "Error: Reminder reads are blocked after reading untrusted web content.",
                )
            return True, None
        if tool_name == "reminder_upsert":
            if not scope.allow_reminders and not scope.allow_alarm_reminders:
                return (
                    False,
                    "Error: This Routine is not authorized to create or update Reminders.",
                )
            if args.get("alert_mode") == "alarm" and not scope.allow_alarm_reminders:
                return (
                    False,
                    "Error: This Routine is not authorized to schedule Alarm Reminders "
                    "(requires allow_alarm_reminders opt-in).",
                )
            if web_tainted:
                return (
                    False,
                    "Error: Reminder upserts are blocked after reading untrusted web content.",
                )
            return True, None
        if tool_name in ("web_search", "web_fetch"):
            if not self._is_web_enabled():
                return False, "Error: Web tools are disabled on the Host Node."
            if web_tainted:
                return (
                    False,
                    "Error: Web tools are blocked after reading untrusted web content.",
                )
            return True, None
        if tool_name in self._meta.captured_notification_tool_names:
            if not self._is_captured_notifications_enabled():
                return (
                    False,
                    "Error: Captured notification tools require a paired Android device.",
                )
            if "notifications" not in allowed_caps:
                return (
                    False,
                    "Error: This Routine is not authorized to read Android Captured Notifications "
                    "(requires 'notifications' in allowed_android_capabilities).",
                )
            return True, None
        if tool_name in self._meta.device_tool_read_only_names:
            if not self._is_device_tools_enabled():
                return (
                    False,
                    "Error: Android Device Tools require a paired Android device.",
                )
            required_cap = self._meta.android_tool_to_capability.get(tool_name)
            if required_cap not in allowed_caps:
                return (
                    False,
                    f"Error: This Routine is not authorized to use {tool_name} "
                    f"(requires '{required_cap}' in allowed_android_capabilities).",
                )
            return True, None
        if tool_name == self._meta.android_reply_notification_tool_name:
            if not self._is_device_tools_enabled():
                return (
                    False,
                    "Error: Android Device Tools require a paired Android device.",
                )
            if not scope.allow_notification_reply:
                return (
                    False,
                    "Error: This Routine is not authorized to reply to Android notifications.",
                )
            return True, None
        if tool_name == self._meta.android_ring_alarm_tool_name:
            if not self._is_device_tools_enabled():
                return (
                    False,
                    "Error: Android Device Tools require a paired Android device.",
                )
            if not scope.allow_emergency_ring:
                return (
                    False,
                    "Error: This Routine is not authorized to ring the emergency alarm "
                    "(requires allow_emergency_ring opt-in).",
                )
            return True, None
        if tool_name in self._meta.device_tool_mutating_names:
            return (
                False,
                "Error: Mutating Device Tools are not available in Routines.",
            )
        if tool_name == self._meta.skill_load_tool_name:
            if not self._is_skills_enabled():
                return False, "Error: Skills are disabled on the Host Node."
            return True, None
        if tool_name == "file_read":
            if web_tainted:
                return (
                    False,
                    "Error: Local file reads are blocked after reading untrusted web content.",
                )
            raw = str(args.get("path", "")).strip()
            if raw and self._path_zone(raw) in ("credential", "purrcy_protected"):
                return False, "Error: Routines cannot read protected or credential paths."
            return True, None
        if tool_name == "shell_run":
            if web_tainted:
                return (
                    False,
                    "Error: Shell commands are blocked after reading untrusted web content.",
                )
            command = str(args.get("command", ""))
            if shell_needs_gate(
                command,
                allowlist_prefixes=(),
                scratch_dir=self._scratch_dir,
                working_dir=self._shell_working_dir(args),
                extra_prefixes=scope.allowed_commands,
            ):
                return (
                    False,
                    "Error: This shell command is not pre-approved for this Routine.",
                )
            return True, None
        parsed_mcp = parse_namespaced_tool_name(tool_name)
        if parsed_mcp is not None:
            if web_tainted:
                return (
                    False,
                    "Error: MCP tools are blocked after reading untrusted web content.",
                )
            server_name, inner_tool_name = parsed_mcp
            if (
                server_name in scope.allowed_mcp_servers
                and self._mcp_servers is not None
                and self._mcp_servers.is_readonly_tool(server_name, inner_tool_name)
            ):
                return True, None
            return (
                False,
                "Error: This MCP tool is not a pre-approved read-only tool for this Routine.",
            )
        return False, "Error: This tool is not available to Routines."

    async def prepare(self, tool_name: str, args: dict[str, Any]) -> PreparedArtifact:
        """Stage network- or DB-backed approval metadata by value (no shared mutable state)."""
        if tool_name == self._meta.skill_install_tool_name:
            if self._skill_manager is None:
                return PreparedArtifact()
            source = str(args.get("source", "")).strip()
            skill = str(args.get("skill", "")).strip()
            ref = str(args.get("ref", "") or "HEAD").strip() or "HEAD"
            try:
                prepared = await self._skill_manager.prepare_install(source, skill, ref=ref)
            except SkillInstallError as exc:
                return PreparedArtifact(prepare_error=exc.payload())
            except Exception as exc:
                return PreparedArtifact(
                    prepare_error=skill_status_payload(
                        SkillStatus.UNREACHABLE,
                        retryable=True,
                        hint=f"Skill install preparation failed: {exc}",
                    )
                )
            return PreparedArtifact(skill_install=prepared)

        if tool_name == self._meta.mcp_install_tool_name:
            if self._mcp_servers is None or not self._mcp_config.enabled:
                return PreparedArtifact(
                    prepare_error=mcp_status_payload(
                        McpStatus.POLICY_DENIED,
                        retryable=False,
                        hint="Third-party MCP servers are disabled in config.toml.",
                    )
                )
            server_key = str(args.get("server", "")).strip()
            transport_raw = str(args.get("transport", "")).strip() or None
            try:
                plan = await self._mcp_servers.prepare_install(server_key, transport=transport_raw)
            except McpInstallError as exc:
                return PreparedArtifact(prepare_error=exc.payload())
            except Exception as exc:
                return PreparedArtifact(
                    prepare_error=mcp_status_payload(
                        McpStatus.UNREACHABLE,
                        retryable=True,
                        hint=f"MCP install preparation failed: {exc}",
                    )
                )
            return PreparedArtifact(mcp_install=plan)

        if tool_name == self._meta.android_reply_notification_tool_name:
            if self._resolve_reply_notification is None:
                return PreparedArtifact()
            record, reply_text, err_payload = await self._resolve_reply_notification(args)
            if err_payload is not None or record is None:
                return PreparedArtifact(
                    prepare_error=err_payload
                    or json.dumps(
                        {
                            "ok": False,
                            "error_code": "notification_not_found",
                            "error": "Unable to resolve Captured Notification.",
                        },
                        sort_keys=True,
                    )
                )
            return PreparedArtifact(notification_reply=(record, reply_text))

        return PreparedArtifact()

    def _turn_grants(self, browser_context: BrowserExecutionContext | None) -> set[str]:
        return browser_context.local_turn_grants if browser_context is not None else set()

    def _shell_gate_origin(
        self,
        command: str,
        working_dir: Path,
        browser_context: BrowserExecutionContext | None,
    ) -> str:
        config_prefixes = self._config.shell_allowlist_prefixes
        standing_prefixes = [i.value for i in self._standing_approvals if i.kind == "shell_prefix"]
        turn_prefixes = [
            key[len("shell:") :]
            for key in self._turn_grants(browser_context)
            if key.startswith("shell:")
        ]

        def gates(prefixes: list[str]) -> bool:
            return shell_needs_gate(
                command,
                allowlist_prefixes=config_prefixes,
                scratch_dir=self._scratch_dir,
                working_dir=working_dir,
                extra_prefixes=prefixes,
            )

        if not gates([]):
            return "rule"
        if not gates(standing_prefixes):
            return "standing_approval"
        if not gates([*standing_prefixes, *turn_prefixes]):
            return "turn_grant"
        return "user"

    def _write_gate_origin(
        self, raw_path: str, browser_context: BrowserExecutionContext | None
    ) -> str:
        zone = self._path_zone(raw_path)
        if zone == "scratch":
            return "rule"
        if zone == "other":
            resolved = self.resolve_path(raw_path)
            for item in self._standing_approvals:
                if item.kind == "write_path" and resolved.is_relative_to(Path(item.value)):
                    return "standing_approval"
            if f"write:{resolved.parent}" in self._turn_grants(browser_context):
                return "turn_grant"
        return "user"

    def gate_decision(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        browser_context: BrowserExecutionContext | None = None,
        prepared: PreparedArtifact | None = None,
    ) -> tuple[bool, str]:
        """Single-pass gate evaluation returning (needs_gate, origin)."""
        if tool_name in (
            self._meta.skill_install_tool_name,
            self._meta.mcp_install_tool_name,
            self._meta.android_reply_notification_tool_name,
        ):
            if prepared is not None and prepared.prepare_error is not None:
                return False, "rule"
            return True, "user"

        parsed_mcp_tool = parse_namespaced_tool_name(tool_name)
        if parsed_mcp_tool is not None:
            if self._mcp_servers is None or not self._mcp_config.enabled:
                return True, "user"
            needs = self._mcp_servers.needs_approval(*parsed_mcp_tool)
            return (True, "user") if needs else (False, "rule")

        if tool_name in HIGH_RISK_BROWSER_TOOLS:
            return True, "user"

        if tool_name == "web_fetch":
            raw_url = str(args.get("url", "")).strip()
            canonical = canonicalize_url(raw_url)
            if browser_context is not None and browser_context.is_web_source(canonical):
                return False, "rule"
            return True, "user"

        if tool_name == "web_search":
            return False, "rule"

        if tool_name in STANDARD_UI_BROWSER_TOOLS:
            active_origin = normalize_origin(self._get_active_browser_url() or "")
            if (
                active_origin
                and browser_context is not None
                and active_origin in browser_context.approved_interaction_origins
            ):
                return False, "rule"
            return True, "user"

        if tool_name == "browser_navigate":
            raw_url = str(args.get("url", "")).strip()
            decision = evaluate_navigation_url(
                raw_url,
                self._browser_config,
                approved_origins=(
                    browser_context.approved_origins if browser_context is not None else None
                ),
            )
            return (True, "user") if decision.status == "require_approval" else (False, "rule")

        if tool_name == "browser_navigate_back":
            return True, "user"

        if tool_name == "browser_tabs":
            action = str(args.get("action", "list")).strip().lower()
            if action not in ("create", "new"):
                return False, "rule"
            raw_url = args.get("url")
            if isinstance(raw_url, str) and raw_url.strip():
                decision = evaluate_navigation_url(
                    raw_url,
                    self._browser_config,
                    approved_origins=(
                        browser_context.approved_origins if browser_context is not None else None
                    ),
                )
                return (True, "user") if decision.status == "require_approval" else (False, "rule")
            return True, "user"

        if browser_context is not None and browser_context.web_tainted:
            if tool_name == "file_read":
                in_dl = is_path_within_dir(
                    str(args.get("path", "")),
                    root_dir=self._get_browser_downloads_dir(),
                    default_working_dir=self.default_working_dir,
                    allow_root_dir=False,
                )
                return (False, "rule") if in_dl else (True, "user")
            if tool_name == "attach_image":
                raw_path = args.get("path")
                if isinstance(raw_path, str) and raw_path.strip():
                    in_dl = is_path_within_dir(
                        raw_path,
                        root_dir=self._get_browser_downloads_dir(),
                        default_working_dir=self.default_working_dir,
                        allow_root_dir=False,
                    )
                    in_ss = is_path_within_dir(
                        raw_path,
                        root_dir=self._get_browser_traces_dir(),
                        default_working_dir=self.default_working_dir,
                        allow_root_dir=False,
                    )
                    return (False, "rule") if (in_dl or in_ss) else (True, "user")
                return False, "rule"
            if tool_name == "file_list":
                raw_path = str(args.get("path", ".")).strip() or "."
                safe = is_safe_downloads_glob(args.get("glob")) and is_path_within_dir(
                    raw_path,
                    root_dir=self._get_browser_downloads_dir(),
                    default_working_dir=self.default_working_dir,
                    allow_root_dir=True,
                )
                return (False, "rule") if safe else (True, "user")
            if tool_name in self._meta.web_taint_escalated_read_tools:
                return True, "user"
            if tool_name in ("shell_run", "background_shell_spawn"):
                return True, "user"

        if self._autonomy_level == "careful":
            needs = self._requires_approval_careful(tool_name, args)
            return (True, "user") if needs else (False, "rule")

        if tool_name == "file_write":
            origin = self._write_gate_origin(str(args.get("path", "")), browser_context)
            return (origin == "user"), origin

        if tool_name in ("file_read", "file_list"):
            raw = str(args.get("path", "")).strip()
            if not raw and tool_name == "file_list":
                raw = "."
            needs = self._path_zone(raw) in ("credential", "purrcy_protected")
            return (True, "user") if needs else (False, "rule")

        if tool_name in ("shell_run", "background_shell_spawn"):
            origin = self._shell_gate_origin(
                str(args.get("command", "")),
                self._shell_working_dir(args),
                browser_context,
            )
            return (origin == "user"), origin

        needs = self._requires_approval_careful(tool_name, args)
        return (True, "user") if needs else (False, "rule")

    def needs_approval(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        browser_context: BrowserExecutionContext | None = None,
        prepared: PreparedArtifact | None = None,
    ) -> bool:
        needs_gate, _ = self.gate_decision(
            tool_name, args, browser_context=browser_context, prepared=prepared
        )
        return needs_gate

    def _shell_missing_prefixes(self, args: dict[str, Any]) -> list[str] | None:
        standing_prefixes = [i.value for i in self._standing_approvals if i.kind == "shell_prefix"]
        return shell_gated_prefixes(
            str(args.get("command", "")),
            allowlist_prefixes=self._config.shell_allowlist_prefixes,
            scratch_dir=self._scratch_dir,
            working_dir=self._shell_working_dir(args),
            extra_prefixes=standing_prefixes,
        )

    def standing_grant_for(
        self, tool_name: str, args: dict[str, Any]
    ) -> StandingApprovalItem | None:
        if tool_name in ("shell_run", "background_shell_spawn"):
            missing = self._shell_missing_prefixes(args)
            if missing is None or len(missing) != 1:
                return None
            return StandingApprovalItem(kind="shell_prefix", value=missing[0])
        if tool_name == "file_write":
            raw = str(args.get("path", ""))
            if self._path_zone(raw) != "other":
                return None
            return StandingApprovalItem(
                kind="write_path", value=str(self.resolve_path(raw).parent)
            )
        return None

    def turn_grant_keys(self, tool_name: str, args: dict[str, Any]) -> list[str]:
        if tool_name in ("shell_run", "background_shell_spawn"):
            missing = self._shell_missing_prefixes(args)
            if not missing:
                return []
            return [f"shell:{prefix}" for prefix in missing]
        item = self.standing_grant_for(tool_name, args)
        if item is None:
            return []
        return [f"write:{item.value}"]

    def grant_labels(self, tool_name: str, args: dict[str, Any]) -> tuple[str | None, str | None]:
        standing = self.standing_grant_for(tool_name, args)
        turn_keys = self.turn_grant_keys(tool_name, args)
        standing_label: str | None = None
        if standing is not None:
            if standing.kind == "shell_prefix":
                standing_label = f"Always allow `{standing.value}`"
            else:
                standing_label = f"Always allow writes in {standing.value}"
        task_label = "Allow for this task" if turn_keys else None
        return standing_label, task_label

    def is_hard_floor(
        self,
        tool_name: str,
        args: dict[str, Any],
        browser_context: BrowserExecutionContext | None = None,
    ) -> bool:
        if tool_name in self._meta.routine_mutation_verbs or tool_name in (
            self._meta.skill_install_tool_name,
            self._meta.mcp_install_tool_name,
            self._meta.android_reply_notification_tool_name,
            self._meta.android_send_sms_tool_name,
            self._meta.android_call_phone_tool_name,
        ):
            return True
        if browser_context is not None and browser_context.web_tainted:
            return True
        if (
            tool_name == self._meta.browser_handoff_tool_name
            or tool_name in HIGH_RISK_BROWSER_TOOLS
        ):
            return True
        if tool_name == "file_write":
            return self._path_zone(str(args.get("path", ""))) not in ("scratch", "other")
        if tool_name in ("file_read", "file_list"):
            raw = str(args.get("path", "")).strip()
            if not raw and tool_name == "file_list":
                raw = "."
            return self._path_zone(raw) in ("credential", "purrcy_protected")
        if tool_name in ("shell_run", "background_shell_spawn"):
            return shell_matches_floor(
                str(args.get("command", "")),
                scratch_dir=self._scratch_dir,
                working_dir=self._shell_working_dir(args),
            )
        return False

    def build_approval_request(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        browser_context: BrowserExecutionContext | None = None,
        prepared: PreparedArtifact | None = None,
    ) -> ApprovalPreview:
        if tool_name in self._meta.all_browser_tools:
            return build_browser_approval_preview(
                tool_name,
                args,
                active_url=self._get_active_browser_url(),
                ref_map=self._get_latest_snapshot_refs(),
            )
        if (
            tool_name == self._meta.skill_install_tool_name
            and prepared is not None
            and prepared.skill_install is not None
        ):
            staged = prepared.skill_install
            verb = "Update" if staged.is_update else "Install"
            summary = f"{verb} skill {staged.skill_name} from {staged.source}"
            detail, _ = self._meta.truncate_head_tail(staged.approval_detail(), 4096)
            return ApprovalPreview(
                action_summary=summary,
                detail=detail,
                grant_scope_label=None,
                risk_badge=None,
            )
        if (
            tool_name == self._meta.mcp_install_tool_name
            and prepared is not None
            and prepared.mcp_install is not None
        ):
            plan = prepared.mcp_install
            verb = "Update" if plan.is_update else "Install"
            summary = f"{verb} MCP server {plan.server_name} ({plan.version})"
            detail, _ = self._meta.truncate_head_tail(plan.approval_detail(), 4096)
            return ApprovalPreview(
                action_summary=summary,
                detail=detail,
                grant_scope_label=None,
                risk_badge=None,
            )
        if (
            tool_name == self._meta.android_reply_notification_tool_name
            and prepared is not None
            and prepared.notification_reply is not None
        ):
            rec, reply_text = prepared.notification_reply
            label = rec.app_label or rec.package_name
            target_desc = (
                f"{rec.title} on {label} ({rec.package_name})"
                if rec.title
                else f"{label} ({rec.package_name})"
            )
            summary = f"Reply to {target_desc}"
            detail_lines = [
                f"App: {label} ({rec.package_name})",
                f"Chat / Sender: {rec.title or '(none)'}",
                f"Notification ID: {rec.id}",
                "",
                "Reply:",
                reply_text,
            ]
            detail, _ = self._meta.truncate_head_tail("\n".join(detail_lines), 4096)
            return ApprovalPreview(
                action_summary=summary,
                detail=detail,
                grant_scope_label=None,
                risk_badge=(
                    WEB_TAINT_RISK_BADGE
                    if browser_context is not None and browser_context.web_tainted
                    else None
                ),
            )
        parsed_mcp_tool = parse_namespaced_tool_name(tool_name)
        if parsed_mcp_tool is not None:
            server_name, mcp_tool_name = parsed_mcp_tool
            summary = f"Run {mcp_tool_name} on MCP server {server_name}"
            detail, _ = self._meta.truncate_head_tail(
                json.dumps(args, indent=2, sort_keys=True), 4096
            )
            return ApprovalPreview(
                action_summary=summary,
                detail=detail,
                grant_scope_label=None,
                risk_badge=(
                    WEB_TAINT_RISK_BADGE
                    if browser_context is not None and browser_context.web_tainted
                    else None
                ),
            )
        summary, detail = self._meta.build_preview(tool_name, args)
        risk_badge = (
            WEB_TAINT_RISK_BADGE
            if browser_context is not None and browser_context.web_tainted
            else None
        )
        return ApprovalPreview(
            action_summary=summary,
            detail=detail,
            grant_scope_label=None,
            risk_badge=risk_badge,
        )

    async def evaluate(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        browser_context: BrowserExecutionContext | None = None,
        routine_scope: RoutinePolicyScope | None = None,
        intent_text: str = "",
        llm_router: LLMRouter | None = None,
        on_judge_start: Callable[[], Awaitable[None]] | None = None,
        custom_preview: ApprovalPreview | None = None,
        skip_pre_block: bool = False,
    ) -> PolicyDecision:
        """Evaluate a proposed Tool Run through all policy layers in a single stateless call."""
        if not skip_pre_block:
            pre_block = self.check_pre_approval_block(tool_name, args)
            if pre_block is not None:
                return PolicyDecision(outcome="block", auto_origin="rule", block_payload=pre_block)

        if routine_scope is not None:
            web_tainted = browser_context.web_tainted if browser_context is not None else False
            allowed, deny_message = self.routine_tool_allowed(
                tool_name, args, scope=routine_scope, web_tainted=web_tainted
            )
            if not allowed:
                return PolicyDecision(
                    outcome="block",
                    auto_origin="rule",
                    block_payload=deny_message or "Error: This tool is not available to Routines.",
                )
            return PolicyDecision(outcome="allow", auto_origin="rule")

        prepared = await self.prepare(tool_name, args)
        needs_gate, auto_origin = self.gate_decision(
            tool_name, args, browser_context=browser_context, prepared=prepared
        )
        hard_floor = self.is_hard_floor(tool_name, args, browser_context)
        approval_reason: str | None = None

        if (
            needs_gate
            and self._autonomy_level == "auto"
            and not hard_floor
            and llm_router is not None
        ):
            if on_judge_start is not None:
                await on_judge_start()
            judge_allow, judge_reason = await judge_action(
                router=llm_router,
                tool_name=tool_name,
                args=args,
                intent_text=intent_text,
            )
            if judge_allow:
                needs_gate = False
                auto_origin = "judge"
                approval_reason = judge_reason

        if not needs_gate:
            return PolicyDecision(
                outcome="allow",
                auto_origin=auto_origin,
                approval_reason=approval_reason,
                prepared=prepared,
                hard_floor=hard_floor,
            )

        preview = (
            custom_preview
            if custom_preview is not None
            else self.build_approval_request(
                tool_name, args, browser_context=browser_context, prepared=prepared
            )
        )
        standing_label, task_label = self.grant_labels(tool_name, args)
        return PolicyDecision(
            outcome="gate",
            auto_origin="user",
            preview=preview,
            standing_grant_label=standing_label,
            task_grant_label=task_label,
            prepared=prepared,
            hard_floor=hard_floor,
        )

    async def apply_approval_decision(
        self,
        decision: str,
        tool_name: str,
        args: dict[str, Any],
        *,
        browser_context: BrowserExecutionContext | None = None,
    ) -> str:
        """Apply Standing Approval, Turn Grant, or browser origin grants; return decision."""
        normalized = decision
        if normalized == "approve_standing":
            item = self.standing_grant_for(tool_name, args)
            if item is not None:
                await add_standing_approval(self._db, item)
                await self.refresh()
            normalized = "approve"
        elif normalized == "approve_task":
            grant_keys = self.turn_grant_keys(tool_name, args)
            if grant_keys and browser_context is not None:
                browser_context.local_turn_grants.update(grant_keys)
            normalized = "approve"

        if normalized in ("reject", "expired"):
            return normalized

        if browser_context is not None:
            if tool_name == "browser_navigate" or (
                tool_name == "browser_tabs"
                and str(args.get("action", "")).strip().lower() in ("create", "new")
            ):
                raw_nav_url = args.get("url")
                if isinstance(raw_nav_url, str) and raw_nav_url.strip():
                    browser_context.grant_navigation_origin(raw_nav_url)
            elif (
                normalized == "approve_site_task"
                and tool_name in STANDARD_UI_BROWSER_TOOLS
                and self._get_active_browser_url()
            ):
                active_url = self._get_active_browser_url()
                if active_url:
                    browser_context.grant_site_interaction_origin(active_url)

        return normalized
