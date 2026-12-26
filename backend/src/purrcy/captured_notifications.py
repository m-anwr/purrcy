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


def normalize_utc_iso(raw: str) -> str:
    """Parse an ISO-8601 timestamp and normalize it to monotonic UTC microsecond ISO-8601."""
    cleaned = raw.strip()
    if not cleaned:
        raise ValueError("Timestamp must not be empty.")
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    parsed = datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    utc_dt = parsed.astimezone(UTC)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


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
            )
            for item in items
        ]

        accepted = 0
        deduplicated = 0

        for row_params in prepared_rows:
            cursor = await self._db.connection.execute(
                """
                INSERT OR IGNORE INTO captured_notifications (
                    id, device_id, package_name, app_label, title, text,
                    posted_at, notification_key, ingested_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row_params,
            )
            if cursor.rowcount == 1:
                accepted += 1
            else:
                deduplicated += 1
            await cursor.close()

        pruned = await self.prune_device(device_id, now=now_dt)
        await self._db.connection.commit()
        return CapturedNotificationIngestResponse(
            accepted=accepted,
            deduplicated=deduplicated,
            pruned=pruned,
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
                   posted_at, notification_key, ingested_at
            FROM captured_notifications
            WHERE {' AND '.join(clauses)}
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
        )
