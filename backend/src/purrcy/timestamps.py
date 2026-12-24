"""Shared local-timezone timestamp formatting and defensive echo-stripping helpers.

Why per-message timestamps instead of a ticking system-prompt clock:
Stamping each Timeline message with its own immutable ``created_at`` converted to the
Host Node's local timezone keeps the system prompt static and prior Turns byte-identical
across Turns, preserving LLM prompt-prefix caching while giving Purrcy accurate date,
day-of-week, and elapsed-time awareness.
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:
    from purrcy.db import Database

TIMEZONE_SETTINGS_KEY = "timezone"

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

TIMESTAMP_PREFIX_RE = re.compile(
    r"^\s*\[(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), "
    r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} [+-]\d{2}:\d{2}\][ \t]*\n?"
)

_TIMESTAMP_TEMPLATE_LEN = 30  # len("[Thu, 2026-12-24 11:06 +02:00]")

_configured_tz_name: str | None = None
_configured_tz: tzinfo | None = None


def _detect_host_iana_timezone() -> str | None:
    """Best-effort detection of the Host Node's OS IANA timezone name (e.g. 'Asia/Amman')."""
    env_tz = os.environ.get("TZ", "").strip().lstrip(":")
    if env_tz:
        try:
            ZoneInfo(env_tz)
            return env_tz
        except (ZoneInfoNotFoundError, ValueError):
            pass

    localtime = Path("/etc/localtime")
    try:
        if localtime.is_symlink():
            target = str(localtime.resolve())
            marker = "/zoneinfo/"
            idx = target.find(marker)
            if idx >= 0:
                candidate = target[idx + len(marker) :]
                ZoneInfo(candidate)
                return candidate
    except (OSError, ZoneInfoNotFoundError, ValueError):
        pass

    etc_tz = Path("/etc/timezone")
    try:
        if etc_tz.is_file():
            candidate = etc_tz.read_text(encoding="utf-8").strip()
            if candidate:
                ZoneInfo(candidate)
                return candidate
    except (OSError, ZoneInfoNotFoundError, ValueError):
        pass

    return None


def set_configured_timezone(iana_name: str | None) -> None:
    """Set (or clear) the Host Node's configured IANA timezone override."""
    global _configured_tz_name, _configured_tz
    if iana_name is None or not iana_name.strip():
        _configured_tz_name = None
        _configured_tz = None
        return
    cleaned = iana_name.strip()
    _configured_tz = ZoneInfo(cleaned)
    _configured_tz_name = cleaned


def get_configured_timezone() -> tzinfo | None:
    """Return the configured ZoneInfo override, or None to use the Host Node's OS timezone."""
    return _configured_tz


def get_configured_timezone_name() -> str | None:
    """Return the configured IANA timezone name, or None when using Host OS default."""
    return _configured_tz_name


def local_now() -> datetime:
    """Return the current datetime in the Host Node's configured (or OS local) timezone."""
    return datetime.now(UTC).astimezone(_configured_tz)


def effective_timezone_label() -> str:
    """Human-readable name of the active timezone (configured IANA name or host OS zone)."""
    if _configured_tz_name:
        return _configured_tz_name
    detected = _detect_host_iana_timezone()
    if detected:
        return detected
    now = datetime.now().astimezone()
    name = now.tzname() or "Local"
    return f"{name} ({_format_utc_offset(now)})"


def default_routine_timezone() -> str:
    """Default IANA timezone for newly created Routines (configured zone, host OS zone, or UTC)."""
    if _configured_tz_name:
        return _configured_tz_name
    return _detect_host_iana_timezone() or "UTC"


async def load_timezone_setting(db: Database) -> tuple[str | None, str | None]:
    """Load the persisted timezone Host Setting from SQLite and sync the in-memory cache."""
    cursor = await db.connection.execute(
        "SELECT value_json, updated_at FROM settings WHERE key = ?",
        (TIMEZONE_SETTINGS_KEY,),
    )
    row = await cursor.fetchone()
    await cursor.close()
    if row is None:
        set_configured_timezone(None)
        return None, None
    updated_at = str(row["updated_at"]) if row["updated_at"] is not None else None
    try:
        parsed: Any = json.loads(str(row["value_json"]))
        if isinstance(parsed, dict):
            raw_tz = cast(dict[str, Any], parsed).get("timezone")
            if isinstance(raw_tz, str) and raw_tz.strip():
                set_configured_timezone(raw_tz.strip())
                return raw_tz.strip(), updated_at
    except (json.JSONDecodeError, ZoneInfoNotFoundError, ValueError):
        pass
    set_configured_timezone(None)
    return None, updated_at


