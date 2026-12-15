"""Background Task lifecycle manager, Shell Task runner, and durable completion queue."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast
from uuid import uuid4

from purrcy.config import HostConfig
from purrcy.contracts import (
    BackgroundTaskKind,
    BackgroundTaskSnapshot,
    BackgroundTaskStatus,
    BackgroundTaskTraceResponse,
    BackgroundUpdatedEvent,
    ToolRunTraceItem,
)
from purrcy.db import Database
from purrcy.tools import DB_OUTPUT_MAX_BYTES, truncate_head_tail
from purrcy.traces import StructuredTraceLogger, sanitize_text

if TYPE_CHECKING:
    from purrcy.ws import ConnectionManager

_SHELL_MEMORY_MAX_BYTES = 512 * 1024  # Bound in-memory stdout accumulation before head+tail DB save
_PREVIEW_MAX_CHARS = 180
_NOTIFICATION_OUTPUT_MAX_BYTES = 4 * 1024
_PROGRESS_BROADCAST_INTERVAL_SECONDS = 0.4
_NON_TERMINAL_STATUSES = ("queued", "running", "awaiting_approval")
_NOTIFIABLE_TERMINAL_STATUSES = ("completed", "failed", "timed_out")


class BackgroundTaskCapacityError(RuntimeError):
    """Raised when spawning a Background Task would exceed the configured concurrency limit."""

    def __init__(self, active_count: int, max_concurrent: int) -> None:
        self.active_count = active_count
        self.max_concurrent = max_concurrent
        super().__init__(
            f"Background task concurrency limit reached ({active_count}/{max_concurrent} active). "
            "Wait for an active task to finish or cancel one before spawning another."
        )


@dataclass(frozen=True, slots=True)
class BackgroundTaskNotification:
    """Compact completion summary queued for coalesced reactive follow-up delivery."""

    task_id: str
    kind: BackgroundTaskKind
    title: str
    status: BackgroundTaskStatus
    result_summary: str
    output_preview: str
    exit_code: int | None
    error_message: str | None
    completed_at: str


@dataclass(slots=True)
class _RunningBackgroundTask:
    snapshot: BackgroundTaskSnapshot
    asyncio_task: asyncio.Task[None] | None = None
    cancelling: bool = False


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _signal_process_group(pid: int, sig: signal.Signals) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pid, sig)


def _extract_progress_preview(text: str) -> str:
    """Return a short sanitized preview from the latest non-empty line of output."""
    cleaned = sanitize_text(text)
    for line in reversed(cleaned.splitlines()):
        stripped = line.strip()
        if stripped:
            if len(stripped) > _PREVIEW_MAX_CHARS:
                return stripped[: _PREVIEW_MAX_CHARS - 1] + "…"
            return stripped
    return ""


def _build_shell_result_summary(
    *,
    status: BackgroundTaskStatus,
    exit_code: int | None,
    timeout_seconds: float,
    output_text: str,
) -> str:
    preview = _extract_progress_preview(output_text)
    if status == "completed":
        return f"Exited with code 0. {preview}".strip() if preview else "Exited with code 0."
    if status == "timed_out":
        return f"Timed out after {timeout_seconds:g}s and process group was terminated."
    if status == "cancelled":
        return "Cancelled by user."
    code_label = f"Exited with code {exit_code}" if exit_code is not None else "Command failed"
    return f"{code_label}. {preview}".strip() if preview else f"{code_label}."


class BackgroundTaskManager:
    """Owns active Background Tasks, Shell Task subprocesses, and durable SQLite persistence."""

    def __init__(
        self,
        db: Database,
        ws_manager: ConnectionManager,
        config: HostConfig | None = None,
        *,
        trace_logger: StructuredTraceLogger | None = None,
        on_task_finished: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._db = db
        self._ws_manager = ws_manager
        self._config = config or HostConfig()
        self._trace_logger = trace_logger
        self._on_task_finished = on_task_finished
        self._active: dict[str, _RunningBackgroundTask] = {}

    def set_on_task_finished(self, callback: Callable[[], Awaitable[None]] | None) -> None:
        self._on_task_finished = callback

    @property
    def max_concurrent(self) -> int:
        return self._config.background_tasks.max_concurrent

    @property
    def default_working_dir(self) -> Path:
        configured = self._config.tools.default_working_dir.strip()
        if configured:
            return Path(configured).expanduser().resolve()
        return Path.home().resolve()

    def _resolve_working_dir(self, raw_cwd: str | None) -> Path:
        if raw_cwd is not None and raw_cwd.strip():
            candidate = Path(raw_cwd.strip()).expanduser()
            resolved = (
                candidate if candidate.is_absolute() else (self.default_working_dir / candidate)
            ).resolve()
        else:
            resolved = self.default_working_dir
        if not resolved.exists() or not resolved.is_dir():
            raise ValueError(f"Working directory not found: {resolved}")
        return resolved

    def active_snapshots(self) -> list[BackgroundTaskSnapshot]:
        """Return snapshots of all currently active Background Tasks ordered by creation time."""
        snapshots = [entry.snapshot for entry in self._active.values()]
        snapshots.sort(key=lambda item: item.created_at)
        return snapshots

    def active_count(self) -> int:
        return len(self._active)

    def has_capacity(self) -> bool:
        return len(self._active) < self.max_concurrent

    async def reconcile_interrupted_on_startup(self) -> int:
        """Mark any non-terminal Background Tasks from a prior Host Node run as interrupted."""
        now = _utc_now_iso()
        placeholders = ",".join("?" for _ in _NON_TERMINAL_STATUSES)
        cursor = await self._db.connection.execute(
            f"""
            UPDATE background_tasks
            SET status = 'interrupted',
                error_message = COALESCE(
                    NULLIF(error_message, ''),
                    'Host Node restarted before this Background Task completed.'
                ),
                completed_at = COALESCE(completed_at, ?)
            WHERE status IN ({placeholders})
            """,
            (now, *_NON_TERMINAL_STATUSES),
        )
        updated = int(cursor.rowcount or 0)
        await cursor.close()
        await self._db.connection.commit()

        if updated > 0 and self._trace_logger is not None:
            self._trace_logger.emit(
                "background_tasks.reconciled_interrupted",
                interrupted_count=updated,
            )
        return updated

    async def spawn_shell_task(
        self,
        *,
        title: str,
        command: str,
        working_dir: str | None = None,
        timeout_seconds: float | None = None,
        origin_turn_id: str | None = None,
        approval_status: Literal["auto", "approved"] = "auto",
        approval_id: str | None = None,
    ) -> BackgroundTaskSnapshot:
        """Validate, persist, broadcast, and launch a detached Shell Task."""
        cleaned_command = command.strip()
        if not cleaned_command:
            raise ValueError("'command' is required.")

        cleaned_title = title.strip() or cleaned_command[:60]
        if not self.has_capacity():
            raise BackgroundTaskCapacityError(self.active_count(), self.max_concurrent)

        cwd = self._resolve_working_dir(working_dir)
        bg_cfg = self._config.background_tasks
        if timeout_seconds is None:
            effective_timeout = float(bg_cfg.shell_default_timeout_seconds)
        else:
            effective_timeout = max(
                0.1, min(float(bg_cfg.shell_max_timeout_seconds), float(timeout_seconds))
            )

        task_id = f"bg_{uuid4().hex[:16]}"
        tool_run_id = f"tr_{uuid4().hex[:16]}"
        now = _utc_now_iso()

        args_payload: dict[str, object] = {
            "command": cleaned_command,
            "working_dir": str(cwd),
            "timeout_seconds": effective_timeout,
        }
        args_json = json.dumps(args_payload, sort_keys=True)

        await self._db.connection.execute(
            """
            INSERT INTO background_tasks (
                id, kind, title, status, origin_turn_id, brief_or_command,
                working_dir, timeout_seconds, created_at, started_at
            )
            VALUES (?, 'shell', ?, 'running', ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                cleaned_title,
                origin_turn_id,
                cleaned_command,
                str(cwd),
                effective_timeout,
                now,
                now,
            ),
        )
        await self._db.connection.execute(
            """
            INSERT INTO tool_runs (
                tool_run_id, turn_id, background_task_id, ordinal, tool_name,
                args_json, approval_status, approval_id, created_at
            )
            VALUES (?, NULL, ?, 1, 'shell_run', ?, ?, ?, ?)
            """,
            (
                tool_run_id,
                task_id,
                args_json,
                approval_status,
                approval_id,
                now,
            ),
        )
        await self._db.connection.commit()

        snapshot = BackgroundTaskSnapshot(
            task_id=task_id,
            kind="shell",
            title=sanitize_text(cleaned_title),
            status="running",
            origin_turn_id=origin_turn_id,
            progress_preview="",
            created_at=now,
            started_at=now,
        )
        running = _RunningBackgroundTask(snapshot=snapshot)
        self._active[task_id] = running

        if self._trace_logger is not None:
            self._trace_logger.emit(
                "background_task.started",
                task_id=task_id,
                kind="shell",
                title=cleaned_title,
                origin_turn_id=origin_turn_id,
                timeout_seconds=effective_timeout,
            )

        await self._broadcast_updated(snapshot)

        running.asyncio_task = asyncio.create_task(
            self._run_shell_task(
                task_id=task_id,
                tool_run_id=tool_run_id,
                command=cleaned_command,
                cwd=cwd,
                timeout_seconds=effective_timeout,
            )
        )
        return snapshot

    async def list_tasks(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        status: BackgroundTaskStatus | None = None,
        active_only: bool = False,
    ) -> tuple[list[BackgroundTaskSnapshot], int]:
        """List active and/or recent Background Tasks with sanitized fields."""
        bounded_limit = max(1, min(100, limit))
        bounded_offset = max(0, offset)

        clauses: list[str] = []
        params: list[object] = []
        if active_only:
            placeholders = ",".join("?" for _ in _NON_TERMINAL_STATUSES)
            clauses.append(f"status IN ({placeholders})")
            params.extend(_NON_TERMINAL_STATUSES)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        count_cursor = await self._db.connection.execute(
            f"SELECT COUNT(*) AS cnt FROM background_tasks {where_sql}",
            tuple(params),
        )
        count_row = await count_cursor.fetchone()
        await count_cursor.close()
        total = int(count_row["cnt"]) if count_row is not None else 0

        cursor = await self._db.connection.execute(
            f"""
            SELECT id, kind, title, status, origin_turn_id, result_summary,
                   output_text, exit_code, error_message, created_at, started_at, completed_at
            FROM background_tasks
            {where_sql}
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
            """,
            (*params, bounded_limit, bounded_offset),
        )
        rows = list(await cursor.fetchall())
        await cursor.close()

        tasks: list[BackgroundTaskSnapshot] = []
        for row in rows:
            tid = str(row["id"])
            live = self._active.get(tid)
            if live is not None:
                tasks.append(live.snapshot)
                continue
            raw_output = "" if row["output_text"] is None else str(row["output_text"])
            tasks.append(
                BackgroundTaskSnapshot(
                    task_id=tid,
                    kind=cast(BackgroundTaskKind, str(row["kind"])),
                    title=sanitize_text(str(row["title"])),
                    status=cast(BackgroundTaskStatus, str(row["status"])),
                    origin_turn_id=(
                        None if row["origin_turn_id"] is None else str(row["origin_turn_id"])
                    ),
                    progress_preview=_extract_progress_preview(raw_output),
                    result_summary=(
                        None
                        if row["result_summary"] is None
                        else sanitize_text(str(row["result_summary"]))
                    ),
                    exit_code=None if row["exit_code"] is None else int(row["exit_code"]),
                    error_message=(
                        None
                        if row["error_message"] is None
                        else sanitize_text(str(row["error_message"]))
                    ),
                    created_at=str(row["created_at"]),
                    started_at=None if row["started_at"] is None else str(row["started_at"]),
                    completed_at=(
                        None if row["completed_at"] is None else str(row["completed_at"])
                    ),
                )
            )
        return tasks, total

    async def get_task_trace(self, task_id: str) -> BackgroundTaskTraceResponse | None:
        """Fetch a single Background Task's full sanitized diagnostic trace and Tool Runs."""
        cursor = await self._db.connection.execute(
            """
            SELECT id, kind, title, status, origin_turn_id, brief_or_command,
                   working_dir, timeout_seconds, model_used, result_summary,
                   output_text, exit_code, error_message,
                   created_at, started_at, completed_at
            FROM background_tasks
            WHERE id = ?
            """,
            (task_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return None

        tr_cursor = await self._db.connection.execute(
            """
            SELECT tool_run_id, ordinal, tool_name, args_json, approval_status, approval_id,
                   exit_code, duration_ms, output_text, truncated, created_at
            FROM tool_runs
            WHERE background_task_id = ?
            ORDER BY ordinal ASC
            """,
            (task_id,),
        )
        tool_rows = list(await tr_cursor.fetchall())
        await tr_cursor.close()

        tool_runs = [
            ToolRunTraceItem(
                tool_run_id=str(tr["tool_run_id"]),
                ordinal=int(tr["ordinal"]),
                tool_name=str(tr["tool_name"]),
                args_json=sanitize_text(str(tr["args_json"])),
                approval_status=cast(
                    Literal["auto", "approved", "rejected", "expired"],
                    str(tr["approval_status"]),
                ),
                approval_id=None if tr["approval_id"] is None else str(tr["approval_id"]),
                exit_code=None if tr["exit_code"] is None else int(tr["exit_code"]),
                duration_ms=None if tr["duration_ms"] is None else int(tr["duration_ms"]),
                output_text=(
                    None if tr["output_text"] is None else sanitize_text(str(tr["output_text"]))
                ),
                truncated=bool(tr["truncated"]),
                created_at=str(tr["created_at"]),
            )
            for tr in tool_rows
        ]

        live = self._active.get(task_id)
        sanitized_output = (
            None if row["output_text"] is None else sanitize_text(str(row["output_text"]))
        )
        progress_preview = (
            live.snapshot.progress_preview
            if live is not None
            else _extract_progress_preview(sanitized_output or "")
        )

        return BackgroundTaskTraceResponse(
            task_id=str(row["id"]),
            kind=cast(BackgroundTaskKind, str(row["kind"])),
            title=sanitize_text(str(row["title"])),
            status=cast(BackgroundTaskStatus, str(row["status"])),
            origin_turn_id=(None if row["origin_turn_id"] is None else str(row["origin_turn_id"])),
            brief_or_command=sanitize_text(str(row["brief_or_command"])),
            working_dir=None if row["working_dir"] is None else str(row["working_dir"]),
            timeout_seconds=(
                None if row["timeout_seconds"] is None else float(row["timeout_seconds"])
            ),
            model_used=None if row["model_used"] is None else str(row["model_used"]),
            progress_preview=progress_preview,
            result_summary=(
                None if row["result_summary"] is None else sanitize_text(str(row["result_summary"]))
            ),
            output_text=sanitized_output,
            exit_code=None if row["exit_code"] is None else int(row["exit_code"]),
            error_message=(
                None if row["error_message"] is None else sanitize_text(str(row["error_message"]))
            ),
            created_at=str(row["created_at"]),
            started_at=None if row["started_at"] is None else str(row["started_at"]),
            completed_at=None if row["completed_at"] is None else str(row["completed_at"]),
            tool_runs=tool_runs,
        )

    async def cancel_task(self, task_id: str) -> bool:
        """Cancel an active Background Task by ID and await clean process-group shutdown."""
        running = self._active.get(task_id)
        if running is None:
            return False
        task = running.asyncio_task
        if task is None or task.done():
            return False
        if not running.cancelling:
            running.cancelling = True
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        return True

    async def list_undelivered_notifications(self) -> list[BackgroundTaskNotification]:
        """Load terminal Background Task outcomes not yet delivered to a Timeline Turn."""
        placeholders = ",".join("?" for _ in _NOTIFIABLE_TERMINAL_STATUSES)
        cursor = await self._db.connection.execute(
            f"""
            SELECT id, kind, title, status, result_summary, output_text,
                   exit_code, error_message, completed_at
            FROM background_tasks
            WHERE status IN ({placeholders})
              AND notification_delivered_at IS NULL
            ORDER BY COALESCE(completed_at, created_at) ASC, created_at ASC
            """,
            _NOTIFIABLE_TERMINAL_STATUSES,
        )
        rows = list(await cursor.fetchall())
        await cursor.close()

        notifications: list[BackgroundTaskNotification] = []
        for row in rows:
            raw_output = "" if row["output_text"] is None else str(row["output_text"])
            bounded_output, _ = truncate_head_tail(
                sanitize_text(raw_output), _NOTIFICATION_OUTPUT_MAX_BYTES
            )
            notifications.append(
                BackgroundTaskNotification(
                    task_id=str(row["id"]),
                    kind=cast(BackgroundTaskKind, str(row["kind"])),
                    title=str(row["title"]),
                    status=cast(BackgroundTaskStatus, str(row["status"])),
                    result_summary=(
                        "" if row["result_summary"] is None else str(row["result_summary"])
                    ),
                    output_preview=bounded_output,
                    exit_code=None if row["exit_code"] is None else int(row["exit_code"]),
                    error_message=(
                        None if row["error_message"] is None else str(row["error_message"])
                    ),
                    completed_at=("" if row["completed_at"] is None else str(row["completed_at"])),
                )
            )
        return notifications

    async def mark_notifications_delivered(self, task_ids: Sequence[str]) -> None:
        """Atomically mark completion notifications as delivered to a Timeline Turn."""
        ids = [tid for tid in task_ids if tid]
        if not ids:
            return
        now = _utc_now_iso()
        placeholders = ",".join("?" for _ in ids)
        await self._db.connection.execute(
            f"""
            UPDATE background_tasks
            SET notification_delivered_at = ?
            WHERE id IN ({placeholders})
              AND notification_delivered_at IS NULL
            """,
            (now, *ids),
        )
        await self._db.connection.commit()

    async def shutdown(self) -> None:
        """Cancel all active Background Tasks and await clean subprocess group termination."""
        entries = list(self._active.values())
        tasks = [
            entry.asyncio_task
            for entry in entries
            if entry.asyncio_task is not None and not entry.asyncio_task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_shell_task(
        self,
        *,
        task_id: str,
        tool_run_id: str,
        command: str,
        cwd: Path,
        timeout_seconds: float,
    ) -> None:
        started_monotonic = time.monotonic()
        proc: asyncio.subprocess.Process | None = None
        output_chunks = bytearray()
        overflowed = False
        last_progress_broadcast = 0.0

        async def _cleanup_group(process: asyncio.subprocess.Process) -> None:
            pgid = process.pid
            _signal_process_group(pgid, signal.SIGTERM)
            with contextlib.suppress(TimeoutError, Exception):
                await asyncio.wait_for(process.wait(), timeout=0.5)
            _signal_process_group(pgid, signal.SIGKILL)
            with contextlib.suppress(TimeoutError, Exception):
                await asyncio.wait_for(process.wait(), timeout=0.5)

        async def _drain_stdout(process: asyncio.subprocess.Process) -> None:
            nonlocal overflowed, last_progress_broadcast
            stream = process.stdout
            if stream is None:
                await process.wait()
                return
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    break
                if len(output_chunks) + len(chunk) <= _SHELL_MEMORY_MAX_BYTES:
                    output_chunks.extend(chunk)
                else:
                    overflowed = True
                    # Preserve head + rolling tail within memory bound
                    keep_head = _SHELL_MEMORY_MAX_BYTES // 2
                    keep_tail = _SHELL_MEMORY_MAX_BYTES - keep_head
                    combined_tail = bytes(output_chunks[keep_head:]) + chunk
                    del output_chunks[keep_head:]
                    output_chunks.extend(combined_tail[-keep_tail:])

                now_mono = time.monotonic()
                if now_mono - last_progress_broadcast >= _PROGRESS_BROADCAST_INTERVAL_SECONDS:
                    last_progress_broadcast = now_mono
                    preview = _extract_progress_preview(
                        output_chunks[-2048:].decode("utf-8", errors="replace")
                    )
                    running_entry = self._active.get(task_id)
                    if (
                        running_entry is not None
                        and preview != running_entry.snapshot.progress_preview
                    ):
                        running_entry.snapshot = running_entry.snapshot.model_copy(
                            update={"progress_preview": preview}
                        )
                        with contextlib.suppress(Exception):
                            await self._broadcast_updated(running_entry.snapshot)
            await process.wait()

        terminal_status: BackgroundTaskStatus = "failed"
        exit_code: int | None = None
        error_message: str | None = None

        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                cwd=str(cwd),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
            await asyncio.wait_for(_drain_stdout(proc), timeout=timeout_seconds)
            exit_code = proc.returncode if proc.returncode is not None else -1
            terminal_status = "completed" if exit_code == 0 else "failed"
            if exit_code != 0:
                error_message = f"Command exited with status {exit_code}."
        except TimeoutError:
            if proc is not None:
                await _cleanup_group(proc)
            terminal_status = "timed_out"
            exit_code = -1
            error_message = (
                f"Command timed out after {timeout_seconds:g}s and process group was terminated."
            )
        except asyncio.CancelledError:
            if proc is not None:
                await _cleanup_group(proc)
            terminal_status = "cancelled"
            exit_code = -1
            error_message = "Background Task cancelled."
            await self._finalize_shell_task(
                task_id=task_id,
                tool_run_id=tool_run_id,
                status=terminal_status,
                raw_output=output_chunks.decode("utf-8", errors="replace"),
                overflowed=overflowed,
                exit_code=exit_code,
                timeout_seconds=timeout_seconds,
                error_message=error_message,
                duration_ms=int((time.monotonic() - started_monotonic) * 1000),
                notify=False,
            )
            return
        except Exception as exc:
            if proc is not None:
                await _cleanup_group(proc)
            terminal_status = "failed"
            exit_code = -1
            error_message = str(exc) or type(exc).__name__

        await self._finalize_shell_task(
            task_id=task_id,
            tool_run_id=tool_run_id,
            status=terminal_status,
            raw_output=output_chunks.decode("utf-8", errors="replace"),
            overflowed=overflowed,
            exit_code=exit_code,
            timeout_seconds=timeout_seconds,
            error_message=error_message,
            duration_ms=int((time.monotonic() - started_monotonic) * 1000),
            notify=True,
        )

    async def _finalize_shell_task(
        self,
        *,
        task_id: str,
        tool_run_id: str,
        status: BackgroundTaskStatus,
        raw_output: str,
        overflowed: bool,
        exit_code: int | None,
        timeout_seconds: float,
        error_message: str | None,
        duration_ms: int,
        notify: bool,
    ) -> None:
        sanitized_output = sanitize_text(raw_output)
        db_output, truncated = truncate_head_tail(sanitized_output, DB_OUTPUT_MAX_BYTES)
        is_truncated = truncated or overflowed
        completed_at = _utc_now_iso()
        result_summary = _build_shell_result_summary(
            status=status,
            exit_code=exit_code,
            timeout_seconds=timeout_seconds,
            output_text=db_output,
        )
        sanitized_error = None if error_message is None else sanitize_text(error_message)

        with contextlib.suppress(Exception):
            await self._db.connection.execute(
                """
                UPDATE background_tasks
                SET status = ?,
                    result_summary = ?,
                    output_text = ?,
                    exit_code = ?,
                    error_message = ?,
                    completed_at = ?
                WHERE id = ?
                """,
                (
                    status,
                    result_summary,
                    db_output,
                    exit_code,
                    sanitized_error,
                    completed_at,
                    task_id,
                ),
            )
            await self._db.connection.execute(
                """
                UPDATE tool_runs
                SET exit_code = ?,
                    duration_ms = ?,
                    output_text = ?,
                    truncated = ?
                WHERE tool_run_id = ?
                """,
                (
                    exit_code,
                    duration_ms,
                    db_output,
                    int(is_truncated),
                    tool_run_id,
                ),
            )
            await self._db.connection.commit()

        running_entry = self._active.pop(task_id, None)
        if running_entry is not None:
            final_snapshot = running_entry.snapshot.model_copy(
                update={
                    "status": status,
                    "progress_preview": _extract_progress_preview(db_output),
                    "result_summary": result_summary,
                    "exit_code": exit_code,
                    "error_message": sanitized_error,
                    "completed_at": completed_at,
                }
            )
            with contextlib.suppress(Exception):
                await self._broadcast_updated(final_snapshot)

        if self._trace_logger is not None:
            self._trace_logger.emit(
                "background_task.finished",
                task_id=task_id,
                kind="shell",
                status=status,
                exit_code=exit_code,
                duration_ms=duration_ms,
                error_message=sanitized_error,
            )

        if notify and self._on_task_finished is not None:
            with contextlib.suppress(Exception):
                await self._on_task_finished()

    async def _broadcast_updated(self, snapshot: BackgroundTaskSnapshot) -> None:
        event = BackgroundUpdatedEvent(type="background.updated", task=snapshot)
        await self._ws_manager.broadcast_json(event.model_dump(mode="json"))
