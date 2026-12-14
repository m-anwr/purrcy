"""Serialized interactive Turn orchestration, Timeline persistence, and REST pagination."""

from __future__ import annotations

import asyncio
import contextlib
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import uuid4

from fastapi import WebSocket

from purrcy.contracts import (
    MascotState,
    SessionSnapshotEvent,
    StatusUpdateEvent,
    TimelineMessageEvent,
    TimelineMessageItem,
    TimelineResponse,
    TokenDeltaEvent,
    TurnErrorEvent,
)
from purrcy.db import Database
from purrcy.deps import LLMRouter

if TYPE_CHECKING:
    from purrcy.ws import ConnectionManager

_SYSTEM_PROMPT = (
    "You are Purrcy, a calm, warm, and capable personal companion AI running on the user's "
    "Linux workstation. Respond clearly and concisely in markdown."
)
_RECENT_HISTORY_LIMIT = 24


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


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
        role=item.role,
        content=item.content,
        created_at=item.created_at,
        client_msg_id=item.client_msg_id,
    )


class TurnOrchestrator:
    """Executes serialized interactive Turns, persists Timeline messages, and broadcasts frames."""

    def __init__(
        self,
        db: Database,
        llm_router: LLMRouter,
        ws_manager: ConnectionManager,
    ) -> None:
        self._db = db
        self._llm_router = llm_router
        self._ws_manager = ws_manager
        self._admission_lock = asyncio.Lock()

        self._active_turn_id: str | None = None
        self._mascot_state: MascotState | None = None
        self._stage_text: str | None = None
        self._started_at: str | None = None
        self._buffered_text: str = ""
        self._active_task: asyncio.Task[None] | None = None

    async def latest_seq(self) -> int:
        cursor = await self._db.connection.execute(
            "SELECT COALESCE(MAX(seq), 0) AS latest_seq FROM timeline_messages"
        )
        row = await cursor.fetchone()
        await cursor.close()
        return 0 if row is None else int(row["latest_seq"])

    async def build_snapshot(self) -> SessionSnapshotEvent:
        latest = await self.latest_seq()
        if self._active_turn_id is None:
            return SessionSnapshotEvent(type="session.snapshot", latest_seq=latest)
        return SessionSnapshotEvent(
            type="session.snapshot",
            latest_seq=latest,
            turn_id=self._active_turn_id,
            mascot_state=self._mascot_state,
            stage_text=self._stage_text,
            buffered_text=self._buffered_text,
            pending_approval=None,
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
            cursor = await self._db.connection.execute(
                """
                SELECT seq, message_id, turn_id, role, content, client_msg_id, created_at
                FROM timeline_messages
                WHERE seq > ?
                ORDER BY seq ASC
                LIMIT ?
                """,
                (after_seq, fetch_limit),
            )
            rows = list(await cursor.fetchall())
            await cursor.close()
            has_more = len(rows) > limit
            sliced = rows[:limit]
        elif before_seq is not None:
            cursor = await self._db.connection.execute(
                """
                SELECT seq, message_id, turn_id, role, content, client_msg_id, created_at
                FROM timeline_messages
                WHERE seq < ?
                ORDER BY seq DESC
                LIMIT ?
                """,
                (before_seq, fetch_limit),
            )
            rows = list(await cursor.fetchall())
            await cursor.close()
            has_more = len(rows) > limit
            sliced = list(reversed(rows[:limit]))
        else:
            cursor = await self._db.connection.execute(
                """
                SELECT seq, message_id, turn_id, role, content, client_msg_id, created_at
                FROM timeline_messages
                ORDER BY seq DESC
                LIMIT ?
                """,
                (fetch_limit,),
            )
            rows = list(await cursor.fetchall())
            await cursor.close()
            has_more = len(rows) > limit
            sliced = list(reversed(rows[:limit]))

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

            if self._active_turn_id is not None:
                busy = TurnErrorEvent(
                    type="turn.error",
                    turn_id=self._active_turn_id,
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

            self._active_turn_id = turn_id
            self._mascot_state = MascotState.THINKING
            self._stage_text = "Thinking..."
            self._started_at = started_at
            self._buffered_text = ""

            await self._ws_manager.broadcast_json(
                _item_to_ws_event(user_item).model_dump(mode="json")
            )
            status_ev = StatusUpdateEvent(
                type="status.update",
                turn_id=turn_id,
                mascot_state=MascotState.THINKING,
                stage_text="Thinking...",
                started_at=started_at,
            )
            await self._ws_manager.broadcast_json(status_ev.model_dump(mode="json"))

            self._active_task = asyncio.create_task(
                self._run_turn(turn_id=turn_id, started_monotonic=started_monotonic)
            )

    async def cancel_turn(self, turn_id: str) -> bool:
        if (
            self._active_turn_id == turn_id
            and self._active_task is not None
            and not self._active_task.done()
        ):
            self._active_task.cancel()
            return True
        return False

    async def shutdown(self) -> None:
        task = self._active_task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _run_turn(self, *, turn_id: str, started_monotonic: float) -> None:
        try:
            messages = await self._build_prompt_messages()
            async for delta in self._llm_router.stream_complete("chat", messages):
                if not delta:
                    continue
                self._buffered_text += delta
                delta_ev = TokenDeltaEvent(
                    type="token.delta",
                    turn_id=turn_id,
                    delta=delta,
                )
                await self._ws_manager.broadcast_json(delta_ev.model_dump(mode="json"))

            completed_at = _utc_now_iso()
            latency_ms = int((time.monotonic() - started_monotonic) * 1000)
            assistant_content = self._buffered_text

            assistant_item = await self._insert_message(
                turn_id=turn_id,
                role="assistant",
                content=assistant_content,
                client_msg_id=None,
                created_at=completed_at,
            )
            await self._db.connection.execute(
                """
                UPDATE turns
                SET status = 'completed', completed_at = ?, latency_ms = ?
                WHERE turn_id = ?
                """,
                (completed_at, latency_ms, turn_id),
            )
            await self._db.connection.commit()

            self._clear_active_state(turn_id)
            await self._ws_manager.broadcast_json(
                _item_to_ws_event(assistant_item).model_dump(mode="json")
            )
        except asyncio.CancelledError:
            completed_at = _utc_now_iso()
            latency_ms = int((time.monotonic() - started_monotonic) * 1000)
            with contextlib.suppress(Exception):
                await self._db.connection.execute(
                    """
                    UPDATE turns
                    SET status = 'cancelled', completed_at = ?, latency_ms = ?
                    WHERE turn_id = ?
                    """,
                    (completed_at, latency_ms, turn_id),
                )
                await self._db.connection.commit()
            self._clear_active_state(turn_id)
            cancel_ev = TurnErrorEvent(
                type="turn.error",
                turn_id=turn_id,
                code="turn_cancelled",
                message="Turn cancelled.",
                retryable=False,
            )
            with contextlib.suppress(Exception):
                await self._ws_manager.broadcast_json(cancel_ev.model_dump(mode="json"))
        except Exception as exc:
            completed_at = _utc_now_iso()
            latency_ms = int((time.monotonic() - started_monotonic) * 1000)
            error_message = str(exc) or "LLM request failed."
            with contextlib.suppress(Exception):
                await self._db.connection.execute(
                    """
                    UPDATE turns
                    SET status = 'error', completed_at = ?, latency_ms = ?,
                        error_code = 'llm_error', error_message = ?
                    WHERE turn_id = ?
                    """,
                    (completed_at, latency_ms, error_message, turn_id),
                )
                await self._db.connection.commit()
            self._clear_active_state(turn_id)
            err_ev = TurnErrorEvent(
                type="turn.error",
                turn_id=turn_id,
                code="llm_error",
                message=error_message,
                retryable=True,
            )
            with contextlib.suppress(Exception):
                await self._ws_manager.broadcast_json(err_ev.model_dump(mode="json"))

    def _clear_active_state(self, turn_id: str) -> None:
        if self._active_turn_id == turn_id:
            self._active_turn_id = None
            self._mascot_state = None
            self._stage_text = None
            self._started_at = None
            self._buffered_text = ""
            self._active_task = None

    async def _build_prompt_messages(self) -> list[dict[str, Any]]:
        cursor = await self._db.connection.execute(
            """
            SELECT role, content
            FROM timeline_messages
            ORDER BY seq DESC
            LIMIT ?
            """,
            (_RECENT_HISTORY_LIMIT,),
        )
        rows = list(await cursor.fetchall())
        await cursor.close()
        history = [{"role": str(r["role"]), "content": str(r["content"])} for r in reversed(rows)]
        return [{"role": "system", "content": _SYSTEM_PROMPT}, *history]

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
