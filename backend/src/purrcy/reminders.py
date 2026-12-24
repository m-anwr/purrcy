"""Host-owned native Reminder storage, recurrence, and deterministic scheduler (ADR-0017)."""

from __future__ import annotations

import asyncio
import calendar
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from aiosqlite import Row

from purrcy.contracts import (
    ReminderDeletedEvent,
    ReminderFiredEvent,
    ReminderListResponse,
    ReminderPriority,
    ReminderRecord,
    ReminderRecurrence,
    ReminderSource,
    ReminderStatus,
    ReminderUpdatedEvent,
)
from purrcy.db import Database
from purrcy.timestamps import default_routine_timezone, get_configured_timezone

logger = logging.getLogger(__name__)

_RECENT_COMPLETED_LIMIT = 20
_TICK_INTERVAL_SECONDS = 15.0


class ReminderNotFoundError(LookupError):
    """Raised when a Reminder ID does not exist."""


class ReminderValidationError(ValueError):
    """Raised when Reminder input fields fail domain validation."""


def _parse_iso_utc(raw: str | None, *, field_name: str = "remind_at") -> datetime | None:
    if raw is None:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReminderValidationError(
            f"Invalid ISO-8601 timestamp for {field_name}: {raw!r}"
        ) from exc
    if dt.tzinfo is None:
        tz = get_configured_timezone() or ZoneInfo(default_routine_timezone())
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC)


def _format_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _advance_once(local_dt: datetime, recurrence: ReminderRecurrence) -> datetime:
    if recurrence == "daily":
        return local_dt + timedelta(days=1)
    if recurrence == "weekly":
        return local_dt + timedelta(days=7)
    # monthly: preserve day-of-month, clamping to the target month's last day
    month_index = local_dt.month - 1 + 1
    year = local_dt.year + month_index // 12
    month = month_index % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    day = min(local_dt.day, last_day)
    return local_dt.replace(year=year, month=month, day=day)


def advance_next_future_occurrence(
    remind_at_iso: str,
    recurrence: ReminderRecurrence,
    now_utc: datetime,
) -> str:
    """Advance a recurring reminder in the Host timezone until strictly after ``now_utc``.

    Never backfills multiple missed fires while offline: advances in calendar steps
    so the next firing is always strictly in the future.
    """
    base_utc = _parse_iso_utc(remind_at_iso, field_name="remind_at")
    if base_utc is None:
        raise ReminderValidationError("Recurring reminder must have a remind_at timestamp.")
    tz = get_configured_timezone() or ZoneInfo(default_routine_timezone())
    local_dt = base_utc.astimezone(tz)
    target_now = now_utc.astimezone(UTC)
    candidate_local = _advance_once(local_dt, recurrence)
    while candidate_local.astimezone(UTC) <= target_now:
        candidate_local = _advance_once(candidate_local, recurrence)
    return _format_utc(candidate_local.astimezone(UTC))


