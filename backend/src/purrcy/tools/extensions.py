"""ExtensionTools: Skill search/load/install and third-party MCP Server tools."""

from __future__ import annotations

import json
import time
from typing import Any

from purrcy.config import McpConfig, SkillsConfig
from purrcy.mcp_servers import (
    McpInstallError,
    McpServerService,
    McpStatus,
    mcp_status_payload,
    parse_namespaced_tool_name,
)
from purrcy.skills import (
    SkillInstallError,
    SkillManager,
    SkillStatus,
    skill_status_payload,
)
from purrcy.tools.registry import ToolCallContext, package_tool_output
from purrcy.tools.schemas import (
    DB_OUTPUT_MAX_BYTES,
    LLM_OUTPUT_MAX_BYTES,
    MCP_INSTALL_TOOL_NAME,
    MCP_MANAGEMENT_TOOL_NAMES,
    MCP_SEARCH_TOOL_NAME,
    SKILL_LOAD_TOOL_NAME,
    SKILL_SEARCH_TOOL_NAME,
    SKILL_TOOL_NAMES,
    ToolExecutionResult,
    truncate_head_tail,
)
from purrcy.traces import sanitize_text
from purrcy.web_access import wrap_untrusted_content


class ExtensionTools:
    """Deep tool-family module for Skills and third-party MCP Servers."""

    def __init__(
        self,
        *,
        skills_config: SkillsConfig,
        skill_manager: SkillManager | None,
        mcp_config: McpConfig,
        mcp_servers: McpServerService | None,
    ) -> None:
        self._skills_config = skills_config
        self._skill_manager = skill_manager
        self._mcp_config = mcp_config
        self._mcp_servers = mcp_servers

    def can_handle(self, tool_name: str) -> bool:
        return (
            tool_name in SKILL_TOOL_NAMES
            or tool_name in MCP_MANAGEMENT_TOOL_NAMES
            or tool_name.startswith("mcp__")
        )

    async def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        if tool_name in SKILL_TOOL_NAMES:
            return await self._execute_skill_tool(tool_name, args, ctx)
        return await self._execute_mcp_tool(tool_name, args, ctx)

    async def _execute_skill_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        manager = self._skill_manager
        if manager is None or not self._skills_config.enabled:
            payload = skill_status_payload(
                SkillStatus.POLICY_DENIED,
                retryable=False,
                hint="Skills are disabled in config.toml.",
            )
            return package_tool_output(payload, ok=False, exit_code=None, started=ctx.started)
        if tool_name != SKILL_LOAD_TOOL_NAME and not ctx.is_foreground:
            payload = skill_status_payload(
                SkillStatus.POLICY_DENIED,
                retryable=False,
                hint=(
                    "skill_search and skill_install are only available in the foreground "
                    "conversation, not in Agent Tasks."
                ),
            )
            return package_tool_output(payload, ok=False, exit_code=None, started=ctx.started)

        if tool_name == SKILL_LOAD_TOOL_NAME:
            name = str(args.get("name", "")).strip()
            try:
                text = manager.load(name)
            except SkillInstallError as exc:
                return package_tool_output(
                    exc.payload(), ok=False, exit_code=1, started=ctx.started
                )
            return package_tool_output(text, ok=True, exit_code=0, started=ctx.started)

        if tool_name == SKILL_SEARCH_TOOL_NAME:
            query = str(args.get("query", "")).strip()
            if not query:
                payload = skill_status_payload(
                    SkillStatus.POLICY_DENIED, retryable=False, hint="'query' is required."
                )
                return package_tool_output(payload, ok=False, exit_code=1, started=ctx.started)
            raw_limit = args.get("limit", 8)
            try:
                limit = max(1, min(int(raw_limit), 20)) if raw_limit is not None else 8
            except (TypeError, ValueError):
                limit = 8
            try:
                entries = await manager.search(query, limit=limit)
            except SkillInstallError as exc:
                return package_tool_output(
                    exc.payload(), ok=False, exit_code=1, started=ctx.started
                )
            duration_ms = int((time.monotonic() - ctx.started) * 1000)
            body = json.dumps(
                [
                    {
                        "source": entry.source,
                        "skill": entry.skill_id,
                        "name": entry.name,
                        "installs": entry.installs,
                    }
                    for entry in entries
                ],
                indent=2,
            )
            llm_body, llm_truncated = truncate_head_tail(body, LLM_OUTPUT_MAX_BYTES)
            header = f"skill_search status=ok results={len(entries)}"
            wrapped = wrap_untrusted_content(llm_body, origin="skills.sh", kind="skill_search")
            db_body, db_truncated = truncate_head_tail(sanitize_text(body), DB_OUTPUT_MAX_BYTES)
            if ctx.browser_context is not None:
                ctx.browser_context.mark_web_tainted()
            return ToolExecutionResult(
                ok=True,
                llm_output=f"{header}\n{wrapped}",
                db_output=f"{header}\n{db_body}",
                truncated=db_truncated or llm_truncated,
                exit_code=0,
                duration_ms=duration_ms,
            )

        # skill_install: commit the staged, user-approved payload (or prepare on demand).
        if ctx.prepared is not None and ctx.prepared.prepare_error is not None:
            return package_tool_output(
                ctx.prepared.prepare_error, ok=False, exit_code=1, started=ctx.started
            )
        staged = ctx.prepared.skill_install if ctx.prepared is not None else None
        try:
            if staged is None:
                source = str(args.get("source", "")).strip()
                skill = str(args.get("skill", "")).strip()
                ref = str(args.get("ref", "") or "HEAD").strip() or "HEAD"
                staged = await manager.prepare_install(source, skill, ref=ref)
            payload = manager.commit_install(staged)
        except SkillInstallError as exc:
            return package_tool_output(exc.payload(), ok=False, exit_code=1, started=ctx.started)
        return package_tool_output(payload, ok=True, exit_code=0, started=ctx.started)

    async def _execute_mcp_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        service = self._mcp_servers
        if service is None or not self._mcp_config.enabled:
            payload = mcp_status_payload(
                McpStatus.POLICY_DENIED,
                retryable=False,
                hint="Third-party MCP servers are disabled in config.toml.",
            )
            return package_tool_output(payload, ok=False, exit_code=None, started=ctx.started)

        if tool_name == MCP_SEARCH_TOOL_NAME:
            if not ctx.is_foreground:
                payload = mcp_status_payload(
                    McpStatus.POLICY_DENIED,
                    retryable=False,
                    hint="mcp_search is only available in the foreground conversation.",
                )
                return package_tool_output(payload, ok=False, exit_code=None, started=ctx.started)
            query = str(args.get("query", "")).strip()
            if not query:
                payload = mcp_status_payload(
                    McpStatus.POLICY_DENIED, retryable=False, hint="'query' is required."
                )
                return package_tool_output(payload, ok=False, exit_code=1, started=ctx.started)
            raw_limit = args.get("limit", 8)
            try:
                limit = max(1, min(int(raw_limit), 20)) if raw_limit is not None else 8
            except (TypeError, ValueError):
                limit = 8
            try:
                entries = await service.search(query, limit=limit)
            except McpInstallError as exc:
                return package_tool_output(
                    exc.payload(), ok=False, exit_code=1, started=ctx.started
                )
            duration_ms = int((time.monotonic() - ctx.started) * 1000)
            body = json.dumps(
                [
                    {
                        "name": entry.name,
                        "description": entry.description,
                        "version": entry.version,
                        "packages": [
                            {
                                "registryType": pkg.registry_type,
                                "identifier": pkg.identifier,
                                "version": pkg.version,
                            }
                            for pkg in entry.packages
                        ],
                        "remotes": [
                            {"type": remote.type, "url": remote.url} for remote in entry.remotes
                        ],
                    }
                    for entry in entries
                ],
                indent=2,
            )
            llm_body, llm_truncated = truncate_head_tail(body, LLM_OUTPUT_MAX_BYTES)
            header = f"mcp_search status=ok results={len(entries)}"
            wrapped = wrap_untrusted_content(llm_body, origin="mcp-registry", kind="mcp_search")
            db_body, db_truncated = truncate_head_tail(sanitize_text(body), DB_OUTPUT_MAX_BYTES)
            if ctx.browser_context is not None:
                ctx.browser_context.mark_web_tainted()
            return ToolExecutionResult(
                ok=True,
                llm_output=f"{header}\n{wrapped}",
                db_output=f"{header}\n{db_body}",
                truncated=db_truncated or llm_truncated,
                exit_code=0,
                duration_ms=duration_ms,
            )

        if tool_name == MCP_INSTALL_TOOL_NAME:
            if not ctx.is_foreground:
                payload = mcp_status_payload(
                    McpStatus.POLICY_DENIED,
                    retryable=False,
                    hint="mcp_install is only available in the foreground conversation.",
                )
                return package_tool_output(payload, ok=False, exit_code=None, started=ctx.started)
            key = str(args.get("server", "")).strip()
            if ctx.prepared is not None and ctx.prepared.prepare_error is not None:
                return package_tool_output(
                    ctx.prepared.prepare_error, ok=False, exit_code=1, started=ctx.started
                )
            plan = ctx.prepared.mcp_install if ctx.prepared is not None else None
            try:
                if plan is None:
                    transport_raw = str(args.get("transport", "")).strip() or None
                    plan = await service.prepare_install(key, transport=transport_raw)
                payload = await service.commit_install(plan)
            except McpInstallError as exc:
                return package_tool_output(
                    exc.payload(), ok=False, exit_code=1, started=ctx.started
                )
            return package_tool_output(payload, ok=True, exit_code=0, started=ctx.started)

        parsed = parse_namespaced_tool_name(tool_name)
        if parsed is None:
            return package_tool_output(
                f"Unknown tool: {tool_name}", ok=False, exit_code=None, started=ctx.started
            )
        server_name, mcp_tool_name = parsed
        record = service.server_record(server_name)
        if record is None or not record["enabled"]:
            payload = mcp_status_payload(
                McpStatus.POLICY_DENIED,
                retryable=False,
                hint=f"MCP server '{server_name}' is not installed or is disabled.",
            )
            return package_tool_output(payload, ok=False, exit_code=1, started=ctx.started)
        try:
            mcp_result = await service.call_tool(server_name, mcp_tool_name, args)
        except Exception as exc:
            payload = mcp_status_payload(
                McpStatus.UNREACHABLE,
                retryable=True,
                hint=f"MCP tool '{tool_name}' failed: {exc}",
            )
            return package_tool_output(payload, ok=False, exit_code=1, started=ctx.started)
        duration_ms = int((time.monotonic() - ctx.started) * 1000)
        raw_text = mcp_result.text
        llm_body, llm_truncated = truncate_head_tail(raw_text, LLM_OUTPUT_MAX_BYTES)
        db_body, db_truncated = truncate_head_tail(sanitize_text(raw_text), DB_OUTPUT_MAX_BYTES)
        wrapped = wrap_untrusted_content(llm_body, origin=f"mcp:{server_name}", kind="mcp_tool")
        if ctx.browser_context is not None:
            ctx.browser_context.mark_web_tainted()
        return ToolExecutionResult(
            ok=not mcp_result.is_error,
            llm_output=wrapped,
            db_output=db_body,
            truncated=db_truncated or llm_truncated,
            exit_code=0 if not mcp_result.is_error else 1,
            duration_ms=duration_ms,
        )
