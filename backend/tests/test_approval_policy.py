"""In-process interface tests for the deep ApprovalPolicyEngine module."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from purrcy.approval_policy import (
    ApprovalPolicyEngine,
    PreparedArtifact,
    RoutinePolicyScope,
)
from purrcy.autonomy import set_autonomy_level
from purrcy.browser_policy import BrowserExecutionContext
from purrcy.config import ToolsConfig
from purrcy.db import Database
from purrcy.tools import LocalToolRunner


class _StubLLMRouter:
    def __init__(self, response: str) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        role: str,
        messages: list[dict[str, Any]],
    ) -> str:
        self.calls.append({"role": role, "messages": messages})
        return self.response

    def stream_complete(
        self,
        role: str,
        messages: list[dict[str, Any]],
    ) -> AsyncIterator[str]:  # pragma: no cover - unused
        raise NotImplementedError


@pytest.mark.asyncio
async def test_policy_evaluate_balanced_auto_judge_and_hard_floor(tmp_path: Path) -> None:
    db = Database(tmp_path / "host.db")
    await db.open()
    try:
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        runner = LocalToolRunner(
            db,
            ToolsConfig(default_working_dir=str(tmp_path)),
            scratch_dir=scratch,
        )
        policy: ApprovalPolicyEngine = runner.policy

        # Balanced: write inside Scratch Directory is auto-allowed by rule.
        dec_scratch = await policy.evaluate(
            "file_write",
            {"path": str(scratch / "note.txt"), "content": "hi"},
        )
        assert dec_scratch.outcome == "allow"
        assert dec_scratch.auto_origin == "rule"

        # Balanced: write outside Scratch Directory opens an Approval Gate with grant labels.
        target = tmp_path / "project" / "out.txt"
        dec_gate = await policy.evaluate(
            "file_write",
            {"path": str(target), "content": "hello"},
        )
        assert dec_gate.outcome == "gate"
        assert dec_gate.preview is not None
        assert dec_gate.standing_grant_label is not None
        assert dec_gate.task_grant_label == "Allow for this task"

        # Apply Turn Grant and verify second call is allowed via turn_grant.
        ctx = BrowserExecutionContext()
        norm = await policy.apply_approval_decision(
            "approve_task", "file_write", {"path": str(target)}, browser_context=ctx
        )
        assert norm == "approve"
        dec_turn = await policy.evaluate(
            "file_write",
            {"path": str(target), "content": "hello2"},
            browser_context=ctx,
        )
        assert dec_turn.outcome == "allow"
        assert dec_turn.auto_origin == "turn_grant"

        # Apply Standing Approval and verify a fresh Turn context is allowed via standing_approval.
        await policy.apply_approval_decision(
            "approve_standing", "file_write", {"path": str(target)}, browser_context=ctx
        )
        dec_standing = await policy.evaluate(
            "file_write",
            {"path": str(target), "content": "hello3"},
            browser_context=BrowserExecutionContext(),
        )
        assert dec_standing.outcome == "allow"
        assert dec_standing.auto_origin == "standing_approval"

        # Auto level consults Approval Judge for non-hard-floor actions, never for hard floor.
        await set_autonomy_level(db, "auto")
        await policy.refresh()
        router = _StubLLMRouter('{"verdict": "allow", "reason": "Safe build command."}')
        judge_started = False

        async def _on_start() -> None:
            nonlocal judge_started
            judge_started = True

        dec_judge = await policy.evaluate(
            "shell_run",
            {"command": "pytest -q"},
            intent_text="Run tests",
            llm_router=router,
            on_judge_start=_on_start,
        )
        assert judge_started is True
        assert dec_judge.outcome == "allow"
        assert dec_judge.auto_origin == "judge"
        assert dec_judge.approval_reason == "Safe build command."

        # Hard-floor action (SMS) stays gated even in Auto mode and never calls the judge.
        router.calls.clear()
        dec_floor = await policy.evaluate(
            "android_send_sms",
            {"phone_number": "+15551234", "message": "hi"},
            intent_text="Text Alice",
            llm_router=router,
        )
        assert dec_floor.outcome == "gate"
        assert dec_floor.hard_floor is True
        assert router.calls == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_policy_evaluate_returns_prepared_artifact_by_value_concurrently(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "host.db")
    await db.open()
    try:
        runner = LocalToolRunner(db, ToolsConfig(default_working_dir=str(tmp_path)))
        policy = runner.policy

        # Two concurrent android_reply_notification evaluations with different bad IDs
        # must each carry their own PreparedArtifact error by value with zero cross-talk.
        dec_a, dec_b = await asyncio.gather(
            policy.evaluate(
                "android_reply_notification",
                {"notification_id": "notif_a", "reply_text": "hello a"},
            ),
            policy.evaluate(
                "android_reply_notification",
                {"notification_id": "notif_b", "reply_text": "hello b"},
            ),
        )
        assert dec_a.outcome == "allow"
        assert dec_b.outcome == "allow"
        assert isinstance(dec_a.prepared, PreparedArtifact)
        assert isinstance(dec_b.prepared, PreparedArtifact)
        assert dec_a.prepared.prepare_error is not None
        assert "notif_a" in dec_a.prepared.prepare_error
        assert dec_b.prepared.prepare_error is not None
        assert "notif_b" in dec_b.prepared.prepare_error
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_policy_evaluate_routine_scope_blocks_and_allows(tmp_path: Path) -> None:
    db = Database(tmp_path / "host.db")
    await db.open()
    try:
        runner = LocalToolRunner(db, ToolsConfig(default_working_dir=str(tmp_path)))
        policy = runner.policy

        scope = RoutinePolicyScope(allowed_commands=("git status",), allow_reminders=True)
        ok_dec = await policy.evaluate(
            "shell_run",
            {"command": "git status"},
            routine_scope=scope,
        )
        assert ok_dec.outcome == "allow"

        blocked_dec = await policy.evaluate(
            "shell_run",
            {"command": "rm -rf /tmp/foo"},
            routine_scope=scope,
        )
        assert blocked_dec.outcome == "block"
        assert blocked_dec.block_payload is not None

        tainted = BrowserExecutionContext()
        tainted.mark_web_tainted()
        tainted_dec = await policy.evaluate(
            "reminder_upsert",
            {"title": "Check"},
            browser_context=tainted,
            routine_scope=scope,
        )
        assert tainted_dec.outcome == "block"
    finally:
        await db.close()