def _row_to_record(row: Row) -> ReminderRecord:
    remind_at = str(row["remind_at"]) if row["remind_at"] is not None else None
    snoozed_until = str(row["snoozed_until"]) if row["snoozed_until"] is not None else None
    effective_at = snoozed_until or remind_at
    return ReminderRecord(
        id=str(row["id"]),
        title=str(row["title"]),
        notes=str(row["notes"] or ""),
        status=str(row["status"]),  # type: ignore[arg-type]
        remind_at=remind_at,
        snoozed_until=snoozed_until,
        effective_at=effective_at,
        recurrence=str(row["recurrence"]) if row["recurrence"] is not None else None,  # type: ignore[arg-type]
        priority=str(row["priority"]),  # type: ignore[arg-type]
        source=str(row["source"]),  # type: ignore[arg-type]
        source_ref=str(row["source_ref"]) if row["source_ref"] is not None else None,
        last_fired_at=str(row["last_fired_at"]) if row["last_fired_at"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        completed_at=str(row["completed_at"]) if row["completed_at"] is not None else None,
    )


class ReminderService:
    """Owns SQLite persistence and deterministic scheduling for Reminders."""

    def __init__(
        self,
        db: Database,
        *,
        broadcast: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        notify_due: Callable[[ReminderRecord], Awaitable[None]] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._broadcast = broadcast
        self._notify_due = notify_due
        self._now = now or (lambda: datetime.now(UTC))
        self._lock = asyncio.Lock()
        self._scheduler: asyncio.Task[None] | None = None

    def _current_utc(self) -> datetime:
        current = self._now()
        if current.tzinfo is None:
            return current.replace(tzinfo=UTC)
        return current.astimezone(UTC)

    async def _emit(self, payload: dict[str, Any]) -> None:
        if self._broadcast is None:
            return
        try:
            await self._broadcast(payload)
        except Exception:
            logger.exception("Failed to broadcast reminder event")

    async def start(self) -> None:
        """Start the deterministic reminder scheduler loop."""
        if self._scheduler is not None and not self._scheduler.done():
            return
        self._scheduler = asyncio.create_task(self._loop(), name="purrcy-reminders-scheduler")

    async def shutdown(self) -> None:
        """Stop the scheduler loop cleanly."""
        if self._scheduler is None:
            return
        task = self._scheduler
        self._scheduler = None
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Reminder scheduler tick failed")
            await asyncio.sleep(_TICK_INTERVAL_SECONDS)

    async def get(self, reminder_id: str) -> ReminderRecord:
        cursor = await self._db.connection.execute(
            "SELECT * FROM reminders WHERE id = ?",
            (reminder_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            raise ReminderNotFoundError(f"Reminder not found: {reminder_id}")
        return _row_to_record(row)

    async def list_due(self) -> list[ReminderRecord]:
        now_iso = _format_utc(self._current_utc())
        cursor = await self._db.connection.execute(
            """
            SELECT * FROM reminders
            WHERE status = 'open'
              AND COALESCE(snoozed_until, remind_at) IS NOT NULL
              AND COALESCE(snoozed_until, remind_at) <= ?
            ORDER BY COALESCE(snoozed_until, remind_at) ASC
            """,
            (now_iso,),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [_row_to_record(row) for row in rows]

    async def list_open(self, *, include_undated: bool = True) -> list[ReminderRecord]:
        if include_undated:
            sql = """
                SELECT * FROM reminders
                WHERE status = 'open'
                ORDER BY
                    CASE WHEN COALESCE(snoozed_until, remind_at) IS NULL THEN 1 ELSE 0 END ASC,
                    COALESCE(snoozed_until, remind_at) ASC,
                    created_at DESC
            """
        else:
            sql = """
                SELECT * FROM reminders
                WHERE status = 'open'
                  AND COALESCE(snoozed_until, remind_at) IS NOT NULL
                ORDER BY COALESCE(snoozed_until, remind_at) ASC
            """
        cursor = await self._db.connection.execute(sql)
        rows = await cursor.fetchall()
        await cursor.close()
        return [_row_to_record(row) for row in rows]

    async def list_all(self) -> ReminderListResponse:
        open_items = await self.list_open(include_undated=True)
        cursor = await self._db.connection.execute(
            """
            SELECT * FROM reminders
            WHERE status IN ('done', 'dismissed')
            ORDER BY COALESCE(completed_at, updated_at) DESC
            LIMIT ?
            """,
            (_RECENT_COMPLETED_LIMIT,),
        )
        completed_rows = await cursor.fetchall()
        await cursor.close()
        recent_completed = [_row_to_record(row) for row in completed_rows]
        now_iso = _format_utc(self._current_utc())
        due_count = sum(
            1
            for item in open_items
            if item.effective_at is not None and item.effective_at <= now_iso
        )
        return ReminderListResponse(
            open=open_items,
            recent_completed=recent_completed,
            due_count=due_count,
        )

    async def create(
        self,
        *,
        title: str,
        notes: str = "",
        remind_at: str | None = None,
        recurrence: ReminderRecurrence | None = None,
        priority: ReminderPriority = "urgent",
        source: ReminderSource = "user",
        source_ref: str | None = None,
    ) -> ReminderRecord:
        cleaned_title = title.strip()
        if not cleaned_title:
            raise ReminderValidationError("Reminder title cannot be empty.")
        parsed_remind_at = _parse_iso_utc(remind_at, field_name="remind_at")
        if recurrence is not None and parsed_remind_at is None:
            raise ReminderValidationError("Recurring reminders require a remind_at timestamp.")
        remind_iso = _format_utc(parsed_remind_at) if parsed_remind_at is not None else None
        now_iso = _format_utc(self._current_utc())
        reminder_id = f"rem_{uuid4().hex[:12]}"
        cleaned_ref = source_ref.strip() if source_ref and source_ref.strip() else None

        async with self._lock:
            await self._db.connection.execute(
                """
                INSERT INTO reminders (
                    id, title, notes, status, remind_at, snoozed_until, recurrence,
                    priority, source, source_ref, last_fired_at,
                    created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, 'open', ?, NULL, ?, ?, ?, ?, NULL, ?, ?, NULL)
                """,
                (
                    reminder_id,
                    cleaned_title,
                    notes.strip(),
                    remind_iso,
                    recurrence,
                    priority,
                    source,
                    cleaned_ref,
                    now_iso,
                    now_iso,
                ),
            )
            await self._db.connection.commit()
            record = await self.get(reminder_id)

        await self._emit(
            ReminderUpdatedEvent(type="reminder.updated", reminder=record).model_dump(mode="json")
        )
        return record

    async def upsert_from_routine(
        self,
        *,
        source_ref: str,
        title: str,
        notes: str = "",
        remind_at: str | None = None,
        recurrence: ReminderRecurrence | None = None,
        priority: ReminderPriority = "normal",
    ) -> tuple[ReminderRecord, bool]:
        """Idempotently create or update a Routine-sourced Reminder keyed by ``source_ref``.

        Returns ``(record, created)``.
        """
        cleaned_ref = source_ref.strip()
        if not cleaned_ref:
            raise ReminderValidationError("source_ref is required for routine reminder upsert.")
        cleaned_title = title.strip()
        if not cleaned_title:
            raise ReminderValidationError("Reminder title cannot be empty.")
        parsed_remind_at = _parse_iso_utc(remind_at, field_name="remind_at")
        if recurrence is not None and parsed_remind_at is None:
            raise ReminderValidationError("Recurring reminders require a remind_at timestamp.")
        remind_iso = _format_utc(parsed_remind_at) if parsed_remind_at is not None else None
        now_iso = _format_utc(self._current_utc())

        async with self._lock:
            cursor = await self._db.connection.execute(
                "SELECT * FROM reminders WHERE source_ref = ?",
                (cleaned_ref,),
            )
            existing = await cursor.fetchone()
            await cursor.close()

            if existing is None:
                reminder_id = f"rem_{uuid4().hex[:12]}"
                await self._db.connection.execute(
                    """
                    INSERT INTO reminders (
                        id, title, notes, status, remind_at, snoozed_until, recurrence,
                        priority, source, source_ref, last_fired_at,
                        created_at, updated_at, completed_at
                    ) VALUES (?, ?, ?, 'open', ?, NULL, ?, ?, 'routine', ?, NULL, ?, ?, NULL)
                    """,
                    (
                        reminder_id,
                        cleaned_title,
                        notes.strip(),
                        remind_iso,
                        recurrence,
                        priority,
                        cleaned_ref,
                        now_iso,
                        now_iso,
                    ),
                )
                await self._db.connection.commit()
                record = await self.get(reminder_id)
                created = True
            else:
                reminder_id = str(existing["id"])
                old_remind = (
                    str(existing["remind_at"]) if existing["remind_at"] is not None else None
                )
                reset_fired = old_remind != remind_iso
                last_fired = None if reset_fired else existing["last_fired_at"]
                snoozed = None if reset_fired else existing["snoozed_until"]
                await self._db.connection.execute(
                    """
                    UPDATE reminders
                    SET title = ?, notes = ?, remind_at = ?, snoozed_until = ?,
                        recurrence = ?, priority = ?, last_fired_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        cleaned_title,
                        notes.strip(),
                        remind_iso,
                        snoozed,
                        recurrence,
                        priority,
                        last_fired,
                        now_iso,
                        reminder_id,
                    ),
                )
                await self._db.connection.commit()
                record = await self.get(reminder_id)
                created = False

        await self._emit(
            ReminderUpdatedEvent(type="reminder.updated", reminder=record).model_dump(mode="json")
        )
        return record, created

    async def update(
        self,
        reminder_id: str,
        *,
        title: str | None = None,
        notes: str | None = None,
        remind_at: str | None = None,
        clear_remind_at: bool = False,
        recurrence: ReminderRecurrence | None = None,
        clear_recurrence: bool = False,
        priority: ReminderPriority | None = None,
    ) -> ReminderRecord:
        async with self._lock:
            existing = await self.get(reminder_id)
            new_title = existing.title if title is None else title.strip()
            if not new_title:
                raise ReminderValidationError("Reminder title cannot be empty.")
            new_notes = existing.notes if notes is None else notes.strip()
            if clear_remind_at:
                new_remind_at: str | None = None
            elif remind_at is not None:
                parsed = _parse_iso_utc(remind_at, field_name="remind_at")
                new_remind_at = _format_utc(parsed) if parsed is not None else None
            else:
                new_remind_at = existing.remind_at

            if clear_recurrence:
                new_recurrence: ReminderRecurrence | None = None
            elif recurrence is not None:
                new_recurrence = recurrence
            else:
                new_recurrence = existing.recurrence

            if new_recurrence is not None and new_remind_at is None:
                raise ReminderValidationError("Recurring reminders require a remind_at timestamp.")

            new_priority: ReminderPriority = existing.priority if priority is None else priority
            schedule_changed = new_remind_at != existing.remind_at
            new_snoozed = None if schedule_changed else existing.snoozed_until
            new_last_fired = None if schedule_changed else existing.last_fired_at
            now_iso = _format_utc(self._current_utc())

            await self._db.connection.execute(
                """
                UPDATE reminders
                SET title = ?, notes = ?, remind_at = ?, snoozed_until = ?,
                    recurrence = ?, priority = ?, last_fired_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_title,
                    new_notes,
                    new_remind_at,
                    new_snoozed,
                    new_recurrence,
                    new_priority,
                    new_last_fired,
                    now_iso,
                    reminder_id,
                ),
            )
            await self._db.connection.commit()
            record = await self.get(reminder_id)

        await self._emit(
            ReminderUpdatedEvent(type="reminder.updated", reminder=record).model_dump(mode="json")
        )
        return record

    async def complete(
        self,
        reminder_id: str,
        *,
        status: ReminderStatus = "done",
    ) -> ReminderRecord:
        if status not in ("done", "dismissed"):
            raise ReminderValidationError(
                f"Completion status must be 'done' or 'dismissed', got {status!r}"
            )
        now_utc = self._current_utc()
        now_iso = _format_utc(now_utc)

        async with self._lock:
            existing = await self.get(reminder_id)
            if existing.recurrence is not None and existing.remind_at is not None:
                next_remind_at = advance_next_future_occurrence(
                    existing.remind_at,
                    existing.recurrence,
                    now_utc,
                )
                await self._db.connection.execute(
                    """
                    UPDATE reminders
                    SET status = 'open', remind_at = ?, snoozed_until = NULL,
                        last_fired_at = NULL, completed_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (next_remind_at, now_iso, reminder_id),
                )
            else:
                await self._db.connection.execute(
                    """
                    UPDATE reminders
                    SET status = ?, snoozed_until = NULL, completed_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, now_iso, now_iso, reminder_id),
                )
            await self._db.connection.commit()
            record = await self.get(reminder_id)

        await self._emit(
            ReminderUpdatedEvent(type="reminder.updated", reminder=record).model_dump(mode="json")
        )
        return record

    async def snooze(
        self,
        reminder_id: str,
        *,
        minutes: int | None = None,
        until: str | None = None,
    ) -> ReminderRecord:
        now_utc = self._current_utc()
        if until is not None:
            target = _parse_iso_utc(until, field_name="until")
            if target is None:
                raise ReminderValidationError("Snooze 'until' timestamp cannot be empty.")
        else:
            delta_minutes = 15 if minutes is None else minutes
            if delta_minutes < 1:
                raise ReminderValidationError("Snooze minutes must be at least 1.")
            target = now_utc + timedelta(minutes=delta_minutes)
        snooze_iso = _format_utc(target)
        now_iso = _format_utc(now_utc)

        async with self._lock:
            await self.get(reminder_id)
            await self._db.connection.execute(
                """
                UPDATE reminders
                SET status = 'open', snoozed_until = ?, last_fired_at = NULL,
                    completed_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (snooze_iso, now_iso, reminder_id),
            )
            await self._db.connection.commit()
            record = await self.get(reminder_id)

        await self._emit(
            ReminderUpdatedEvent(type="reminder.updated", reminder=record).model_dump(mode="json")
        )
        return record

    async def reopen(self, reminder_id: str) -> ReminderRecord:
        now_iso = _format_utc(self._current_utc())
        async with self._lock:
            await self.get(reminder_id)
            await self._db.connection.execute(
                """
                UPDATE reminders
                SET status = 'open', completed_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now_iso, reminder_id),
            )
            await self._db.connection.commit()
            record = await self.get(reminder_id)

        await self._emit(
            ReminderUpdatedEvent(type="reminder.updated", reminder=record).model_dump(mode="json")
        )
        return record

    async def delete(self, reminder_id: str) -> None:
        async with self._lock:
            await self.get(reminder_id)
            await self._db.connection.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
            await self._db.connection.commit()

        await self._emit(
            ReminderDeletedEvent(type="reminder.deleted", reminder_id=reminder_id).model_dump(
                mode="json"
            )
        )

    async def tick(self) -> list[ReminderRecord]:
        """Fire all newly-due reminders deterministically without an LLM."""
        now_utc = self._current_utc()
        now_iso = _format_utc(now_utc)
        fired: list[ReminderRecord] = []

        async with self._lock:
            cursor = await self._db.connection.execute(
                """
                SELECT * FROM reminders
                WHERE status = 'open'
                  AND COALESCE(snoozed_until, remind_at) IS NOT NULL
                  AND COALESCE(snoozed_until, remind_at) <= ?
                  AND (last_fired_at IS NULL OR last_fired_at < COALESCE(snoozed_until, remind_at))
                ORDER BY COALESCE(snoozed_until, remind_at) ASC
                """,
                (now_iso,),
            )
            rows = await cursor.fetchall()
            await cursor.close()

            for row in rows:
                rem_id = str(row["id"])
                await self._db.connection.execute(
                    "UPDATE reminders SET last_fired_at = ?, updated_at = ? WHERE id = ?",
                    (now_iso, now_iso, rem_id),
                )
                fired.append(await self.get(rem_id))
            if fired:
                await self._db.connection.commit()

        for record in fired:
            await self._emit(
                ReminderFiredEvent(type="reminder.fired", reminder=record).model_dump(mode="json")
            )
            if self._notify_due is not None:
                try:
                    await self._notify_due(record)
                except Exception:
                    logger.exception("Failed to send push notification for reminder %s", record.id)

        return fired
