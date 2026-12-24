"""Host-owned sandboxed Mini-App storage, versioning, and scoped JSON state (ADR-0018)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

from aiosqlite import Row

from purrcy.contracts import (
    MiniAppDeletedEvent,
    MiniAppListResponse,
    MiniAppRecord,
    MiniAppSummary,
    MiniAppUpdatedEvent,
)
from purrcy.db import Database

logger = logging.getLogger(__name__)

MAX_HTML_BYTES = 256 * 1024
MAX_STATE_BYTES = 128 * 1024


class MiniAppNotFoundError(LookupError):
    """Raised when a Mini-App ID does not exist."""


class MiniAppValidationError(ValueError):
    """Raised when Mini-App input violates size or schema rules."""


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _validate_html(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned:
        raise MiniAppValidationError("Mini-App HTML cannot be empty.")
    if len(cleaned.encode("utf-8")) > MAX_HTML_BYTES:
        raise MiniAppValidationError(
            f"Mini-App HTML exceeds maximum size of {MAX_HTML_BYTES // 1024} KB."
        )
    return cleaned


def _serialize_state(state: Any) -> str:
    try:
        encoded = json.dumps(state if state is not None else {}, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise MiniAppValidationError(f"Mini-App state must be JSON-serializable: {exc}") from exc
    if len(encoded.encode("utf-8")) > MAX_STATE_BYTES:
        raise MiniAppValidationError(
            f"Mini-App state exceeds maximum size of {MAX_STATE_BYTES // 1024} KB."
        )
    return encoded


def _parse_state(raw: str | None) -> Any:
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def _deep_merge(base: Any, patch: Any) -> Any:
    if isinstance(base, dict) and isinstance(patch, dict):
        merged: dict[str, Any] = dict(cast(dict[str, Any], base))
        for key, value in cast(dict[str, Any], patch).items():
            if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
                merged[key] = _deep_merge(merged[key], value)
            else:
                merged[key] = value
        return merged
    return patch


def _row_to_summary(row: Row) -> MiniAppSummary:
    return MiniAppSummary(
        id=str(row["id"]),
        title=str(row["title"]),
        description=str(row["description"] or ""),
        icon=str(row["icon"] or "sparkles"),
        pinned=bool(row["pinned"]),
        version=int(row["version"]),
        has_previous_version=row["previous_html"] is not None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_record(row: Row) -> MiniAppRecord:
    summary = _row_to_summary(row)
    return MiniAppRecord(
        **summary.model_dump(),
        html=str(row["html"]),
        state=_parse_state(str(row["state_json"]) if row["state_json"] is not None else "{}"),
    )


class MiniAppService:
    """Owns SQLite persistence and live WS sync for sandboxed Mini-Apps."""

    def __init__(
        self,
        db: Database,
        *,
        broadcast: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self._db = db
        self._broadcast = broadcast
        self._lock = asyncio.Lock()

    async def _emit(self, payload: dict[str, Any]) -> None:
        if self._broadcast is None:
            return
        try:
            await self._broadcast(payload)
        except Exception:
            logger.exception("Failed to broadcast mini_app event")

    async def list_all(self) -> MiniAppListResponse:
        cursor = await self._db.connection.execute(
            """
            SELECT id, title, description, icon, previous_html, pinned, version,
                   created_at, updated_at
            FROM mini_apps
            ORDER BY pinned DESC, updated_at DESC
            """
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return MiniAppListResponse(apps=[_row_to_summary(row) for row in rows])

    async def get(self, app_id: str) -> MiniAppRecord:
        cursor = await self._db.connection.execute(
            "SELECT * FROM mini_apps WHERE id = ?",
            (app_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            raise MiniAppNotFoundError(f"Mini-App not found: {app_id}")
        return _row_to_record(row)

    async def create(
        self,
        *,
        title: str,
        html: str,
        description: str = "",
        icon: str = "sparkles",
        state: Any = None,
        pinned: bool = False,
    ) -> MiniAppRecord:
        cleaned_title = title.strip()
        if not cleaned_title:
            raise MiniAppValidationError("Mini-App title cannot be empty.")
        cleaned_html = _validate_html(html)
        state_json = _serialize_state(state if state is not None else {})
        now_iso = _utc_now_iso()
        app_id = f"app_{uuid4().hex[:12]}"
        cleaned_icon = icon.strip() or "sparkles"

        async with self._lock:
            await self._db.connection.execute(
                """
                INSERT INTO mini_apps (
                    id, title, description, icon, html, previous_html,
                    state_json, pinned, version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, 1, ?, ?)
                """,
                (
                    app_id,
                    cleaned_title,
                    description.strip(),
                    cleaned_icon,
                    cleaned_html,
                    state_json,
                    1 if pinned else 0,
                    now_iso,
                    now_iso,
                ),
            )
            await self._db.connection.commit()
            record = await self.get(app_id)

        summary = MiniAppSummary(**record.model_dump(exclude={"html", "state"}))
        await self._emit(
            MiniAppUpdatedEvent(
                type="mini_app.updated",
                mini_app=summary,
                state_changed=True,
                code_changed=True,
            ).model_dump(mode="json")
        )
        return record

    async def update(
        self,
        app_id: str,
        *,
        title: str | None = None,
        description: str | None = None,
        icon: str | None = None,
        html: str | None = None,
        pinned: bool | None = None,
    ) -> MiniAppRecord:
        now_iso = _utc_now_iso()
        code_changed = False

        async with self._lock:
            existing = await self.get(app_id)
            new_title = existing.title if title is None else title.strip()
            if not new_title:
                raise MiniAppValidationError("Mini-App title cannot be empty.")
            new_desc = existing.description if description is None else description.strip()
            new_icon = existing.icon if icon is None else (icon.strip() or "sparkles")
            new_pinned = existing.pinned if pinned is None else bool(pinned)

            new_html = existing.html
            new_version = existing.version
            if html is not None:
                validated = _validate_html(html)
                if validated != existing.html:
                    code_changed = True
                    new_html = validated
                    new_version = existing.version + 1

            if code_changed:
                await self._db.connection.execute(
                    """
                    UPDATE mini_apps
                    SET title = ?, description = ?, icon = ?, html = ?,
                        previous_html = ?, pinned = ?, version = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_title,
                        new_desc,
                        new_icon,
                        new_html,
                        existing.html,
                        1 if new_pinned else 0,
                        new_version,
                        now_iso,
                        app_id,
                    ),
                )
            else:
                await self._db.connection.execute(
                    """
                    UPDATE mini_apps
                    SET title = ?, description = ?, icon = ?, pinned = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_title,
                        new_desc,
                        new_icon,
                        1 if new_pinned else 0,
                        now_iso,
                        app_id,
                    ),
                )
            await self._db.connection.commit()
            record = await self.get(app_id)

        summary = MiniAppSummary(**record.model_dump(exclude={"html", "state"}))
        await self._emit(
            MiniAppUpdatedEvent(
                type="mini_app.updated",
                mini_app=summary,
                state_changed=False,
                code_changed=code_changed,
            ).model_dump(mode="json")
        )
        return record

    async def set_state(self, app_id: str, state: Any) -> MiniAppRecord:
        state_json = _serialize_state(state)
        now_iso = _utc_now_iso()
        async with self._lock:
            await self.get(app_id)
            await self._db.connection.execute(
                "UPDATE mini_apps SET state_json = ?, updated_at = ? WHERE id = ?",
                (state_json, now_iso, app_id),
            )
            await self._db.connection.commit()
            record = await self.get(app_id)

        summary = MiniAppSummary(**record.model_dump(exclude={"html", "state"}))
        await self._emit(
            MiniAppUpdatedEvent(
                type="mini_app.updated",
                mini_app=summary,
                state_changed=True,
                code_changed=False,
            ).model_dump(mode="json")
        )
        return record

    async def patch_state(
        self,
        app_id: str,
        *,
        patch: Any = None,
        replace_state: Any = None,
    ) -> MiniAppRecord:
        now_iso = _utc_now_iso()
        async with self._lock:
            existing = await self.get(app_id)
            next_state = (
                replace_state if replace_state is not None else _deep_merge(existing.state, patch)
            )
            state_json = _serialize_state(next_state)
            await self._db.connection.execute(
                "UPDATE mini_apps SET state_json = ?, updated_at = ? WHERE id = ?",
                (state_json, now_iso, app_id),
            )
            await self._db.connection.commit()
            record = await self.get(app_id)

        summary = MiniAppSummary(**record.model_dump(exclude={"html", "state"}))
        await self._emit(
            MiniAppUpdatedEvent(
                type="mini_app.updated",
                mini_app=summary,
                state_changed=True,
                code_changed=False,
            ).model_dump(mode="json")
        )
        return record

    async def undo(self, app_id: str) -> MiniAppRecord:
        now_iso = _utc_now_iso()
        async with self._lock:
            cursor = await self._db.connection.execute(
                "SELECT previous_html, version FROM mini_apps WHERE id = ?",
                (app_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            if row is None:
                raise MiniAppNotFoundError(f"Mini-App not found: {app_id}")
            prev_html = row["previous_html"]
            if prev_html is None:
                raise MiniAppValidationError("No previous version is available to undo.")
            next_version = int(row["version"]) + 1
            await self._db.connection.execute(
                """
                UPDATE mini_apps
                SET html = ?, previous_html = NULL, version = ?, updated_at = ?
                WHERE id = ?
                """,
                (str(prev_html), next_version, now_iso, app_id),
            )
            await self._db.connection.commit()
            record = await self.get(app_id)

        summary = MiniAppSummary(**record.model_dump(exclude={"html", "state"}))
        await self._emit(
            MiniAppUpdatedEvent(
                type="mini_app.updated",
                mini_app=summary,
                state_changed=False,
                code_changed=True,
            ).model_dump(mode="json")
        )
        return record

    async def delete(self, app_id: str) -> None:
        async with self._lock:
            await self.get(app_id)
            await self._db.connection.execute("DELETE FROM mini_apps WHERE id = ?", (app_id,))
            await self._db.connection.commit()

        await self._emit(
            MiniAppDeletedEvent(type="mini_app.deleted", mini_app_id=app_id).model_dump(mode="json")
        )
