"""Reading image bytes for Purrcy-attached images (local files and Turn screenshots)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from purrcy.attachments import MAX_UPLOAD_BYTES
from purrcy.browser_screenshots import parse_stored_screenshot_meta, resolve_screenshot_file
from purrcy.db import Database


class ImageSourceError(Exception):
    """Raised when an attach_image source cannot be read (message is user-safe)."""


async def load_local_image_bytes(path: Path) -> bytes:
    """Read a local image file, enforcing the attachment size cap."""
    if not path.is_file():
        raise ImageSourceError(f"Image file not found: {path}")
    try:
        if path.stat().st_size > MAX_UPLOAD_BYTES:
            raise ImageSourceError("Image is too large (max 15 MB).")
        return await asyncio.to_thread(path.read_bytes)
    except OSError as exc:
        raise ImageSourceError(f"Failed to read image file: {exc}") from exc


async def load_turn_screenshot_bytes(
    db: Database,
    traces_dir: Path,
    *,
    turn_id: str,
    tool_run_id: str | None = None,
) -> bytes:
    """Read a browser screenshot captured during the given Turn.

    Without tool_run_id the most recent screenshot of the Turn is used.
    """
    if tool_run_id is None:
        cursor = await db.connection.execute(
            """
            SELECT screenshot_meta_json
            FROM tool_runs
            WHERE turn_id = ? AND screenshot_meta_json IS NOT NULL
            ORDER BY ordinal DESC
            LIMIT 1
            """,
            (turn_id,),
        )
    else:
        cursor = await db.connection.execute(
            """
            SELECT screenshot_meta_json
            FROM tool_runs
            WHERE turn_id = ? AND tool_run_id = ? AND screenshot_meta_json IS NOT NULL
            LIMIT 1
            """,
            (turn_id, tool_run_id),
        )
    row = await cursor.fetchone()
    await cursor.close()
    if row is None:
        raise ImageSourceError("No matching browser screenshot found in the current Turn.")
    meta = parse_stored_screenshot_meta(row["screenshot_meta_json"])
    if meta is None:
        raise ImageSourceError("Stored screenshot metadata is invalid.")
    screenshot_file = resolve_screenshot_file(traces_dir, meta.relative_path)
    if screenshot_file is None or not screenshot_file.is_file():
        raise ImageSourceError("Screenshot file is no longer available on disk.")
    try:
        return await asyncio.to_thread(screenshot_file.read_bytes)
    except OSError as exc:
        raise ImageSourceError(f"Failed to read screenshot file: {exc}") from exc
