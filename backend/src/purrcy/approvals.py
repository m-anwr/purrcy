"""Shared Approval Gate queue for foreground Turns and Background Tasks."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from purrcy.browser_handoff import DisplayUnavailableError, HeadedBrowserProcess
from purrcy.contracts import (
    ApprovalRequestEvent,
    ApprovalResolvedEvent,
    ApprovalSource,
    HandoffAction,
    PendingApprovalSnapshot,
)
from purrcy.tools import APPROVAL_TIMEOUT_SECONDS, build_approval_preview

if TYPE_CHECKING:
    from purrcy.ws import ConnectionManager

ApprovalDecision = Literal[
    "approve", "approve_site_task", "approve_standing", "approve_task", "reject", "expired"
]

_UNSET: Any = object()


@dataclass(slots=True)
class _QueuedApproval:
    snapshot: PendingApprovalSnapshot
    future: asyncio.Future[ApprovalDecision]
    expiry_timer: asyncio.TimerHandle | None = None
    on_open_workstation: Callable[[], Awaitable[HeadedBrowserProcess]] | None = None
    headed_process: HeadedBrowserProcess | None = None
    window_watcher: asyncio.Task[None] | None = None
    handoff_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ApprovalCoordinator:
    """Ordered queue of pending Approval Gates shared across Turns and Background Tasks.

    Foreground Turn gates take display precedence over Background Task gates, with FIFO
    ordering within each tier. Foreground gates auto-expire after the configured timeout
    (default 5 minutes), while Background Task gates have ``expires_at=None`` and wait
    until resolved, cancelled, or Host Node shutdown.
    """

    def __init__(
        self,
        ws_manager: ConnectionManager,
        *,
        default_turn_timeout_seconds: float = APPROVAL_TIMEOUT_SECONDS,
    ) -> None:
        self._ws_manager = ws_manager
        self._default_turn_timeout_seconds = default_turn_timeout_seconds
        self._queue: list[_QueuedApproval] = []
        self._on_approval_opened: Callable[[PendingApprovalSnapshot], Awaitable[None]] | None = None

    def set_on_approval_opened(
        self, callback: Callable[[PendingApprovalSnapshot], Awaitable[None]] | None
    ) -> None:
        """Register a Web Push hook fired once when a new Approval Gate opens."""
        self._on_approval_opened = callback

    async def _notify_opened(self, snapshot: PendingApprovalSnapshot) -> None:
        if self._on_approval_opened is not None:
            with contextlib.suppress(Exception):
                await self._on_approval_opened(snapshot)

    @property
    def has_active_headed_handoff(self) -> bool:
        """Return True when any Browser Handoff has an open headed workstation window."""
        return any(
            entry.snapshot.kind == "browser_handoff"
            and entry.snapshot.handoff_state == "handed_off"
            for entry in self._queue
        )

    def pending_snapshots(self) -> list[PendingApprovalSnapshot]:
        """Return queued Approval Gates with foreground Turn precedence, then FIFO."""
        turn_gates = [entry.snapshot for entry in self._queue if entry.snapshot.source == "turn"]
        bg_gates = [
            entry.snapshot for entry in self._queue if entry.snapshot.source == "background_task"
        ]
        return [*turn_gates, *bg_gates]

    def get_pending_for_turn(self, turn_id: str) -> PendingApprovalSnapshot | None:
        """Return the active pending Approval Gate for a foreground Turn, if any."""
        for entry in self._queue:
            if entry.snapshot.source == "turn" and entry.snapshot.turn_id == turn_id:
                return entry.snapshot
        return None

    async def request_approval(
        self,
        *,
        source: ApprovalSource,
        tool_name: str,
        args: dict[str, Any],
        turn_id: str | None = None,
        background_task_id: str | None = None,
        background_task_title: str | None = None,
        timeout_seconds: float | None = _UNSET,
        action_summary: str | None = None,
        detail: str | None = None,
        grant_scope_label: str | None = None,
        standing_grant_label: str | None = None,
        task_grant_label: str | None = None,
        risk_badge: str | None = None,
    ) -> tuple[str, ApprovalDecision]:
        """Enqueue an Approval Gate, broadcast approval.request, and await its decision."""
        approval_id = f"apr_{uuid4().hex[:16]}"
        if action_summary is None or detail is None:
            default_summary, default_detail = build_approval_preview(tool_name, args)
            action_summary = default_summary if action_summary is None else action_summary
            detail = default_detail if detail is None else detail

        effective_timeout: float | None
        if timeout_seconds is _UNSET:
            effective_timeout = self._default_turn_timeout_seconds if source == "turn" else None
        else:
            effective_timeout = timeout_seconds

        expires_at: str | None = None
        if effective_timeout is not None:
            expires_at = (datetime.now(UTC) + timedelta(seconds=effective_timeout)).isoformat()

        loop = asyncio.get_running_loop()
        future: asyncio.Future[ApprovalDecision] = loop.create_future()
        snapshot = PendingApprovalSnapshot(
            approval_id=approval_id,
            source=source,
            turn_id=turn_id,
            background_task_id=background_task_id,
            background_task_title=background_task_title,
            tool_name=tool_name,
            action_summary=action_summary,
            detail=detail,
            expires_at=expires_at,
            grant_scope_label=grant_scope_label,
            standing_grant_label=standing_grant_label,
            task_grant_label=task_grant_label,
            risk_badge=risk_badge,
        )
        entry = _QueuedApproval(snapshot=snapshot, future=future)

        if effective_timeout is not None:

            def _on_timeout() -> None:
                if not entry.future.done():
                    entry.future.set_result("expired")

            entry.expiry_timer = loop.call_later(effective_timeout, _on_timeout)

        self._queue.append(entry)
        await self._broadcast_request(entry.snapshot)

        try:
            # Inside the guarded block: a cancellation during the push hook must
            # still remove the gate and broadcast approval.resolved.
            await self._notify_opened(entry.snapshot)
            decision = await future
        except asyncio.CancelledError:
            self._remove_entry(entry)
            with contextlib.suppress(Exception):
                await self._broadcast_resolved(entry.snapshot, "reject")
            raise
        finally:
            self._remove_entry(entry)

        await self._broadcast_resolved(entry.snapshot, decision)
        return approval_id, decision

    async def request_browser_handoff(
        self,
        *,
        source: ApprovalSource,
        reason: str,
        redacted_url: str | None,
        on_open_workstation: Callable[[], Awaitable[HeadedBrowserProcess]],
        turn_id: str | None = None,
        background_task_id: str | None = None,
        background_task_title: str | None = None,
        timeout_seconds: float | None = _UNSET,
    ) -> tuple[str, ApprovalDecision]:
        """Enqueue a two-phase Browser Handoff in the unified Approval Gate queue."""
        approval_id = f"apr_{uuid4().hex[:16]}"

        effective_timeout: float | None
        if timeout_seconds is _UNSET:
            effective_timeout = self._default_turn_timeout_seconds if source == "turn" else None
        else:
            effective_timeout = timeout_seconds

        expires_at: str | None = None
        if effective_timeout is not None:
            expires_at = (datetime.now(UTC) + timedelta(seconds=effective_timeout)).isoformat()

        loop = asyncio.get_running_loop()
        future: asyncio.Future[ApprovalDecision] = loop.create_future()
        snapshot = PendingApprovalSnapshot(
            approval_id=approval_id,
            kind="browser_handoff",
            source=source,
            turn_id=turn_id,
            background_task_id=background_task_id,
            background_task_title=background_task_title,
            tool_name="browser_request_handoff",
            action_summary=reason.strip() or "Browser handoff requested",
            detail=(redacted_url or "").strip() or "(current page)",
            expires_at=expires_at,
            handoff_state="waiting",
            handoff_error=None,
        )
        entry = _QueuedApproval(
            snapshot=snapshot,
            future=future,
            on_open_workstation=on_open_workstation,
        )

        if effective_timeout is not None:

            def _on_timeout() -> None:
                if not entry.future.done():
                    entry.future.set_result("expired")

            entry.expiry_timer = loop.call_later(effective_timeout, _on_timeout)

        self._queue.append(entry)
        await self._broadcast_request(entry.snapshot)

        try:
            # Inside the guarded block: a cancellation during the push hook must
            # still remove the gate and broadcast approval.resolved.
            await self._notify_opened(entry.snapshot)
            decision = await future
        except asyncio.CancelledError:
            await self._cleanup_handoff_resources(entry)
            self._remove_entry(entry)
            with contextlib.suppress(Exception):
                await self._broadcast_resolved(entry.snapshot, "reject")
            raise
        finally:
            await self._cleanup_handoff_resources(entry)
            self._remove_entry(entry)

        await self._broadcast_resolved(entry.snapshot, decision)
        return approval_id, decision

    async def handle_handoff_action(
        self,
        *,
        approval_id: str,
        action: HandoffAction,
    ) -> bool:
        """Handle a client handoff.action (open_workstation, resume, cancel) for a handoff."""
        entry: _QueuedApproval | None = None
        for candidate in self._queue:
            if (
                candidate.snapshot.approval_id == approval_id
                and candidate.snapshot.kind == "browser_handoff"
            ):
                entry = candidate
                break
        if entry is None:
            return False

        async with entry.handoff_lock:
            if entry.future.done():
                return False

            if action == "cancel":
                if entry.expiry_timer is not None:
                    entry.expiry_timer.cancel()
                    entry.expiry_timer = None
                entry.future.set_result("reject")
                return True

            if action == "resume":
                if entry.snapshot.handoff_state != "handed_off":
                    return False
                entry.future.set_result("approve")
                return True

            if action == "open_workstation":
                if entry.snapshot.handoff_state == "handed_off":
                    return True
                if entry.on_open_workstation is None:
                    return False
                try:
                    proc = await entry.on_open_workstation()
                except (DisplayUnavailableError, OSError, RuntimeError) as exc:
                    entry.snapshot = entry.snapshot.model_copy(
                        update={
                            "handoff_state": "waiting",
                            "handoff_error": str(exc),
                        }
                    )
                    await self._broadcast_request(entry.snapshot)
                    return True

                # Headed window launched: pause/clear foreground expiry timer so 2FA never aborts.
                if entry.expiry_timer is not None:
                    entry.expiry_timer.cancel()
                    entry.expiry_timer = None
                entry.headed_process = proc
                entry.snapshot = entry.snapshot.model_copy(
                    update={
                        "handoff_state": "handed_off",
                        "handoff_error": None,
                        "expires_at": None,
                    }
                )
                await self._broadcast_request(entry.snapshot)

                async def _watch_window_close() -> None:
                    try:
                        await proc.wait()
                    except asyncio.CancelledError:
                        return
                    except Exception:
                        pass
                    if not entry.future.done():
                        entry.future.set_result("approve")

                entry.window_watcher = asyncio.create_task(_watch_window_close())
                return True

        return False

    async def _cleanup_handoff_resources(self, entry: _QueuedApproval) -> None:
        watcher = entry.window_watcher
        entry.window_watcher = None
        if watcher is not None and not watcher.done():
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await watcher
        proc = entry.headed_process
        entry.headed_process = None
        if proc is not None:
            with contextlib.suppress(Exception):
                await proc.terminate()

    def respond(
        self,
        *,
        approval_id: str,
        decision: Literal[
            "approve", "approve_site_task", "approve_standing", "approve_task", "reject"
        ],
    ) -> bool:
        """Resolve any pending Approval Gate by ID; the first Paired Device response wins."""
        for entry in self._queue:
            if entry.snapshot.approval_id == approval_id:
                if entry.future.done():
                    return False
                if entry.expiry_timer is not None:
                    entry.expiry_timer.cancel()
                    entry.expiry_timer = None
                effective_decision: ApprovalDecision = decision
                if decision == "approve_site_task" and entry.snapshot.grant_scope_label is None:
                    effective_decision = "approve"
                if decision == "approve_standing" and entry.snapshot.standing_grant_label is None:
                    effective_decision = "approve"
                if decision == "approve_task" and entry.snapshot.task_grant_label is None:
                    effective_decision = "approve"
                entry.future.set_result(effective_decision)
                return True
        return False

    async def promote_to_background(
        self,
        approval_id: str,
        *,
        background_task_id: str,
        background_task_title: str,
    ) -> PendingApprovalSnapshot | None:
        """Convert a pending foreground Approval Gate into a Background Task gate in place.

        Cancels the foreground 5-minute expiry timer and clears ``expires_at`` without
        cancelling the underlying ``asyncio.Future``.
        """
        for entry in self._queue:
            if entry.snapshot.approval_id == approval_id:
                if entry.future.done():
                    return None
                if entry.expiry_timer is not None:
                    entry.expiry_timer.cancel()
                    entry.expiry_timer = None
                entry.snapshot = entry.snapshot.model_copy(
                    update={
                        "source": "background_task",
                        "background_task_id": background_task_id,
                        "background_task_title": background_task_title,
                        "expires_at": None,
                    }
                )
                await self._broadcast_request(entry.snapshot)
                return entry.snapshot
        return None

    def shutdown(self) -> None:
        """Cancel all pending expiry timers and reject unresolved gates on Host Node shutdown."""
        entries = list(self._queue)
        self._queue.clear()
        for entry in entries:
            if entry.expiry_timer is not None:
                entry.expiry_timer.cancel()
                entry.expiry_timer = None
            if not entry.future.done():
                entry.future.set_result("reject")

    def _remove_entry(self, entry: _QueuedApproval) -> None:
        if entry.expiry_timer is not None:
            entry.expiry_timer.cancel()
            entry.expiry_timer = None
        if entry in self._queue:
            self._queue.remove(entry)

    async def _broadcast_request(self, snapshot: PendingApprovalSnapshot) -> None:
        req_ev = ApprovalRequestEvent(
            type="approval.request",
            approval_id=snapshot.approval_id,
            kind=snapshot.kind,
            source=snapshot.source,
            turn_id=snapshot.turn_id,
            background_task_id=snapshot.background_task_id,
            background_task_title=snapshot.background_task_title,
            tool_name=snapshot.tool_name,
            action_summary=snapshot.action_summary,
            detail=snapshot.detail,
            expires_at=snapshot.expires_at,
            handoff_state=snapshot.handoff_state,
            handoff_error=snapshot.handoff_error,
            grant_scope_label=snapshot.grant_scope_label,
            standing_grant_label=snapshot.standing_grant_label,
            task_grant_label=snapshot.task_grant_label,
            risk_badge=snapshot.risk_badge,
        )
        await self._ws_manager.broadcast_json(req_ev.model_dump(mode="json"))

    async def _broadcast_resolved(
        self,
        snapshot: PendingApprovalSnapshot,
        decision: ApprovalDecision,
    ) -> None:
        resolved_ev = ApprovalResolvedEvent(
            type="approval.resolved",
            approval_id=snapshot.approval_id,
            decision=decision,
            source=snapshot.source,
            turn_id=snapshot.turn_id,
            background_task_id=snapshot.background_task_id,
            background_task_title=snapshot.background_task_title,
        )
        await self._ws_manager.broadcast_json(resolved_ev.model_dump(mode="json"))
