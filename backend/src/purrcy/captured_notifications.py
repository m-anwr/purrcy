"""Captured Notifications storage, retention pruning, querying, and untrusted wrapping."""

from __future__ import annotations

import re
import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import aiosqlite

from purrcy.contracts import (
    CapturedNotificationIngestItem,
    CapturedNotificationIngestResponse,
)
from purrcy.db import Database

CAPTURED_NOTIFICATION_MAX_TEXT_BYTES = 2048
CAPTURED_NOTIFICATION_MAX_TITLE_BYTES = 1024
CAPTURED_NOTIFICATION_TTL_DAYS = 7
CAPTURED_NOTIFICATION_MAX_ROWS_PER_DEVICE = 1000
CAPTURED_NOTIFICATION_DEFAULT_LIMIT = 20
CAPTURED_NOTIFICATION_MAX_LIMIT = 100

_UNTRUSTED_EXT_CLOSE_RE = re.compile(r"(?i)</\s*untrusted_external_content[^>]*>")
_UNTRUSTED_EXT_OPEN_RE = re.compile(r"(?i)<\s*untrusted_external_content\b")
_UNTRUSTED_WEB_CLOSE_RE = re.compile(r"(?i)</\s*untrusted_web_content[^>]*>")
_UNTRUSTED_WEB_OPEN_RE = re.compile(r"(?i)<\s*untrusted_web_content\b")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")


@dataclass(frozen=True, slots=True)
class CapturedNotificationRecord:
    id: str
    device_id: str
    package_name: str
    app_label: str
    title: str
    text: str
    posted_at: str
    notification_key: str
    ingested_at: str
    can_reply: bool = False


def parse_utc_iso(raw: str) -> datetime | None:
    """Parse an ISO-8601 timestamp into a timezone-aware UTC datetime, or None if invalid."""
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def normalize_utc_iso(raw: str) -> str:
    """Parse an ISO-8601 timestamp and normalize it to monotonic UTC microsecond ISO-8601."""
    utc_dt = parse_utc_iso(raw)
    if utc_dt is None:
        raise ValueError(f"Invalid ISO-8601 timestamp: {raw!r}")
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def format_captured_notifications(records: Sequence[CapturedNotificationRecord]) -> str:
    """Render Captured Notifications with Host-owned id and [replyable] tag for LLM context."""
    lines: list[str] = []
    for rec in records:
        label = rec.app_label or rec.package_name
        reply_tag = " [replyable]" if rec.can_reply else ""
        header = f"[id={rec.id}] [{rec.posted_at}] {label} ({rec.package_name}){reply_tag}"
        if rec.title:
            header = f"{header} — {rec.title}"
        if rec.text:
            lines.append(f"{header}\n{rec.text}")
        else:
            lines.append(header)
    return "\n\n".join(lines)


def truncate_utf8(text: str, max_bytes: int = CAPTURED_NOTIFICATION_MAX_TEXT_BYTES) -> str:
    """Truncate text so its UTF-8 encoding fits in ``max_bytes`` without splitting codepoints."""
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def sanitize_untrusted_external_text(text: str) -> str:
    """Strip control/zero-width chars and neutralize embedded untrusted delimiter tags."""
    cleaned = _CONTROL_CHARS_RE.sub("", text)
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
    cleaned = _UNTRUSTED_EXT_CLOSE_RE.sub("&lt;/untrusted_external_content&gt;", cleaned)
    cleaned = _UNTRUSTED_EXT_OPEN_RE.sub("&lt;untrusted_external_content", cleaned)
    cleaned = _UNTRUSTED_WEB_CLOSE_RE.sub("&lt;/untrusted_web_content&gt;", cleaned)
    cleaned = _UNTRUSTED_WEB_OPEN_RE.sub("&lt;untrusted_web_content", cleaned)
    return cleaned


