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
    AlarmSyncItem,
    ReminderAlarmStopEvent,
    ReminderAlarmSyncEvent,
    ReminderAlertMode,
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
        alert_mode=str(row["alert_mode"] or "notification"),  # type: ignore[arg-type]
        escalate_every_minutes=int(row["escalate_every_minutes"] or 5),
        max_escalation_minutes=int(row["max_escalation_minutes"] or 60),
        escalation_started_at=(
            str(row["escalation_started_at"])
            if row["escalation_started_at"] is not None
            else None
        ),
        escalation_count=int(row["escalation_count"] or 0),
        source=str(row["source"]),  # type: ignore[arg-type]
        source_ref=str(row["source_ref"]) if row["source_ref"] is not None else None,
        context_signal_type=(
            str(row["context_signal_type"])
            if "context_signal_type" in set(row.keys()) and row["context_signal_type"] is not None
            else None
        ),
        context_signal_target=(
            str(row["context_signal_target"])
            if "context_signal_target" in set(row.keys())
            and row["context_signal_target"] is not None
            else None
        ),
        last_fired_at=str(row["last_fired_at"]) if row["last_fired_at"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        completed_at=str(row["completed_at"]) if row["completed_at"] is not None else None,
    )


def _validate_escalation_params(
    alert_mode: ReminderAlertMode,
    escalate_every_minutes: int,
    max_escalation_minutes: int,
    remind_at_present: bool,
) -> None:
    if alert_mode not in ("notification", "alarm"):
        raise ReminderValidationError(
            f"alert_mode must be 'notification' or 'alarm', got {alert_mode!r}"
        )
    if alert_mode == "alarm" and not remind_at_present:
        raise ReminderValidationError("Alarm reminders require a remind_at timestamp.")
    if escalate_every_minutes < 1 or escalate_every_minutes > 60:
        raise ReminderValidationError("escalate_every_minutes must be between 1 and 60.")
    if max_escalation_minutes < 5 or max_escalation_minutes > 240:
        raise ReminderValidationError("max_escalation_minutes must be between 5 and 240.")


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

    async def list_active_alarms(self) -> list[ReminderRecord]:
        """Return open Alarm Reminders currently inside their active escalation window."""
        now_utc = self._current_utc()
        cursor = await self._db.connection.execute(
            """
            SELECT * FROM reminders
            WHERE status = 'open'
              AND alert_mode = 'alarm'
              AND escalation_started_at IS NOT NULL
            ORDER BY escalation_started_at ASC
            """
        )
        rows = await cursor.fetchall()
        await cursor.close()
        active: list[ReminderRecord] = []
        for row in rows:
            record = _row_to_record(row)
            started_dt = _parse_iso_utc(record.escalation_started_at)
            if started_dt is None:
                continue
            if now_utc - started_dt < timedelta(minutes=record.max_escalation_minutes):
                active.append(record)
        return active

    async def list_scheduled_alarms(self) -> list[AlarmSyncItem]:
        """Return open scheduled Alarm Reminders for Android local AlarmManager sync."""
        cursor = await self._db.connection.execute(
            """
            SELECT * FROM reminders
            WHERE status = 'open'
              AND alert_mode = 'alarm'
              AND COALESCE(snoozed_until, remind_at) IS NOT NULL
            ORDER BY COALESCE(snoozed_until, remind_at) ASC
            """
        )
        rows = await cursor.fetchall()
        await cursor.close()
        items: list[AlarmSyncItem] = []
        for row in rows:
            rec = _row_to_record(row)
            if rec.effective_at is None:
                continue
            items.append(
                AlarmSyncItem(
                    id=rec.id,
                    title=rec.title,
                    notes=rec.notes,
                    effective_at=rec.effective_at,
                    escalate_every_minutes=rec.escalate_every_minutes,
                    max_escalation_minutes=rec.max_escalation_minutes,
                )
            )
        return items

    async def build_alarm_sync_payload(self) -> dict[str, Any]:
        alarms = await self.list_scheduled_alarms()
        return ReminderAlarmSyncEvent(type="reminder.alarm_sync", alarms=alarms).model_dump(
            mode="json"
        )

    async def _emit_alarm_sync(self) -> None:
        await self._emit(await self.build_alarm_sync_payload())

    async def _emit_alarm_stop(self, reminder_id: str) -> None:
        await self._emit(
            ReminderAlarmStopEvent(type="reminder.alarm_stop", reminder_id=reminder_id).model_dump(
                mode="json"
            )
        )

    async def _emit_alarm_stop_and_sync(self, reminder_id: str) -> None:
        await self._emit_alarm_stop(reminder_id)
        await self._emit_alarm_sync()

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
        alert_mode: ReminderAlertMode = "notification",
        escalate_every_minutes: int = 5,
        max_escalation_minutes: int = 60,
        context_signal_type: str | None = None,
        context_signal_target: str | None = None,
        source: ReminderSource = "user",
        source_ref: str | None = None,
    ) -> ReminderRecord:
        cleaned_title = title.strip()
        if not cleaned_title:
            raise ReminderValidationError("Reminder title cannot be empty.")
        parsed_remind_at = _parse_iso_utc(remind_at, field_name="remind_at")
        if recurrence is not None and parsed_remind_at is None:
            raise ReminderValidationError("Recurring reminders require a remind_at timestamp.")
        _validate_escalation_params(
            alert_mode,
            escalate_every_minutes,
            max_escalation_minutes,
            remind_at_present=parsed_remind_at is not None,
        )
        effective_priority: ReminderPriority = "urgent" if alert_mode == "alarm" else priority
        remind_iso = _format_utc(parsed_remind_at) if parsed_remind_at is not None else None
        now_iso = _format_utc(self._current_utc())
        reminder_id = f"rem_{uuid4().hex[:12]}"
        cleaned_ref = source_ref.strip() if source_ref and source_ref.strip() else None
        cleaned_sig_type = (
            context_signal_type.strip()
            if context_signal_type and context_signal_type.strip()
            else None
        )
        cleaned_sig_target = (
            context_signal_target.strip()
            if context_signal_target and context_signal_target.strip()
            else None
        )

        async with self._lock:
            await self._db.connection.execute(
                """
                INSERT INTO reminders (
                    id, title, notes, status, remind_at, snoozed_until, recurrence,
                    priority, alert_mode, escalate_every_minutes, max_escalation_minutes,
                    escalation_started_at, escalation_count,
                    source, source_ref, context_signal_type, context_signal_target,
                    last_fired_at, created_at, updated_at, completed_at
                ) VALUES (
                    ?, ?, ?, 'open', ?, NULL, ?, ?, ?, ?, ?, NULL, 0, ?, ?, ?, ?, NULL, ?, ?, NULL
                )
                """,
                (
                    reminder_id,
                    cleaned_title,
                    notes.strip(),
                    remind_iso,
                    recurrence,
                    effective_priority,
                    alert_mode,
                    escalate_every_minutes,
                    max_escalation_minutes,
                    source,
                    cleaned_ref,
                    cleaned_sig_type,
                    cleaned_sig_target,
                    now_iso,
                    now_iso,
                ),
            )
            await self._db.connection.commit()
            record = await self.get(reminder_id)

        await self._emit(
            ReminderUpdatedEvent(type="reminder.updated", reminder=record).model_dump(mode="json")
        )
        if record.alert_mode == "alarm":
            await self._emit_alarm_sync()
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
        alert_mode: ReminderAlertMode = "notification",
        escalate_every_minutes: int = 5,
        max_escalation_minutes: int = 60,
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
        _validate_escalation_params(
            alert_mode,
            escalate_every_minutes,
            max_escalation_minutes,
            remind_at_present=parsed_remind_at is not None,
        )
        effective_priority: ReminderPriority = "urgent" if alert_mode == "alarm" else priority
        remind_iso = _format_utc(parsed_remind_at) if parsed_remind_at is not None else None
        now_iso = _format_utc(self._current_utc())
        was_alarm = False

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
                        priority, alert_mode, escalate_every_minutes, max_escalation_minutes,
                        escalation_started_at, escalation_count,
                        source, source_ref, last_fired_at,
                        created_at, updated_at, completed_at
                    ) VALUES (
                        ?, ?, ?, 'open', ?, NULL, ?, ?, ?, ?, ?, NULL, 0,
                        'routine', ?, NULL, ?, ?, NULL
                    )
                    """,
                    (
                        reminder_id,
                        cleaned_title,
                        notes.strip(),
                        remind_iso,
                        recurrence,
                        effective_priority,
                        alert_mode,
                        escalate_every_minutes,
                        max_escalation_minutes,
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
                was_alarm = str(existing["alert_mode"]) == "alarm"
                old_remind = (
                    str(existing["remind_at"]) if existing["remind_at"] is not None else None
                )
                reset_fired = old_remind != remind_iso
                last_fired = None if reset_fired else existing["last_fired_at"]
                snoozed = None if reset_fired else existing["snoozed_until"]
                esc_started = None if reset_fired else existing["escalation_started_at"]
                esc_count = 0 if reset_fired else int(existing["escalation_count"] or 0)
                await self._db.connection.execute(
                    """
                    UPDATE reminders
                    SET title = ?, notes = ?, remind_at = ?, snoozed_until = ?,
                        recurrence = ?, priority = ?, alert_mode = ?,
                        escalate_every_minutes = ?, max_escalation_minutes = ?,
                        escalation_started_at = ?, escalation_count = ?,
                        last_fired_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        cleaned_title,
                        notes.strip(),
                        remind_iso,
                        snoozed,
                        recurrence,
                        effective_priority,
                        alert_mode,
                        escalate_every_minutes,
                        max_escalation_minutes,
                        esc_started,
                        esc_count,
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
        if was_alarm and record.alert_mode != "alarm":
            await self._emit_alarm_stop(record.id)
        if was_alarm or record.alert_mode == "alarm":
            await self._emit_alarm_sync()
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
        alert_mode: ReminderAlertMode | None = None,
        escalate_every_minutes: int | None = None,
        max_escalation_minutes: int | None = None,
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

            new_alert_mode: ReminderAlertMode = (
                existing.alert_mode if alert_mode is None else alert_mode
            )
            new_escalate_every = (
                existing.escalate_every_minutes
                if escalate_every_minutes is None
                else escalate_every_minutes
            )
            new_max_escalation = (
                existing.max_escalation_minutes
                if max_escalation_minutes is None
                else max_escalation_minutes
            )
            _validate_escalation_params(
                new_alert_mode,
                new_escalate_every,
                new_max_escalation,
                remind_at_present=new_remind_at is not None,
            )

            new_priority: ReminderPriority = (
                "urgent"
                if new_alert_mode == "alarm"
                else (existing.priority if priority is None else priority)
            )
            schedule_changed = new_remind_at != existing.remind_at
            new_snoozed = None if schedule_changed else existing.snoozed_until
            new_last_fired = None if schedule_changed else existing.last_fired_at
            reset_escalation = schedule_changed or new_alert_mode != "alarm"
            new_esc_started = None if reset_escalation else existing.escalation_started_at
            new_esc_count = 0 if reset_escalation else existing.escalation_count
            now_iso = _format_utc(self._current_utc())

            await self._db.connection.execute(
                """
                UPDATE reminders
                SET title = ?, notes = ?, remind_at = ?, snoozed_until = ?,
                    recurrence = ?, priority = ?, alert_mode = ?,
                    escalate_every_minutes = ?, max_escalation_minutes = ?,
                    escalation_started_at = ?, escalation_count = ?,
                    last_fired_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    new_title,
                    new_notes,
                    new_remind_at,
                    new_snoozed,
                    new_recurrence,
                    new_priority,
                    new_alert_mode,
                    new_escalate_every,
                    new_max_escalation,
                    new_esc_started,
                    new_esc_count,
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
        if existing.alert_mode == "alarm" and (
            record.alert_mode != "alarm" or schedule_changed
        ):
            await self._emit_alarm_stop(record.id)
        if existing.alert_mode == "alarm" or record.alert_mode == "alarm":
            await self._emit_alarm_sync()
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
                        last_fired_at = NULL, escalation_started_at = NULL,
                        escalation_count = 0, completed_at = NULL, updated_at = ?
                    WHERE id = ?
                    """,
                    (next_remind_at, now_iso, reminder_id),
                )
            else:
                await self._db.connection.execute(
                    """
                    UPDATE reminders
                    SET status = ?, snoozed_until = NULL, escalation_started_at = NULL,
                        escalation_count = 0, completed_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, now_iso, now_iso, reminder_id),
                )
            await self._db.connection.commit()
            record = await self.get(reminder_id)

        await self._emit(
            ReminderUpdatedEvent(type="reminder.updated", reminder=record).model_dump(mode="json")
        )
        if existing.alert_mode == "alarm":
            await self._emit_alarm_stop_and_sync(record.id)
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
            existing = await self.get(reminder_id)
            await self._db.connection.execute(
                """
                UPDATE reminders
                SET status = 'open', snoozed_until = ?, last_fired_at = NULL,
                    escalation_started_at = NULL, escalation_count = 0,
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
        if existing.alert_mode == "alarm":
            await self._emit_alarm_stop_and_sync(record.id)
        return record

    async def reopen(self, reminder_id: str) -> ReminderRecord:
        now_iso = _format_utc(self._current_utc())
        async with self._lock:
            await self.get(reminder_id)
            await self._db.connection.execute(
                """
                UPDATE reminders
                SET status = 'open', escalation_started_at = NULL,
                    escalation_count = 0, completed_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now_iso, reminder_id),
            )
            await self._db.connection.commit()
            record = await self.get(reminder_id)

        await self._emit(
            ReminderUpdatedEvent(type="reminder.updated", reminder=record).model_dump(mode="json")
        )
        if record.alert_mode == "alarm":
            await self._emit_alarm_sync()
        return record

    async def delete(self, reminder_id: str) -> None:
        async with self._lock:
            existing = await self.get(reminder_id)
            await self._db.connection.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
            await self._db.connection.commit()

        await self._emit(
            ReminderDeletedEvent(type="reminder.deleted", reminder_id=reminder_id).model_dump(
                mode="json"
            )
        )
        if existing.alert_mode == "alarm":
            await self._emit_alarm_stop_and_sync(reminder_id)

    async def tick(self) -> list[ReminderRecord]:
        """Fire all newly-due reminders and due Alarm Reminder escalations deterministically."""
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
                ORDER BY COALESCE(snoozed_until, remind_at) ASC
                """,
                (now_iso,),
            )
            rows = await cursor.fetchall()
            await cursor.close()

            for row in rows:
                record = _row_to_record(row)
                effective_at = record.effective_at
                if effective_at is None:
                    continue
                first_fire = record.last_fired_at is None or record.last_fired_at < effective_at
                if first_fire:
                    if record.alert_mode == "alarm":
                        await self._db.connection.execute(
                            """
                            UPDATE reminders
                            SET last_fired_at = ?, escalation_started_at = ?,
                                escalation_count = 1, updated_at = ?
                            WHERE id = ?
                            """,
                            (now_iso, now_iso, now_iso, record.id),
                        )
                    else:
                        await self._db.connection.execute(
                            "UPDATE reminders SET last_fired_at = ?, updated_at = ? WHERE id = ?",
                            (now_iso, now_iso, record.id),
                        )
                    fired.append(await self.get(record.id))
                elif record.alert_mode == "alarm" and record.escalation_started_at is not None:
                    started_dt = _parse_iso_utc(record.escalation_started_at)
                    last_dt = _parse_iso_utc(record.last_fired_at)
                    if started_dt is None or last_dt is None:
                        continue
                    elapsed_total = now_utc - started_dt
                    elapsed_since_last = now_utc - last_dt
                    if elapsed_total < timedelta(
                        minutes=record.max_escalation_minutes
                    ) and elapsed_since_last >= timedelta(minutes=record.escalate_every_minutes):
                        await self._db.connection.execute(
                            """
                            UPDATE reminders
                            SET last_fired_at = ?, escalation_count = escalation_count + 1,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (now_iso, now_iso, record.id),
                        )
                        fired.append(await self.get(record.id))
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

    async def on_context_signal(
        self,
        *,
        signal_type: str,
        target: str = "",
    ) -> list[ReminderRecord]:
        """Deterministically fire open Reminders waiting on a matching Context Signal."""
        now_iso = _format_utc(self._current_utc())
        cleaned_type = signal_type.strip()
        cleaned_target = target.strip()
        fired: list[ReminderRecord] = []

        async with self._lock:
            cursor = await self._db.connection.execute(
                """
                SELECT * FROM reminders
                WHERE status = 'open'
                  AND last_fired_at IS NULL
                  AND context_signal_type = ?
                  AND LOWER(COALESCE(context_signal_target, '')) = LOWER(?)
                ORDER BY created_at ASC
                """,
                (cleaned_type, cleaned_target),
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
                    logger.exception("Failed to notify for context reminder %s", record.id)
        return fired
