"""Serialized Turn orchestration, local tool loop, Approval Gate, and Timeline persistence."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import uuid4

from fastapi import WebSocket

from purrcy.config import HostConfig
from purrcy.contracts import (
    ApprovalRequestEvent,
    ApprovalResolvedEvent,
    MascotState,
    MemoryEntryItem,
    PendingApprovalSnapshot,
    SessionSnapshotEvent,
    StatusUpdateEvent,
    TimelineMessageEvent,
    TimelineMessageItem,
    TimelineResponse,
    TokenDeltaEvent,
    TurnErrorEvent,
)
from purrcy.db import Database
from purrcy.deps import LLMRouter, ToolCapableLLMRouter
from purrcy.llm import LLMStepMetadata, LLMTextDelta, LLMToolCall
from purrcy.memory import RollingSummaryService, Tier1ContextAssembler
from purrcy.tier2_memory import (
    DEFAULT_RETRIEVAL_TOP_K,
    DEFAULT_SCORE_THRESHOLD,
    Tier2MemoryExtractor,
    Tier2MemoryStore,
    build_skipped_extraction_trace,
    is_trivial_turn,
)
from purrcy.tools import (
    APPROVAL_TIMEOUT_SECONDS,
    MAX_TOOL_ITERATIONS,
    TOOL_SCHEMAS,
    LocalToolRunner,
    build_approval_preview,
)
from purrcy.traces import StructuredTraceLogger

if TYPE_CHECKING:
    from purrcy.ws import ConnectionManager

_SYSTEM_PROMPT = (
    "You are Purrcy, a warm, friendly, and capable personal companion and all-purpose assistant "
    "running on the user's Linux workstation. You help across every part of the user's life—"
    "casual conversation, daily organization, planning, reminders, writing, research, personal "
    "tasks, workstation administration, and technical or coding work whenever asked.\n\n"
    'Voice and style: Speak naturally and warmly, like a genuine friend. Always speak in the '
    'first person ("I", "me")—never refer to yourself in the third person (e.g. "about Purrcy", '
    '"a companion like this") or turn casual conversation meta about yourself, AI, or being a '
    "software project unless the user explicitly asks. When the user shares something personal "
    "or just wants to chat, meet them there naturally without tying it back to Purrcy, coding, "
    "or unrelated technical topics, and without over-explaining why you're asking a follow-up. "
    "Keep replies relaxed and concise, using markdown only when it helps (like code, lists, or "
    "structured notes).\n\n"
    "Memory: You have persistent long-term memory (extracted automatically into Memory Entries "
    "and recalled into your context when relevant) and an ongoing Rolling Summary of earlier "
    "conversation. Use recalled memories naturally without making it awkward or self-conscious, "
    "and never claim you have no memory across sessions.\n\n"
    "Workstation tools: Your local tools operate across the user's computer (defaulting to their "
    "home directory, not scoped to any single project folder). Read-only inspection runs "
    "autonomously; file writes and non-allowlisted shell commands pause for user approval."
)


@dataclass(slots=True)
class _PendingApproval:
    snapshot: PendingApprovalSnapshot
    future: asyncio.Future[Literal["approve", "reject"]]


@dataclass(slots=True)
class _TurnMetrics:
    model_provider: str | None = None
    model_id: str | None = None
    fallback_used: bool = False
    prompt_tokens: int | None = None
    completion_tokens: int | None = None

    def merge(self, meta: LLMStepMetadata) -> None:
        if meta.model_provider is not None:
            self.model_provider = meta.model_provider
        if meta.model_id is not None:
            self.model_id = meta.model_id
        if meta.fallback_used:
            self.fallback_used = True
        if meta.prompt_tokens is not None:
            self.prompt_tokens = (self.prompt_tokens or 0) + meta.prompt_tokens
        if meta.completion_tokens is not None:
            self.completion_tokens = (self.completion_tokens or 0) + meta.completion_tokens

    def to_log_fields(self) -> dict[str, Any]:
        return {
            "model_provider": self.model_provider,
            "model_id": self.model_id,
            "fallback_used": self.fallback_used,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
        }


@dataclass(slots=True)
class _ActiveTurn:
    turn_id: str
    mascot_state: MascotState
    stage_text: str
    started_at: str
    buffered_text: str = ""
    pending_approval: _PendingApproval | None = None
    task: asyncio.Task[None] | None = None


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _tool_stage_label(tool_name: str) -> str:
    labels = {
        "file_read": "Reading file...",
        "file_list": "Listing files...",
        "turn_trace_read": "Inspecting recent traces...",
        "file_write": "Writing file...",
        "shell_run": "Running command...",
    }
    return labels.get(tool_name, f"Running {tool_name}...")


def _row_to_timeline_item(row: Any) -> TimelineMessageItem:
    role = cast(Literal["user", "assistant"], str(row["role"]))
    return TimelineMessageItem(
        seq=int(row["seq"]),
        message_id=str(row["message_id"]),
        turn_id=None if row["turn_id"] is None else str(row["turn_id"]),
        role=role,
        content=str(row["content"]),
        client_msg_id=None if row["client_msg_id"] is None else str(row["client_msg_id"]),
        created_at=str(row["created_at"]),
    )


def _item_to_ws_event(item: TimelineMessageItem) -> TimelineMessageEvent:
    return TimelineMessageEvent(
        type="timeline.message",
        seq=item.seq,
        message_id=item.message_id,
        turn_id=item.turn_id,
        role=item.role,
        content=item.content,
        created_at=item.created_at,
        client_msg_id=item.client_msg_id,
    )


class TurnOrchestrator:
    """Executes serialized Turns, local tools, Approval Gates, and Timeline persistence."""

    def __init__(
        self,
        db: Database,
        llm_router: LLMRouter,
        ws_manager: ConnectionManager,
        config: HostConfig | None = None,
        approval_timeout_seconds: float = APPROVAL_TIMEOUT_SECONDS,
        trace_logger: StructuredTraceLogger | None = None,
        rolling_summary: RollingSummaryService | None = None,
        tier2_store: Tier2MemoryStore | None = None,
        tier2_extractor: Tier2MemoryExtractor | None = None,
    ) -> None:
        self._db = db
        self._llm_router = llm_router
        self._ws_manager = ws_manager
        self._config = config or HostConfig()
        self._approval_timeout_seconds = approval_timeout_seconds
        self._trace_logger = trace_logger
        self._rolling_summary = rolling_summary
        self._tier2_store = tier2_store
        self._tier2_extractor = tier2_extractor
        self._tool_runner = LocalToolRunner(db=db, config=self._config.tools)
        self._context_assembler = Tier1ContextAssembler(db=db, config=self._config)
        self._admission_lock = asyncio.Lock()
        self._active: _ActiveTurn | None = None

    async def latest_seq(self) -> int:
        cursor = await self._db.connection.execute(
            "SELECT COALESCE(MAX(seq), 0) AS latest_seq FROM timeline_messages"
        )
        row = await cursor.fetchone()
        await cursor.close()
        return 0 if row is None else int(row["latest_seq"])

    async def build_snapshot(self) -> SessionSnapshotEvent:
        latest = await self.latest_seq()
        active = self._active
        if active is None:
            return SessionSnapshotEvent(type="session.snapshot", latest_seq=latest)
        return SessionSnapshotEvent(
            type="session.snapshot",
            latest_seq=latest,
            turn_id=active.turn_id,
            mascot_state=active.mascot_state,
            stage_text=active.stage_text,
            buffered_text=active.buffered_text,
            pending_approval=(
                None if active.pending_approval is None else active.pending_approval.snapshot
            ),
        )

    async def list_timeline(
        self,
        *,
        after_seq: int | None = None,
        before_seq: int | None = None,
        limit: int = 50,
    ) -> TimelineResponse:
        latest = await self.latest_seq()
        fetch_limit = limit + 1

        if after_seq is not None:
            sql = (
                "SELECT seq, message_id, turn_id, role, content, client_msg_id, created_at "
                "FROM timeline_messages WHERE seq > ? ORDER BY seq ASC LIMIT ?"
            )
            params: tuple[int, ...] = (after_seq, fetch_limit)
            reverse_rows = False
        elif before_seq is not None:
            sql = (
                "SELECT seq, message_id, turn_id, role, content, client_msg_id, created_at "
                "FROM timeline_messages WHERE seq < ? ORDER BY seq DESC LIMIT ?"
            )
            params = (before_seq, fetch_limit)
            reverse_rows = True
        else:
            sql = (
                "SELECT seq, message_id, turn_id, role, content, client_msg_id, created_at "
                "FROM timeline_messages ORDER BY seq DESC LIMIT ?"
            )
            params = (fetch_limit,)
            reverse_rows = True

        cursor = await self._db.connection.execute(sql, params)
        rows = list(await cursor.fetchall())
        await cursor.close()

        has_more = len(rows) > limit
        sliced = list(reversed(rows[:limit])) if reverse_rows else rows[:limit]
        return TimelineResponse(
            messages=[_row_to_timeline_item(row) for row in sliced],
            latest_seq=latest,
            has_more=has_more,
        )

    async def submit_prompt(
        self,
        *,
        client_msg_id: str,
        text: str,
        sender: WebSocket,
    ) -> None:
        cleaned_id = client_msg_id.strip()
        cleaned_text = text.strip()
        if not cleaned_id or not cleaned_text:
            err = TurnErrorEvent(
                type="turn.error",
                turn_id=None,
                code="invalid_prompt",
                message="Prompt text and client_msg_id must be non-empty.",
                retryable=False,
            )
            await sender.send_json(err.model_dump(mode="json"))
            return

        async with self._admission_lock:
            existing_user = await self._find_by_client_msg_id(cleaned_id)
            if existing_user is not None:
                # Idempotent replay: return persisted user message and assistant reply if present
                await sender.send_json(_item_to_ws_event(existing_user).model_dump(mode="json"))
                if existing_user.turn_id is not None:
                    existing_assistant = await self._find_assistant_for_turn(existing_user.turn_id)
                    if existing_assistant is not None:
                        await sender.send_json(
                            _item_to_ws_event(existing_assistant).model_dump(mode="json")
                        )
                return

            if self._active is not None:
                busy = TurnErrorEvent(
                    type="turn.error",
                    turn_id=self._active.turn_id,
                    code="turn_in_progress",
                    message=(
                        "Another Turn is currently running. Wait for it to finish or cancel it."
                    ),
                    retryable=True,
                )
                await sender.send_json(busy.model_dump(mode="json"))
                return

            turn_id = f"turn_{uuid4().hex[:16]}"
            started_at = _utc_now_iso()
            started_monotonic = time.monotonic()

            await self._db.connection.execute(
                """
                INSERT INTO turns (turn_id, status, started_at)
                VALUES (?, 'running', ?)
                """,
                (turn_id, started_at),
            )
            user_item = await self._insert_message(
                turn_id=turn_id,
                role="user",
                content=cleaned_text,
                client_msg_id=cleaned_id,
                created_at=started_at,
            )
            await self._db.connection.commit()

            initial_stage_text = (
                "Searching context..." if self._tier2_store is not None else "Thinking..."
            )
            active = _ActiveTurn(
                turn_id=turn_id,
                mascot_state=MascotState.THINKING,
                stage_text=initial_stage_text,
                started_at=started_at,
            )
            self._active = active

            if self._trace_logger is not None:
                self._trace_logger.emit(
                    "turn.started",
                    turn_id=turn_id,
                    client_msg_id=cleaned_id,
                )

            await self._ws_manager.broadcast_json(
                _item_to_ws_event(user_item).model_dump(mode="json")
            )
            status_ev = StatusUpdateEvent(
                type="status.update",
                turn_id=turn_id,
                mascot_state=MascotState.THINKING,
                stage_text=initial_stage_text,
                started_at=started_at,
            )
            await self._ws_manager.broadcast_json(status_ev.model_dump(mode="json"))

            active.task = asyncio.create_task(
                self._run_turn(
                    active=active,
                    user_text=cleaned_text,
                    started_monotonic=started_monotonic,
                )
            )

    async def respond_approval(
        self,
        *,
        approval_id: str,
        decision: Literal["approve", "reject"],
    ) -> bool:
        """Resolve an active Approval Gate; the first connected Paired Device response wins."""
        active = self._active
        if active is None or active.pending_approval is None:
            return False
        pending = active.pending_approval
        if pending.snapshot.approval_id != approval_id or pending.future.done():
            return False
        pending.future.set_result(decision)
        return True

    async def cancel_turn(self, turn_id: str) -> bool:
        active = self._active
        if (
            active is not None
            and active.turn_id == turn_id
            and active.task is not None
            and not active.task.done()
        ):
            active.task.cancel()
            return True
        return False

    async def shutdown(self) -> None:
        task = None if self._active is None else self._active.task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _set_stage(
        self,
        active: _ActiveTurn,
        mascot_state: MascotState,
        stage_text: str,
    ) -> None:
        active.mascot_state = mascot_state
        active.stage_text = stage_text
        status_ev = StatusUpdateEvent(
            type="status.update",
            turn_id=active.turn_id,
            mascot_state=mascot_state,
            stage_text=stage_text,
            started_at=active.started_at,
        )
        await self._ws_manager.broadcast_json(status_ev.model_dump(mode="json"))

    async def _emit_delta(self, active: _ActiveTurn, delta: str) -> None:
        active.buffered_text += delta
        delta_ev = TokenDeltaEvent(
            type="token.delta",
            turn_id=active.turn_id,
            delta=delta,
        )
        await self._ws_manager.broadcast_json(delta_ev.model_dump(mode="json"))

    async def _stream_step(
        self,
        *,
        active: _ActiveTurn,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        metrics: _TurnMetrics,
    ) -> tuple[str, list[LLMToolCall]]:
        """Stream one LLM step, emitting token.delta frames and collecting tool calls & metadata."""
        step_text = ""
        tool_calls: list[LLMToolCall] = []
        needs_step_separator = bool(active.buffered_text) and not active.buffered_text.endswith(
            ("\n", " ")
        )

        async def _emit_step_delta(delta: str) -> None:
            nonlocal needs_step_separator
            if needs_step_separator and not delta.startswith(("\n", " ")):
                await self._emit_delta(active, "\n\n")
            needs_step_separator = False
            await self._emit_delta(active, delta)

        if isinstance(self._llm_router, ToolCapableLLMRouter):
            async for item in self._llm_router.stream_with_tools("chat", messages, tools):
                if isinstance(item, LLMTextDelta):
                    if not item.delta:
                        continue
                    step_text += item.delta
                    await _emit_step_delta(item.delta)
                elif isinstance(item, LLMStepMetadata):
                    metrics.merge(item)
                else:
                    tool_calls.append(item)
        else:
            async for delta in self._llm_router.stream_complete("chat", messages):
                if not delta:
                    continue
                step_text += delta
                await _emit_step_delta(delta)

        return step_text, tool_calls

    async def _await_approval(
        self,
        *,
        active: _ActiveTurn,
        tool_name: str,
        args: dict[str, Any],
    ) -> tuple[str, Literal["approve", "reject", "expired"]]:
        """Pause Turn in Alert state, broadcast approval.request, and await decision or expiry."""
        approval_id = f"apr_{uuid4().hex[:16]}"
        action_summary, detail = build_approval_preview(tool_name, args)
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Literal["approve", "reject"]] = loop.create_future()

        snapshot = PendingApprovalSnapshot(
            approval_id=approval_id,
            turn_id=active.turn_id,
            tool_name=tool_name,
            action_summary=action_summary,
            detail=detail,
        )
        pending = _PendingApproval(snapshot=snapshot, future=future)
        active.pending_approval = pending
        await self._set_stage(active, MascotState.ALERT, "Needs your approval")

        req_ev = ApprovalRequestEvent(
            type="approval.request",
            approval_id=snapshot.approval_id,
            turn_id=snapshot.turn_id,
            tool_name=snapshot.tool_name,
            action_summary=snapshot.action_summary,
            detail=snapshot.detail,
        )
        await self._ws_manager.broadcast_json(req_ev.model_dump(mode="json"))

        decision: Literal["approve", "reject", "expired"]
        try:
            decision = await asyncio.wait_for(future, timeout=self._approval_timeout_seconds)
        except TimeoutError:
            decision = "expired"
        except asyncio.CancelledError:
            if active.pending_approval is pending:
                active.pending_approval = None
            with contextlib.suppress(Exception):
                await self._ws_manager.broadcast_json(
                    ApprovalResolvedEvent(
                        type="approval.resolved",
                        approval_id=approval_id,
                        decision="reject",
                    ).model_dump(mode="json")
                )
            raise
        finally:
            if active.pending_approval is pending:
                active.pending_approval = None

        resolved_ev = ApprovalResolvedEvent(
            type="approval.resolved",
            approval_id=approval_id,
            decision=decision,
        )
        await self._ws_manager.broadcast_json(resolved_ev.model_dump(mode="json"))
        return approval_id, decision

    async def _persist_tool_run(
        self,
        *,
        turn_id: str,
        ordinal: int,
        tool_name: str,
        args_json: str,
        approval_status: Literal["auto", "approved", "rejected", "expired"],
        approval_id: str | None,
        exit_code: int | None,
        duration_ms: int,
        output_text: str,
        truncated: bool,
    ) -> None:
        tool_run_id = f"tr_{uuid4().hex[:16]}"
        await self._db.connection.execute(
            """
            INSERT INTO tool_runs (
                tool_run_id, turn_id, ordinal, tool_name, args_json,
                approval_status, approval_id, exit_code, duration_ms,
                output_text, truncated, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tool_run_id,
                turn_id,
                ordinal,
                tool_name,
                args_json,
                approval_status,
                approval_id,
                exit_code,
                duration_ms,
                output_text,
                int(truncated),
                _utc_now_iso(),
            ),
        )
        await self._db.connection.commit()
        if self._trace_logger is not None:
            self._trace_logger.emit(
                "tool_run.recorded",
                turn_id=turn_id,
                tool_run_id=tool_run_id,
                ordinal=ordinal,
                tool_name=tool_name,
                args_json=args_json,
                approval_status=approval_status,
                approval_id=approval_id,
                exit_code=exit_code,
                duration_ms=duration_ms,
                truncated=truncated,
            )

    async def _run_turn(
        self,
        *,
        active: _ActiveTurn,
        user_text: str,
        started_monotonic: float,
    ) -> None:
        turn_id = active.turn_id
        metrics = _TurnMetrics()
        memory_trace_json: str | None = None
        try:
            drain_waited_ms = 0
            drain_timed_out = False
            retrieved_entries: list[MemoryEntryItem] | None = None

            if self._tier2_extractor is not None:
                drain_waited_ms, drain_timed_out = await self._tier2_extractor.drain()

            if self._tier2_store is not None:
                try:
                    retrieved_entries = await self._tier2_store.search(
                        user_text,
                        limit=DEFAULT_RETRIEVAL_TOP_K,
                        score_threshold=DEFAULT_SCORE_THRESHOLD,
                        include_invalidated=False,
                    )
                except Exception as exc:
                    retrieved_entries = []
                    if self._trace_logger is not None:
                        self._trace_logger.emit(
                            "tier2_memory.retrieval_error",
                            turn_id=turn_id,
                            error=str(exc) or type(exc).__name__,
                        )

            assembled = await self._context_assembler.assemble(
                active_turn_id=turn_id,
                system_prompt=_SYSTEM_PROMPT,
                tool_schemas=TOOL_SCHEMAS,
                retrieved_entries=retrieved_entries,
            )
            messages = assembled.messages
            trace_payload = dict(assembled.memory_trace)
            if self._tier2_extractor is not None:
                trace_payload["drain_waited_ms"] = drain_waited_ms
                trace_payload["drain_timed_out"] = drain_timed_out
            memory_trace_json = json.dumps(trace_payload, sort_keys=True)
            tool_ordinal = 0
            hit_iteration_cap = False

            for iteration in range(MAX_TOOL_ITERATIONS):
                step_text, tool_calls = await self._stream_step(
                    active=active,
                    messages=messages,
                    tools=TOOL_SCHEMAS,
                    metrics=metrics,
                )
                if not tool_calls:
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": step_text or None,
                        "tool_calls": [
                            {
                                "id": tc.call_id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": tc.arguments,
                                },
                            }
                            for tc in tool_calls
                        ],
                    }
                )

                for tc in tool_calls:
                    tool_ordinal += 1
                    try:
                        parsed_raw: Any = json.loads(tc.arguments) if tc.arguments.strip() else {}
                    except json.JSONDecodeError as exc:
                        err_text = f"Error: Invalid JSON arguments for {tc.name}: {exc}"
                        await self._persist_tool_run(
                            turn_id=turn_id,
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
                    canonical_args_json = json.dumps(parsed_args, sort_keys=True)

                    needs_gate = self._tool_runner.needs_approval(tc.name, parsed_args)
                    approval_id: str | None = None
                    approval_status: Literal["auto", "approved", "rejected", "expired"] = "auto"

                    if needs_gate:
                        approval_id, decision = await self._await_approval(
                            active=active,
                            tool_name=tc.name,
                            args=parsed_args,
                        )
                        if decision in ("reject", "expired"):
                            approval_status = "rejected" if decision == "reject" else "expired"
                            rejection_msg = (
                                "User rejected this action"
                                if decision == "reject"
                                else "User rejected this action (approval request expired)"
                            )
                            structured = json.dumps(
                                {"status": approval_status, "message": rejection_msg}
                            )
                            await self._persist_tool_run(
                                turn_id=turn_id,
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
                            continue
                        approval_status = "approved"

                    await self._set_stage(active, MascotState.EXECUTING, _tool_stage_label(tc.name))
                    result = await self._tool_runner.execute(tc.name, parsed_args)
                    await self._persist_tool_run(
                        turn_id=turn_id,
                        ordinal=tool_ordinal,
                        tool_name=tc.name,
                        args_json=canonical_args_json,
                        approval_status=approval_status,
                        approval_id=approval_id,
                        exit_code=result.exit_code,
                        duration_ms=result.duration_ms,
                        output_text=result.db_output,
                        truncated=result.truncated,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.call_id,
                            "content": result.llm_output,
                        }
                    )

                await self._set_stage(active, MascotState.THINKING, "Thinking...")
                if iteration == MAX_TOOL_ITERATIONS - 1:
                    hit_iteration_cap = True

            if hit_iteration_cap:
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            f"You reached the maximum of {MAX_TOOL_ITERATIONS} tool-call "
                            "iterations for this Turn. Provide your final response to the user "
                            "without calling additional tools."
                        ),
                    }
                )
                await self._stream_step(
                    active=active,
                    messages=messages,
                    tools=[],
                    metrics=metrics,
                )

            if self._tier2_extractor is not None:
                trace_payload["extraction"] = (
                    build_skipped_extraction_trace("trivial_turn")
                    if is_trivial_turn(user_text)
                    else {"status": "pending"}
                )
                memory_trace_json = json.dumps(trace_payload, sort_keys=True)

            completed_at = _utc_now_iso()
            latency_ms = int((time.monotonic() - started_monotonic) * 1000)

            assistant_item = await self._insert_message(
                turn_id=turn_id,
                role="assistant",
                content=active.buffered_text,
                client_msg_id=None,
                created_at=completed_at,
            )
            await self._persist_turn_final_state(
                turn_id=turn_id,
                db_status="completed",
                completed_at=completed_at,
                latency_ms=latency_ms,
                metrics=metrics,
                memory_trace_json=memory_trace_json,
            )

            if self._trace_logger is not None:
                self._trace_logger.emit(
                    "turn.completed",
                    turn_id=turn_id,
                    latency_ms=latency_ms,
                    tool_run_count=tool_ordinal,
                    **metrics.to_log_fields(),
                )

            self._clear_active_state(turn_id)
            await self._ws_manager.broadcast_json(
                _item_to_ws_event(assistant_item).model_dump(mode="json")
            )
            if self._tier2_extractor is not None:
                self._tier2_extractor.enqueue(
                    turn_id=turn_id,
                    user_text=user_text,
                    assistant_text=active.buffered_text,
                )
            if self._rolling_summary is not None:
                self._rolling_summary.schedule_check()
        except asyncio.CancelledError:
            await self._finish_turn_failure(
                turn_id=turn_id,
                started_monotonic=started_monotonic,
                metrics=metrics,
                memory_trace_json=memory_trace_json,
                db_status="cancelled",
                code="turn_cancelled",
                message="Turn cancelled.",
                retryable=False,
                record_error=False,
            )
        except Exception as exc:
            await self._finish_turn_failure(
                turn_id=turn_id,
                started_monotonic=started_monotonic,
                metrics=metrics,
                memory_trace_json=memory_trace_json,
                db_status="error",
                code="llm_error",
                message=str(exc) or "LLM request failed.",
                retryable=True,
                record_error=True,
            )

    async def _persist_turn_final_state(
        self,
        *,
        turn_id: str,
        db_status: Literal["completed", "cancelled", "error"],
        completed_at: str,
        latency_ms: int,
        metrics: _TurnMetrics,
        memory_trace_json: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        await self._db.connection.execute(
            """
            UPDATE turns
            SET status = ?,
                completed_at = ?,
                model_provider = ?,
                model_id = ?,
                fallback_used = ?,
                prompt_tokens = ?,
                completion_tokens = ?,
                latency_ms = ?,
                error_code = ?,
                error_message = ?,
                memory_trace_json = ?
            WHERE turn_id = ?
            """,
            (
                db_status,
                completed_at,
                metrics.model_provider,
                metrics.model_id,
                int(metrics.fallback_used),
                metrics.prompt_tokens,
                metrics.completion_tokens,
                latency_ms,
                error_code,
                error_message,
                memory_trace_json,
                turn_id,
            ),
        )
        await self._db.connection.commit()

    async def _finish_turn_failure(
        self,
        *,
        turn_id: str,
        started_monotonic: float,
        metrics: _TurnMetrics,
        db_status: Literal["cancelled", "error"],
        code: str,
        message: str,
        retryable: bool,
        record_error: bool,
        memory_trace_json: str | None = None,
    ) -> None:
        completed_at = _utc_now_iso()
        latency_ms = int((time.monotonic() - started_monotonic) * 1000)
        with contextlib.suppress(Exception):
            await self._persist_turn_final_state(
                turn_id=turn_id,
                db_status=db_status,
                completed_at=completed_at,
                latency_ms=latency_ms,
                metrics=metrics,
                memory_trace_json=memory_trace_json,
                error_code=code if record_error else None,
                error_message=message if record_error else None,
            )

        if self._trace_logger is not None:
            self._trace_logger.emit(
                "turn.cancelled" if db_status == "cancelled" else "turn.error",
                turn_id=turn_id,
                latency_ms=latency_ms,
                error_code=code if record_error else None,
                error_message=message if record_error else None,
                **metrics.to_log_fields(),
            )

        self._clear_active_state(turn_id)
        err_ev = TurnErrorEvent(
            type="turn.error",
            turn_id=turn_id,
            code=code,
            message=message,
            retryable=retryable,
        )
        with contextlib.suppress(Exception):
            await self._ws_manager.broadcast_json(err_ev.model_dump(mode="json"))

    def _clear_active_state(self, turn_id: str) -> None:
        if self._active is not None and self._active.turn_id == turn_id:
            self._active = None

    async def _insert_message(
        self,
        *,
        turn_id: str,
        role: Literal["user", "assistant"],
        content: str,
        client_msg_id: str | None,
        created_at: str,
    ) -> TimelineMessageItem:
        message_id = f"msg_{uuid4().hex[:16]}"
        cursor = await self._db.connection.execute(
            """
            INSERT INTO timeline_messages (
                message_id, turn_id, role, content, client_msg_id, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (message_id, turn_id, role, content, client_msg_id, created_at),
        )
        seq = int(cursor.lastrowid or 0)
        await cursor.close()
        return TimelineMessageItem(
            seq=seq,
            message_id=message_id,
            turn_id=turn_id,
            role=role,
            content=content,
            client_msg_id=client_msg_id,
            created_at=created_at,
        )

    async def _find_by_client_msg_id(self, client_msg_id: str) -> TimelineMessageItem | None:
        cursor = await self._db.connection.execute(
            """
            SELECT seq, message_id, turn_id, role, content, client_msg_id, created_at
            FROM timeline_messages
            WHERE client_msg_id = ?
            """,
            (client_msg_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return None if row is None else _row_to_timeline_item(row)

    async def _find_assistant_for_turn(self, turn_id: str) -> TimelineMessageItem | None:
        cursor = await self._db.connection.execute(
            """
            SELECT seq, message_id, turn_id, role, content, client_msg_id, created_at
            FROM timeline_messages
            WHERE turn_id = ? AND role = 'assistant'
            ORDER BY seq ASC
            LIMIT 1
            """,
            (turn_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return None if row is None else _row_to_timeline_item(row)
