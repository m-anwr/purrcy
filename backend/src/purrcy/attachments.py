"""Image Attachments: validation, JPEG normalization, disk persistence, and Timeline linking."""

from __future__ import annotations

import asyncio
import base64
import contextlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from purrcy.browser_screenshots import normalize_screenshot_jpeg
from purrcy.contracts import AttachmentItem
from purrcy.db import Database

MAX_ATTACHMENTS_PER_MESSAGE = 4
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
ATTACHMENT_MAX_EDGE_PX = 1600
ORPHAN_TTL = timedelta(hours=24)
ALLOWED_FORMATS = frozenset({"JPEG", "PNG", "WEBP", "GIF"})


class AttachmentError(Exception):
    """Raised for invalid uploads or attachment references (message is user-safe)."""


class AttachmentStore:
    def __init__(self, db: Database, attachments_dir: Path) -> None:
        self._db = db
        self._dir = attachments_dir

    def _path(self, relative_path: str) -> Path:
        return self._dir / relative_path

    async def create(self, raw: bytes) -> AttachmentItem:
        """Validate, normalize to JPEG, and persist an uploaded image (unlinked until sent)."""
        if not raw:
            raise AttachmentError("No image provided.")
        if len(raw) > MAX_UPLOAD_BYTES:
            raise AttachmentError("Image is too large (max 15 MB).")
        try:
            jpeg, width, height = await asyncio.to_thread(self._normalize, raw)
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise AttachmentError("Unsupported or corrupt image.") from exc

        attachment_id = f"att_{uuid4().hex[:16]}"
        relative_path = f"{attachment_id}.jpg"
        await asyncio.to_thread(self._write, relative_path, jpeg)
        await self._db.connection.execute(
            "INSERT INTO attachments "
            "(attachment_id, relative_path, width, height, byte_size, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                attachment_id,
                relative_path,
                width,
                height,
                len(jpeg),
                datetime.now(UTC).isoformat(),
            ),
        )
        await self._db.connection.commit()
        await self.prune_orphans()
        return AttachmentItem(attachment_id=attachment_id, width=width, height=height)

    @staticmethod
    def _normalize(raw: bytes) -> tuple[bytes, int, int]:
        from io import BytesIO

        with Image.open(BytesIO(raw)) as probe:
            if probe.format not in ALLOWED_FORMATS:
                raise ValueError("unsupported format")
        return normalize_screenshot_jpeg(raw, max_edge=ATTACHMENT_MAX_EDGE_PX)

    def _write(self, relative_path: str, data: bytes) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        target = self._path(relative_path)
        target.write_bytes(data)
        with contextlib.suppress(OSError):
            target.chmod(0o600)

    async def validate_unlinked(self, attachment_ids: list[str]) -> None:
        if len(attachment_ids) > MAX_ATTACHMENTS_PER_MESSAGE:
            raise AttachmentError(f"At most {MAX_ATTACHMENTS_PER_MESSAGE} images per message.")
        if len(set(attachment_ids)) != len(attachment_ids):
            raise AttachmentError("Duplicate attachment ids.")
        for attachment_id in attachment_ids:
            cursor = await self._db.connection.execute(
                "SELECT message_id FROM attachments WHERE attachment_id = ?", (attachment_id,)
            )
            row = await cursor.fetchone()
            await cursor.close()
            if row is None or row["message_id"] is not None:
                raise AttachmentError("Attachment not found or already used.")

    async def link(self, attachment_ids: list[str], message_id: str) -> None:
        for attachment_id in attachment_ids:
            await self._db.connection.execute(
                "UPDATE attachments SET message_id = ? WHERE attachment_id = ?",
                (message_id, attachment_id),
            )

    async def for_messages(self, message_ids: list[str]) -> dict[str, list[AttachmentItem]]:
        result: dict[str, list[AttachmentItem]] = {}
        if not message_ids:
            return result
        marks = ",".join("?" for _ in message_ids)
        cursor = await self._db.connection.execute(
            "SELECT attachment_id, message_id, width, height FROM attachments "
            f"WHERE message_id IN ({marks}) ORDER BY created_at, attachment_id",
            tuple(message_ids),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        for row in rows:
            result.setdefault(str(row["message_id"]), []).append(
                AttachmentItem(
                    attachment_id=str(row["attachment_id"]),
                    width=int(row["width"]),
                    height=int(row["height"]),
                )
            )
        return result

    async def read_bytes(self, attachment_id: str) -> bytes | None:
        cursor = await self._db.connection.execute(
            "SELECT relative_path FROM attachments WHERE attachment_id = ?", (attachment_id,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return None
        path = self._path(str(row["relative_path"]))
        try:
            return await asyncio.to_thread(path.read_bytes)
        except OSError:
            return None

    async def data_urls(self, attachment_ids: list[str]) -> list[str]:
        urls: list[str] = []
        for attachment_id in attachment_ids:
            data = await self.read_bytes(attachment_id)
            if data is not None:
                urls.append("data:image/jpeg;base64," + base64.b64encode(data).decode("ascii"))
        return urls

    async def delete(self, attachment_id: str) -> bool:
        cursor = await self._db.connection.execute(
            "SELECT relative_path FROM attachments WHERE attachment_id = ?", (attachment_id,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return False
        await self._db.connection.execute(
            "DELETE FROM attachments WHERE attachment_id = ?", (attachment_id,)
        )
        await self._db.connection.commit()
        with contextlib.suppress(OSError):
            await asyncio.to_thread(self._path(str(row["relative_path"])).unlink)
        return True

    async def prune_orphans(self) -> None:
        cutoff = (datetime.now(UTC) - ORPHAN_TTL).isoformat()
        cursor = await self._db.connection.execute(
            "SELECT attachment_id FROM attachments WHERE message_id IS NULL AND created_at < ?",
            (cutoff,),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        for row in rows:
            await self.delete(str(row["attachment_id"]))
