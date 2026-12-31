"""In-process interface tests for the unified ToolRunExecutor module."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import pytest

from purrcy.approval_policy import PolicyDecision, PreparedArtifact
from purrcy.browser_policy import BrowserExecutionContext
from purrcy.config import ToolsConfig
from purrcy.db import Database
from purrcy.llm import LLMToolCall
from purrcy.tool_execution import (
    ApprovalStatus,
    ToolCallPreparation,
    ToolRunExecutor,
)
from purrcy.tools import LocalToolRunner, ToolExecutionResult


class _FakeSink:
    def __init__(
        self,
        *,
        approval_decision: str = "approve",
        promote_after_first: bool = False,
    ) -> None:
        self.approval_decision = approval_decision
        self.promote_after_first = promote_after_first
        self.persisted: list[dict[str, Any]] = []
        self.dispatched: list[tuple[str, dict[str, Any], PreparedArtifact]] = []
        self.handed_off: list[list[str]] = []

    def redact_args(self, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        return args

    def active_browser_url(self) -> str | None:
        return None

    async def on_browser_handoff(
        self,
        tc: LLMToolCall,
        parsed_args: dict[str, Any],
        canonical_args_json: str,
        tool_ordinal: int,
        remaining_tool_calls: Sequence[LLMToolCall],
    ) -> Literal["handled", "stop"]:
        return "handled"

    async def prepare_call(
        self,
        tc: LLMToolCall,
        parsed_args: dict[str, Any],
        canonical_args_json: str,
    ) -> ToolCallPreparation:
        return ToolCallPreparation()

    async def on_routine_rejection(
        self,
        tc: LLMToolCall,
        error_message: str,
        *,
        tool_ordinal: int,
        args_json: str,
    ) -> None:
        self.persisted.append(
            {"tool_name": tc.name, "approval_status": "rejected", "output_text": error_message}
        )

    async def on_judge_start(self) -> None:
        return None

    async def request_approval(
        self,
        tool_name: str,
        args: dict[str, Any],
        policy_decision: PolicyDecision,
    ) -> tuple[str | None, str]:
        return "appr_test", self.approval_decision

    async def on_after_approval(
        self,
        tool_name: str,
        args: dict[str, Any],
        decision: str,
    ) -> None:
        return None

    async def on_execute_start(
        self,
        tool_name: str,
        args: dict[str, Any],
        stage_label: str,
    ) -> None:
        return None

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
        self.dispatched.append((tool_name, args, prepared))
        return ToolExecutionResult(
            ok=True,
            llm_output=f"ran:{tool_name}",
            db_output=f"ran:{tool_name}",
            truncated=False,
            exit_code=0,
            duration_ms=5,
        )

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
        self.persisted.append(
            {
                "ordinal": ordinal,
                "tool_name": tool_name,
                "approval_status": approval_status,
                "approval_id": approval_id,
                "approval_origin": approval_origin,
                "output_text": output_text,
            }
        )

    async def on_tool_executed(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: ToolExecutionResult,
        extra: Any,
    ) -> None:
        return None

    async def maybe_handoff_remaining(
        self,
        *,
        tool_ordinal: int,
        remaining_tool_calls: Sequence[LLMToolCall],
    ) -> bool:
        if self.promote_after_first:
            self.handed_off.append([tc.name for tc in remaining_tool_calls])
            return True
        return False


@pytest.mark.asyncio
async def test_executor_handles_invalid_json_gate_rejection_and_promotion(tmp_path: Path) -> None:
    db = Database(tmp_path / "host.db")
    await db.open()
    try:
        runner = LocalToolRunner(db, ToolsConfig(default_working_dir=str(tmp_path)))
        executor = ToolRunExecutor(runner.policy)

        # 1. Invalid JSON + rejected write + allowed file_read
        messages: list[dict[str, Any]] = []
        sink = _FakeSink(approval_decision="reject")
        outcome = await executor.execute_batch(
            [
                LLMToolCall(call_id="c1", name="file_read", arguments="{bad json"),
                LLMToolCall(
                    call_id="c2",
                    name="file_write",
                    arguments=f'{{"path": "{tmp_path / "x.txt"}", "content": "hi"}}',
                ),
                LLMToolCall(
                    call_id="c3",
                    name="file_read",
                    arguments=f'{{"path": "{tmp_path / "x.txt"}"}}',
                ),
            ],
            messages=messages,
            browser_context=BrowserExecutionContext(),
            starting_ordinal=0,
            intent_text="test",
            llm_router=None,
            sink=sink,
        )
        assert outcome.tool_ordinal == 3
        assert outcome.used_approval is True
        assert outcome.stopped_early is False
        assert len(sink.persisted) == 3
        assert "Invalid JSON" in sink.persisted[0]["output_text"]
        assert sink.persisted[1]["approval_status"] == "rejected"
        assert sink.persisted[2]["approval_status"] == "auto"
        assert len(sink.dispatched) == 1
        assert sink.dispatched[0][0] == "file_read"

        # 2. Mid-batch promotion hands off remaining tool calls cleanly in one place
        promo_sink = _FakeSink(promote_after_first=True)
        promo_msgs: list[dict[str, Any]] = []
        promo_outcome = await executor.execute_batch(
            [
                LLMToolCall(call_id="p1", name="file_read", arguments='{"path": "a.txt"}'),
                LLMToolCall(call_id="p2", name="file_read", arguments='{"path": "b.txt"}'),
            ],
            messages=promo_msgs,
            browser_context=BrowserExecutionContext(),
            starting_ordinal=0,
            intent_text="promote",
            llm_router=None,
            sink=promo_sink,
        )
        assert promo_outcome.stopped_early is True
        assert promo_outcome.tool_ordinal == 1
        assert promo_sink.handed_off == [["file_read"]]
    finally:
        await db.close()
