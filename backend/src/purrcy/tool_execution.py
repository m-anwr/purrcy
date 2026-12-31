"""Unified Tool Run execution pipeline across Turns, Agent Tasks, and Routines.

Owns the complete Tool Run batch lifecycle: JSON argument parsing, trace arg
redaction, Browser Handoff delegation, pre-approval & Routine checks,
ApprovalPolicyEngine evaluation, Approval Gate waiting & grant application,
tool dispatch, Tool Run persistence, screenshot injection, stale snapshot/screenshot
pruning, and mid-Turn background promotion handoff.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast
from uuid import uuid4

from purrcy.approval_policy import (
    ApprovalPolicyEngine,
    ApprovalPreview,
    PolicyDecision,
    PreparedArtifact,
    RoutinePolicyScope,
)
from purrcy.browser_policy import BrowserExecutionContext
from purrcy.deps import LLMRouter
from purrcy.llm import LLMToolCall
from purrcy.tools import (
    BROWSER_HANDOFF_TOOL_NAME,
    ToolExecutionResult,
    build_screenshot_user_message,
    prune_stale_browser_snapshots,
    tool_stage_label,
)

ApprovalStatus = Literal["auto", "approved", "rejected", "expired"]


@dataclass(frozen=True, slots=True)
class ToolCallPreparation:
    """Result of sink-specific pre-execution checks before policy evaluation."""

    blocked_output: str | None = None
    blocked_is_routine_rejection: bool = False
    adjusted_args: dict[str, Any] | None = None
    adjusted_canonical_args_json: str | None = None
    custom_preview: ApprovalPreview | None = None
    skip_policy_evaluate: bool = False
    extra: Any = None


@dataclass(frozen=True, slots=True)
class ToolBatchOutcome:
    """Summary returned by ToolRunExecutor.execute_batch()."""

    tool_ordinal: int
    used_approval: bool
    stopped_early: bool


class ToolRunSink(Protocol):
    """Narrow host-side adapter implemented by foreground Turns and Background Tasks."""

    def redact_args(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        ...

    def active_browser_url(self) -> str | None:
        ...

    async def on_browser_handoff(
        self,
        tc: LLMToolCall,
        parsed_args: dict[str, Any],
        canonical_args_json: str,
        tool_ordinal: int,
        remaining_tool_calls: Sequence[LLMToolCall],
    ) -> Literal["handled", "stop"]:
        ...

    async def prepare_call(
        self,
        tc: LLMToolCall,
        parsed_args: dict[str, Any],
        canonical_args_json: str,
    ) -> ToolCallPreparation:
        ...

    async def on_routine_rejection(
        self,
        tc: LLMToolCall,
        error_message: str,
        *,
        tool_ordinal: int,
        args_json: str,
    ) -> None:
        ...

    async def on_judge_start(self) -> None:
        ...

    async def request_approval(
        self,
        tool_name: str,
        args: dict[str, Any],
        policy_decision: PolicyDecision,
    ) -> tuple[str | None, str]:
        ...

    async def on_after_approval(
        self,
        tool_name: str,
        args: dict[str, Any],
        decision: str,
    ) -> None:
        ...

    async def on_execute_start(
        self,
        tool_name: str,
        args: dict[str, Any],
        stage_label: str,
    ) -> None:
        ...

    async def dispatch_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        approval_status: ApprovalStatus,
        approval_id: str | None,
        tool_run_id: str,
        prepared: PreparedArtifact,
        extra: Any,
    ) -> ToolExecutionResult:
        ...

    async def persist_tool_run(
        self,
        *,
        ordinal: int,
        tool_name: str,
        args_json: str,
        approval_status: ApprovalStatus,
        approval_id: str | None,
        exit_code: int | None,
        duration_ms: int,
        output_text: str,
        truncated: bool,
        browser_meta_json: str | None = None,
        screenshot_meta_json: str | None = None,
        tool_run_id: str | None = None,
        approval_origin: str | None = None,
        approval_reason: str | None = None,
        device_id: str | None = None,
    ) -> None:
        ...

    async def on_tool_executed(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: ToolExecutionResult,
        extra: Any,
    ) -> None:
        ...

    async def maybe_handoff_remaining(
        self,
        *,
        tool_ordinal: int,
        remaining_tool_calls: Sequence[LLMToolCall],
    ) -> bool:
        """Return True if execution was promoted to a Background Task and batch should stop."""
        ...


class ToolRunExecutor:
    """Deep module executing a batch of LLM tool calls through one unified pipeline."""

    def __init__(self, policy: ApprovalPolicyEngine) -> None:
        self._policy = policy

    async def execute_batch(
        self,
        tool_calls: Sequence[LLMToolCall],
        *,
        messages: list[dict[str, Any]],
        browser_context: BrowserExecutionContext,
        starting_ordinal: int,
        intent_text: str,
        llm_router: LLMRouter | None,
        sink: ToolRunSink,
        routine_scope: RoutinePolicyScope | None = None,
        pre_parse_reject: Callable[[LLMToolCall], str | None] | None = None,
    ) -> ToolBatchOutcome:
        tool_ordinal = starting_ordinal
        used_approval = False

        for idx, tc in enumerate(tool_calls):
            tool_ordinal += 1
            remaining = tool_calls[idx + 1 :]

            if pre_parse_reject is not None:
                early_err = pre_parse_reject(tc)
                if early_err is not None:
                    await sink.on_routine_rejection(
                        tc,
                        early_err,
                        tool_ordinal=tool_ordinal,
                        args_json="{}",
                    )
                    continue

            try:
                parsed_raw: Any = json.loads(tc.arguments) if tc.arguments.strip() else {}
            except json.JSONDecodeError as exc:
                err_text = f"Error: Invalid JSON arguments for {tc.name}: {exc}"
                if routine_scope is not None:
                    await sink.on_routine_rejection(
                        tc,
                        err_text,
                        tool_ordinal=tool_ordinal,
                        args_json="{}",
                    )
                    continue
                await sink.persist_tool_run(
                    ordinal=tool_ordinal,
                    tool_name=tc.name,
                    args_json=tc.arguments,
                    approval_status="auto",
                    approval_id=None,
                    exit_code=None,
                    duration_ms=0,
                    output_text=err_text,
                    truncated=False,
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.call_id,
                        "content": err_text,
                    }
                )
                continue

            parsed_args: dict[str, Any] = (
                cast(dict[str, Any], parsed_raw) if isinstance(parsed_raw, dict) else {}
            )
            redacted_args = sink.redact_args(tc.name, parsed_args)
            canonical_args_json = json.dumps(redacted_args, sort_keys=True)

            if tc.name == BROWSER_HANDOFF_TOOL_NAME:
                handoff_status = await sink.on_browser_handoff(
                    tc, parsed_args, canonical_args_json, tool_ordinal, remaining
                )
                if handoff_status == "stop":
                    return ToolBatchOutcome(
                        tool_ordinal=tool_ordinal,
                        used_approval=used_approval,
                        stopped_early=True,
                    )
                continue

            prep = await sink.prepare_call(tc, parsed_args, canonical_args_json)
            if prep.adjusted_args is not None:
                parsed_args = prep.adjusted_args
            if prep.adjusted_canonical_args_json is not None:
                canonical_args_json = prep.adjusted_canonical_args_json

            if prep.blocked_output is not None:
                if prep.blocked_is_routine_rejection:
                    await sink.on_routine_rejection(
                        tc,
                        prep.blocked_output,
                        tool_ordinal=tool_ordinal,
                        args_json=canonical_args_json,
                    )
                else:
                    await sink.persist_tool_run(
                        ordinal=tool_ordinal,
                        tool_name=tc.name,
                        args_json=canonical_args_json,
                        approval_status="auto",
                        approval_id=None,
                        exit_code=None,
                        duration_ms=0,
                        output_text=prep.blocked_output,
                        truncated=False,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.call_id,
                            "content": prep.blocked_output,
                        }
                    )
                continue

            if prep.skip_policy_evaluate:
                policy_decision = PolicyDecision(outcome="allow", auto_origin="rule")
            else:
                policy_decision = await self._policy.evaluate(
                    tc.name,
                    parsed_args,
                    browser_context=browser_context,
                    routine_scope=routine_scope,
                    intent_text=intent_text,
                    llm_router=llm_router,
                    on_judge_start=sink.on_judge_start,
                    custom_preview=prep.custom_preview,
                    skip_pre_block=True,
                )

            if policy_decision.outcome == "block":
                block_msg = (
                    policy_decision.block_payload or "Error: Tool call blocked by policy."
                )
                if routine_scope is not None:
                    await sink.on_routine_rejection(
                        tc,
                        block_msg,
                        tool_ordinal=tool_ordinal,
                        args_json=canonical_args_json,
                    )
                else:
                    await sink.persist_tool_run(
                        ordinal=tool_ordinal,
                        tool_name=tc.name,
                        args_json=canonical_args_json,
                        approval_status="auto",
                        approval_id=None,
                        exit_code=None,
                        duration_ms=0,
                        output_text=block_msg,
                        truncated=False,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.call_id,
                            "content": block_msg,
                        }
                    )
                continue

            approval_id: str | None = None
            approval_status: ApprovalStatus = "auto"
            auto_origin = policy_decision.auto_origin
            approval_reason = policy_decision.approval_reason

            if policy_decision.outcome == "gate":
                used_approval = True
                approval_id, raw_decision = await sink.request_approval(
                    tc.name, parsed_args, policy_decision
                )
                decision = await self._policy.apply_approval_decision(
                    raw_decision,
                    tc.name,
                    parsed_args,
                    browser_context=browser_context,
                )
                await sink.on_after_approval(tc.name, parsed_args, decision)
                if decision in ("reject", "expired"):
                    approval_status = "rejected" if decision == "reject" else "expired"
                    rejection_msg = (
                        "User rejected this action"
                        if decision == "reject"
                        else "User rejected this action (approval request expired)"
                    )
                    structured = json.dumps({"status": approval_status, "message": rejection_msg})
                    await sink.persist_tool_run(
                        ordinal=tool_ordinal,
                        tool_name=tc.name,
                        args_json=canonical_args_json,
                        approval_status=approval_status,
                        approval_id=approval_id,
                        exit_code=None,
                        duration_ms=0,
                        output_text=rejection_msg,
                        truncated=False,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.call_id,
                            "content": structured,
                        }
                    )
                    if await sink.maybe_handoff_remaining(
                        tool_ordinal=tool_ordinal, remaining_tool_calls=remaining
                    ):
                        return ToolBatchOutcome(
                            tool_ordinal=tool_ordinal,
                            used_approval=used_approval,
                            stopped_early=True,
                        )
                    continue
                approval_status = "approved"

            stage_label = tool_stage_label(
                tc.name, args=parsed_args, active_url=sink.active_browser_url()
            )
            await sink.on_execute_start(tc.name, parsed_args, stage_label)

            tool_run_id = f"tr_{uuid4().hex[:16]}"
            result = await sink.dispatch_tool(
                tc.name,
                parsed_args,
                approval_status=approval_status,
                approval_id=approval_id,
                tool_run_id=tool_run_id,
                prepared=policy_decision.prepared,
                extra=prep.extra,
            )
            await sink.on_tool_executed(tc.name, parsed_args, result, prep.extra)

            browser_meta_json = (
                result.browser_meta.model_dump_json() if result.browser_meta is not None else None
            )
            await sink.persist_tool_run(
                ordinal=tool_ordinal,
                tool_name=tc.name,
                args_json=canonical_args_json,
                approval_status=approval_status,
                approval_id=approval_id,
                exit_code=result.exit_code,
                duration_ms=result.duration_ms,
                output_text=result.db_output,
                truncated=result.truncated,
                browser_meta_json=browser_meta_json,
                screenshot_meta_json=result.screenshot_meta_json,
                tool_run_id=tool_run_id,
                approval_origin=auto_origin if approval_status == "auto" else None,
                approval_reason=approval_reason,
                device_id=result.device_id,
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.call_id,
                    "content": result.llm_output,
                }
            )
            if result.attached_image_data_url is not None:
                messages.append(
                    build_screenshot_user_message(
                        result.attached_image_data_url,
                        redacted_url=result.attached_image_url,
                        dimensions=result.attached_image_dimensions,
                    )
                )
            if tc.name == "browser_snapshot":
                prune_stale_browser_snapshots(messages, keep_latest=2)

            if await sink.maybe_handoff_remaining(
                tool_ordinal=tool_ordinal, remaining_tool_calls=remaining
            ):
                return ToolBatchOutcome(
                    tool_ordinal=tool_ordinal,
                    used_approval=used_approval,
                    stopped_early=True,
                )

        return ToolBatchOutcome(
            tool_ordinal=tool_ordinal,
            used_approval=used_approval,
            stopped_early=False,
        )