async def save_timezone_setting(db: Database, timezone_name: str | None) -> str:
    """Validate and persist the timezone Host Setting, updating the in-memory cache."""
    cleaned = (
        timezone_name.strip() if isinstance(timezone_name, str) and timezone_name.strip() else None
    )
    if cleaned is not None:
        ZoneInfo(cleaned)
    now = datetime.now(UTC).isoformat()
    payload = json.dumps({"timezone": cleaned}, sort_keys=True)
    await db.connection.execute(
        """
        INSERT INTO settings (key, value_json, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (TIMEZONE_SETTINGS_KEY, payload, now),
    )
    await db.connection.commit()
    set_configured_timezone(cleaned)
    return now


def _parse_iso_to_local(
    iso_str: str | None = None,
    *,
    tz: tzinfo | None = None,
) -> datetime | None:
    """Parse an ISO-8601 string (or now if None) into the Host Node's local timezone."""
    if iso_str is None:
        dt = datetime.now(UTC)
    else:
        cleaned = iso_str.strip()
        if not cleaned:
            return None
        try:
            dt = datetime.fromisoformat(cleaned)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
    effective_tz = tz if tz is not None else _configured_tz
    return dt.astimezone(effective_tz)


def _format_utc_offset(dt: datetime) -> str:
    offset = dt.utcoffset()
    if offset is None:
        return "+00:00"
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    abs_minutes = abs(total_minutes)
    hours, minutes = divmod(abs_minutes, 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def format_local_timestamp(
    iso_str: str | None = None,
    *,
    tz: tzinfo | None = None,
) -> str:
    """Format an ISO timestamp (or current time) as ``[Thu, 2026-12-24 11:06 +02:00]``."""
    local_dt = _parse_iso_to_local(iso_str, tz=tz)
    if local_dt is None:
        return ""
    weekday = _WEEKDAYS[local_dt.weekday()]
    offset_str = _format_utc_offset(local_dt)
    return (
        f"[{weekday}, {local_dt.year:04d}-{local_dt.month:02d}-{local_dt.day:02d} "
        f"{local_dt.hour:02d}:{local_dt.minute:02d} {offset_str}]"
    )


def format_local_date(
    iso_str: str | None = None,
    *,
    tz: tzinfo | None = None,
) -> str:
    """Format an ISO timestamp (or current time) as local ``YYYY-MM-DD``."""
    local_dt = _parse_iso_to_local(iso_str, tz=tz)
    if local_dt is None:
        if iso_str and len(iso_str) >= 10:
            return iso_str[:10]
        return ""
    return f"{local_dt.year:04d}-{local_dt.month:02d}-{local_dt.day:02d}"


def stamp_message(
    content: str,
    iso_str: str | None,
    *,
    tz: tzinfo | None = None,
) -> str:
    """Prepend a local timestamp prefix to non-empty message text."""
    if not content:
        return content
    ts = format_local_timestamp(iso_str, tz=tz)
    if not ts:
        return content
    return f"{ts} {content}"


def strip_leading_timestamp(text: str) -> str:
    """Remove a leading echoed ``[Day, YYYY-MM-DD HH:MM ±HH:MM]`` prefix if present."""
    match = TIMESTAMP_PREFIX_RE.match(text)
    if match is None:
        return text
    return text[match.end() :]


def is_potential_timestamp_prefix(text: str) -> bool:
    """Return True if ``text`` could still grow into a full leading timestamp prefix.

    Used by the start-of-message stream filter so normal text like ``[docs](...)`` or
    ``[1]`` flushes immediately after 2-5 characters while an echoed timestamp is held
    back and stripped before any token delta reaches clients.
    """
    stripped = text.lstrip()
    if not stripped or stripped[0] != "[":
        return False
    length = len(stripped)
    if length > _TIMESTAMP_TEMPLATE_LEN:
        return False

    for idx, ch in enumerate(stripped):
        if idx == 0:
            if ch != "[":
                return False
        elif 1 <= idx <= 3:
            prefix = stripped[1 : idx + 1]
            if not any(day.startswith(prefix) for day in _WEEKDAYS):
                return False
        elif idx == 4:
            if ch != ",":
                return False
        elif idx in (5, 16, 22):
            if ch != " ":
                return False
        elif idx in (10, 13):
            if ch != "-":
                return False
        elif idx in (19, 26):
            if ch != ":":
                return False
        elif idx == 23:
            if ch not in ("+", "-"):
                return False
        elif idx == 29:
            if ch != "]":
                return False
        else:
            if not ch.isdigit():
                return False
    return True