def wrap_untrusted_external_content(
    text: str,
    *,
    source: str = "android_captured_notifications",
    nonce: str | None = None,
) -> str:
    """Wrap untrusted external content in a nonce-labeled delimiter the source cannot forge."""
    token = nonce or secrets.token_hex(8)
    safe_source = (
        sanitize_untrusted_external_text(source)
        .replace('"', "")
        .replace("<", "")
        .replace(">", "")
        .strip()
        or "external"
    )
    safe_body = sanitize_untrusted_external_text(text)
    return (
        f'<untrusted_external_content id="{token}" source="{safe_source}">\n'
        f"{safe_body}\n"
        f"</untrusted_external_content>"
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _ttl_cutoff_iso(now: datetime | None = None) -> str:
    now_dt = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    return (now_dt - timedelta(days=CAPTURED_NOTIFICATION_TTL_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )


class CapturedNotificationStore:
    """Bounded SQLite store for Captured Notifications ingested from paired Android devices."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def ingest_batch(
        self,
        device_id: str,
        items: Sequence[CapturedNotificationIngestItem],
        *,
        now: datetime | None = None,
    ) -> CapturedNotificationIngestResponse:
        response, _ = await self.ingest_batch_with_accepted(device_id, items, now=now)
        return response

    async def ingest_batch_with_accepted(
        self,
        device_id: str,
        items: Sequence[CapturedNotificationIngestItem],
        *,
        now: datetime | None = None,
    ) -> tuple[CapturedNotificationIngestResponse, list[CapturedNotificationRecord]]:
        now_dt = now.astimezone(UTC) if now is not None else datetime.now(UTC)
        ingested_at = now_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

        # Validate and normalize all items before touching SQLite so an invalid item
        # never leaves uncommitted partial writes on the shared connection.
        prepared_rows = [
            (
                uuid.uuid4().hex,
                device_id,
                item.package_name.strip(),
                item.app_label.strip(),
                truncate_utf8(item.title, CAPTURED_NOTIFICATION_MAX_TITLE_BYTES),
                truncate_utf8(item.text, CAPTURED_NOTIFICATION_MAX_TEXT_BYTES),
                normalize_utc_iso(item.posted_at),
                item.notification_key.strip(),
                ingested_at,
                1 if item.can_reply else 0,
            )
            for item in items
        ]

        accepted = 0
        deduplicated = 0
        accepted_records: list[CapturedNotificationRecord] = []

        for row_params in prepared_rows:
            cursor = await self._db.connection.execute(
                """
                INSERT OR IGNORE INTO captured_notifications (
                    id, device_id, package_name, app_label, title, text,
                    posted_at, notification_key, ingested_at, can_reply
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row_params,
            )
            if cursor.rowcount == 1:
                accepted += 1
                accepted_records.append(
                    CapturedNotificationRecord(
                        id=row_params[0],
                        device_id=row_params[1],
                        package_name=row_params[2],
                        app_label=row_params[3],
                        title=row_params[4],
                        text=row_params[5],
                        posted_at=row_params[6],
                        notification_key=row_params[7],
                        ingested_at=row_params[8],
                        can_reply=bool(row_params[9]),
                    )
                )
            else:
                deduplicated += 1
            await cursor.close()

        pruned = await self.prune_device(device_id, now=now_dt)
        await self._db.connection.commit()
        return (
            CapturedNotificationIngestResponse(
                accepted=accepted,
                deduplicated=deduplicated,
                pruned=pruned,
            ),
            accepted_records,
        )

    async def prune_device(
        self,
        device_id: str,
        *,
        now: datetime | None = None,
    ) -> int:
        """Enforce 7-day TTL and max 1,000 rows per device."""
        cutoff = _ttl_cutoff_iso(now)
        pruned = 0

        ttl_cursor = await self._db.connection.execute(
            """
            DELETE FROM captured_notifications
            WHERE device_id = ? AND posted_at < ?
            """,
            (device_id, cutoff),
        )
        pruned += max(0, ttl_cursor.rowcount)
        await ttl_cursor.close()

        cap_cursor = await self._db.connection.execute(
            """
            DELETE FROM captured_notifications
            WHERE device_id = ?
              AND id NOT IN (
                  SELECT id FROM captured_notifications
                  WHERE device_id = ?
                  ORDER BY posted_at DESC, id DESC
                  LIMIT ?
              )
            """,
            (device_id, device_id, CAPTURED_NOTIFICATION_MAX_ROWS_PER_DEVICE),
        )
        pruned += max(0, cap_cursor.rowcount)
        await cap_cursor.close()
        return pruned

    async def delete_device(self, device_id: str) -> int:
        """Delete all captured notifications belonging to a revoked Paired Device."""
        cursor = await self._db.connection.execute(
            "DELETE FROM captured_notifications WHERE device_id = ?",
            (device_id,),
        )
        deleted = max(0, cursor.rowcount)
        await cursor.close()
        await self._db.connection.commit()
        return deleted

    async def get_by_id(
        self,
        notification_id: str,
        *,
        now: datetime | None = None,
    ) -> CapturedNotificationRecord | None:
        cleaned = notification_id.strip()
        if not cleaned:
            return None
        cursor = await self._db.connection.execute(
            """
            SELECT id, device_id, package_name, app_label, title, text,
                   posted_at, notification_key, ingested_at, can_reply
            FROM captured_notifications
            WHERE id = ? AND posted_at >= ?
            LIMIT 1
            """,
            (cleaned, _ttl_cutoff_iso(now)),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return self._row_to_record(row) if row is not None else None

    async def list_notifications(
        self,
        *,
        app: str | None = None,
        package_name: str | None = None,
        since: str | None = None,
        until: str | None = None,
        device_id: str | None = None,
        limit: int = CAPTURED_NOTIFICATION_DEFAULT_LIMIT,
        now: datetime | None = None,
    ) -> list[CapturedNotificationRecord]:
        return await self._query_notifications(
            query=None,
            app=app,
            package_name=package_name,
            since=since,
            until=until,
            device_id=device_id,
            limit=limit,
            now=now,
        )

    async def search_notifications(
        self,
        *,
        query: str,
        app: str | None = None,
        package_name: str | None = None,
        since: str | None = None,
        until: str | None = None,
        device_id: str | None = None,
        limit: int = CAPTURED_NOTIFICATION_DEFAULT_LIMIT,
        now: datetime | None = None,
    ) -> list[CapturedNotificationRecord]:
        cleaned_query = query.strip()
        if not cleaned_query:
            return []
        return await self._query_notifications(
            query=cleaned_query,
            app=app,
            package_name=package_name,
            since=since,
            until=until,
            device_id=device_id,
            limit=limit,
            now=now,
        )

    async def _query_notifications(
        self,
        *,
        query: str | None,
        app: str | None,
        package_name: str | None,
        since: str | None,
        until: str | None,
        device_id: str | None,
        limit: int,
        now: datetime | None,
    ) -> list[CapturedNotificationRecord]:
        clamped_limit = max(1, min(int(limit), CAPTURED_NOTIFICATION_MAX_LIMIT))
        clauses: list[str] = ["posted_at >= ?"]
        params: list[object] = [_ttl_cutoff_iso(now)]

        if query is not None:
            like_q = f"%{_escape_like(query.lower())}%"
            clauses.append(
                "("
                "LOWER(title) LIKE ? ESCAPE '\\' "
                "OR LOWER(text) LIKE ? ESCAPE '\\' "
                "OR LOWER(app_label) LIKE ? ESCAPE '\\' "
                "OR LOWER(package_name) LIKE ? ESCAPE '\\'"
                ")"
            )
            params.extend([like_q, like_q, like_q, like_q])
        if device_id and device_id.strip():
            clauses.append("device_id = ?")
            params.append(device_id.strip())
        if package_name and package_name.strip():
            clauses.append("LOWER(package_name) = LOWER(?)")
            params.append(package_name.strip())
        if app and app.strip():
            like_app = f"%{_escape_like(app.strip().lower())}%"
            clauses.append(
                "(LOWER(package_name) LIKE ? ESCAPE '\\' OR LOWER(app_label) LIKE ? ESCAPE '\\')"
            )
            params.extend([like_app, like_app])
        if since and since.strip():
            clauses.append("posted_at >= ?")
            params.append(normalize_utc_iso(since))
        if until and until.strip():
            clauses.append("posted_at <= ?")
            params.append(normalize_utc_iso(until))

        params.append(clamped_limit)
        cursor = await self._db.connection.execute(
            f"""
            SELECT id, device_id, package_name, app_label, title, text,
                   posted_at, notification_key, ingested_at, can_reply
            FROM captured_notifications
            WHERE {" AND ".join(clauses)}
            ORDER BY posted_at DESC, id DESC
            LIMIT ?
            """,
            tuple(params),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def _row_to_record(row: aiosqlite.Row) -> CapturedNotificationRecord:
        return CapturedNotificationRecord(
            id=str(row["id"]),
            device_id=str(row["device_id"]),
            package_name=str(row["package_name"]),
            app_label=str(row["app_label"]),
            title=str(row["title"]),
            text=str(row["text"]),
            posted_at=str(row["posted_at"]),
            notification_key=str(row["notification_key"]),
            ingested_at=str(row["ingested_at"]),
            can_reply=bool(row["can_reply"]),
        )


async def get_last_routine_reply_at(
    db: Database,
    routine_id: str,
    notification_key: str,
) -> datetime | None:
    """Return the UTC timestamp of the last reply sent by ``routine_id`` to ``notification_key``."""
    cursor = await db.connection.execute(
        """
        SELECT replied_at
        FROM routine_notification_replies
        WHERE routine_id = ? AND notification_key = ?
        LIMIT 1
        """,
        (routine_id, notification_key),
    )
    row = await cursor.fetchone()
    await cursor.close()
    if row is None or not row["replied_at"]:
        return None
    return parse_utc_iso(str(row["replied_at"]))


async def remaining_reply_cooldown_seconds(
    db: Database,
    routine_id: str,
    notification_key: str,
    cooldown_seconds: int,
    *,
    now: datetime | None = None,
) -> int:
    """Return remaining cooldown seconds (>0 if active, 0 if elapsed or never replied)."""
    last_replied = await get_last_routine_reply_at(db, routine_id, notification_key)
    if last_replied is None:
        return 0
    now_dt = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    elapsed = (now_dt - last_replied).total_seconds()
    if elapsed < cooldown_seconds:
        return max(1, int(cooldown_seconds - elapsed))
    return 0


async def record_routine_reply(
    db: Database,
    routine_id: str,
    notification_key: str,
    *,
    now: datetime | None = None,
) -> str:
    """Upsert the last reply timestamp for ``(routine_id, notification_key)`` in SQLite."""
    now_dt = now.astimezone(UTC) if now is not None else datetime.now(UTC)
    replied_at = now_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    await db.connection.execute(
        """
        INSERT INTO routine_notification_replies (routine_id, notification_key, replied_at)
        VALUES (?, ?, ?)
        ON CONFLICT(routine_id, notification_key)
        DO UPDATE SET replied_at = excluded.replied_at
        """,
        (routine_id, notification_key, replied_at),
    )
    await db.connection.commit()
    return replied_at


async def delete_routine_replies(db: Database, routine_id: str) -> None:
    """Clean up cooldown rows when a Routine is deleted."""
    await db.connection.execute(
        "DELETE FROM routine_notification_replies WHERE routine_id = ?",
        (routine_id,),
    )
    await db.connection.commit()
