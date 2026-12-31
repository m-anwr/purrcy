"""ToolRegistry seam and shared ToolFamily protocol for deep tool-family modules."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from purrcy.approval_policy import PreparedArtifact
from purrcy.browser_policy import BrowserApprovalPreview, BrowserExecutionContext
from purrcy.quarantined_reader import (
    QuarantinedInputItem,
    QuarantinedReader,
    QuarantinedReadResult,
    format_quarantined_result,
)
from purrcy.tools.schemas import (
    DB_OUTPUT_MAX_BYTES,
    LLM_OUTPUT_MAX_BYTES,
    ToolExecutionResult,
    truncate_head_tail,
)


@dataclass(frozen=True, slots=True)
class ToolCallContext:
    """Per-call execution context passed across the ToolRegistry seam."""

    started: float
    lease_owner: str | None = None
    browser_context: BrowserExecutionContext | None = None
    request_redirect_approval: Callable[[BrowserApprovalPreview], Awaitable[bool]] | None = None
    execution_id: str | None = None
    tool_run_id: str | None = None
    active_llm_role: str = "chat"
    progress_callback: Callable[[str], Awaitable[None]] | None = None
    is_foreground: bool = True
    quarantined_reader: QuarantinedReader | None = None
    prepared: PreparedArtifact | None = None


class ToolFamily(Protocol):
    """Uniform protocol implemented by each deep tool-family module."""

    def can_handle(self, tool_name: str) -> bool:
        """Return True if this family owns execution for tool_name."""
        ...

    async def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        """Execute tool_name with bounded output and domain-appropriate tainting."""
        ...


def package_tool_output(
    raw_output: str,
    *,
    ok: bool,
    exit_code: int | None,
    started: float,
    device_id: str | None = None,
) -> ToolExecutionResult:
    """Truncate output separately for LLM and DB storage and record elapsed duration."""
    duration_ms = int((time.monotonic() - started) * 1000)
    db_output, db_truncated = truncate_head_tail(raw_output, DB_OUTPUT_MAX_BYTES)
    llm_output, llm_truncated = truncate_head_tail(raw_output, LLM_OUTPUT_MAX_BYTES)
    return ToolExecutionResult(
        ok=ok,
        llm_output=llm_output,
        db_output=db_output,
        truncated=db_truncated or llm_truncated,
        exit_code=exit_code,
        duration_ms=duration_ms,
        device_id=device_id,
    )


async def quarantine_routine_items(
    quarantined_reader: QuarantinedReader,
    items: Sequence[QuarantinedInputItem],
    *,
    active_llm_role: str,
    browser_context: BrowserExecutionContext | None,
) -> tuple[QuarantinedReadResult, str]:
    """Run items through QuarantinedReader with fail-closed taint and redaction."""
    q_result = await quarantined_reader.read(items, fallback_role=active_llm_role)
    if (q_result.failed or q_result.injection_suspected) and browser_context is not None:
        browser_context.mark_untrusted_content_tainted()
    return q_result, format_quarantined_result(q_result)


class ToolRegistry:
    """Thin dispatch seam routing Tool Runs to registered deep ToolFamily modules."""

    def __init__(self, families: Sequence[ToolFamily] = ()) -> None:
        self._families: list[ToolFamily] = list(families)

    def register(self, family: ToolFamily) -> None:
        self._families.append(family)

    def can_handle(self, tool_name: str) -> bool:
        return any(family.can_handle(tool_name) for family in self._families)

    async def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        for family in self._families:
            if family.can_handle(tool_name):
                return await family.execute(tool_name, args, ctx)
        duration_ms = int((time.monotonic() - ctx.started) * 1000)
        msg = f"Unknown tool: {tool_name}"
        return ToolExecutionResult(
            ok=False,
            llm_output=msg,
            db_output=msg,
            truncated=False,
            exit_code=None,
            duration_ms=duration_ms,
        )
