"""Attachments: validation, image normalization, file persistence, and hybrid Turn delivery."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import mimetypes
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from purrcy.browser_screenshots import normalize_screenshot_jpeg
from purrcy.contracts import AttachmentItem, AttachmentLibraryItem
from purrcy.db import Database

MAX_ATTACHMENTS_PER_MESSAGE = 10
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_NATIVE_PDF_BYTES = 10 * 1024 * 1024
MAX_INLINE_TEXT_FILE_BYTES = 32 * 1024
MAX_INLINE_TEXT_TOTAL_BYTES = 64 * 1024
MARKITDOWN_TIMEOUT_SECONDS = 10.0
ATTACHMENT_MAX_EDGE_PX = 1600
ORPHAN_TTL = timedelta(hours=24)
ALLOWED_IMAGE_FORMATS = frozenset({"JPEG", "PNG", "WEBP", "GIF"})
# Backwards-compatible alias for existing callers/tests.
ALLOWED_FORMATS = ALLOWED_IMAGE_FORMATS

_SAFE_EXT_RE = re.compile(r"^\.[a-z0-9]{1,12}$")
_MARKITDOWN_EXTENSIONS = frozenset(
    {".pdf", ".docx", ".xlsx", ".xls", ".pptx", ".epub", ".html", ".htm", ".msg"}
)
_MARKITDOWN_MIME_TYPES = frozenset(
    {
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/epub+zip",
        "text/html",
        "application/vnd.ms-outlook",
    }
)


class AttachmentError(Exception):
    """Raised for invalid uploads or attachment references (message is user-safe)."""


@dataclass(frozen=True)
class AttachmentRecord:
    attachment_id: str
    kind: Literal["image", "file"]
    filename: str
    mime_type: str
    byte_size: int
    width: int | None
    height: int | None
    relative_path: str
    path: Path


@dataclass
class TurnAttachmentPayload:
    image_parts: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    file_parts: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    text_blocks: list[str] = field(default_factory=list[str])


def sanitize_filename(raw: str | None, *, fallback: str) -> str:
    """Strip paths and control characters from a user-supplied filename."""
    if not raw:
        return fallback
    cleaned = raw.replace("\\", "/").split("/")[-1]
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", "", cleaned).strip()
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    if len(cleaned) > 200:
        stem = Path(cleaned).stem[:180]
        suffix = Path(cleaned).suffix[:20]
        cleaned = f"{stem}{suffix}" or fallback
    return cleaned


def _safe_disk_extension(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    return ext if _SAFE_EXT_RE.match(ext) else ""


def _resolve_mime_type(content_type: str | None, filename: str) -> str:
    cleaned = (content_type or "").split(";", 1)[0].strip().lower()
    if cleaned and cleaned != "application/octet-stream":
        return cleaned
    guessed, _ = mimetypes.guess_type(filename)
    if guessed:
        return guessed.lower()
    return cleaned or "application/octet-stream"


def format_byte_size(byte_size: int) -> str:
    """Format a byte count into a short human-readable string."""
    if byte_size < 1024:
        return f"{byte_size} B"
    if byte_size < 1024 * 1024:
        return f"{byte_size / 1024:.1f} KB"
    return f"{byte_size / (1024 * 1024):.1f} MB"


def _truncate_utf8(text: str, max_bytes: int) -> tuple[str, bool]:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return truncated, True


def _is_pdf_record(record: AttachmentRecord) -> bool:
    return record.mime_type == "application/pdf" or record.path.suffix.lower() == ".pdf"


def _should_convert_with_markitdown(record: AttachmentRecord) -> bool:
    ext = record.path.suffix.lower() or Path(record.filename).suffix.lower()
    return ext in _MARKITDOWN_EXTENSIONS or record.mime_type in _MARKITDOWN_MIME_TYPES


def _convert_with_markitdown_sync(path: Path) -> str:
    from markitdown import MarkItDown

    converter = MarkItDown()
    result = converter.convert(str(path))
    return (result.text_content or "").strip()


def _try_decode_utf8_text(raw: bytes) -> str | None:
    if not raw:
        return ""
    if b"\x00" in raw[:8192]:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _row_to_item(row: Any) -> AttachmentItem:
    cols = set(row.keys())
    kind_raw = str(row["kind"]) if "kind" in cols and row["kind"] else "image"
    kind: Literal["image", "file"] = "file" if kind_raw == "file" else "image"
    width_raw = int(row["width"])
    height_raw = int(row["height"])
    filename = str(row["filename"]) if "filename" in cols and row["filename"] else "image.jpg"
    mime_type = str(row["mime_type"]) if "mime_type" in cols and row["mime_type"] else "image/jpeg"
    return AttachmentItem(
        attachment_id=str(row["attachment_id"]),
        kind=kind,
        filename=filename,
        mime_type=mime_type,
        byte_size=int(row["byte_size"]),
        width=width_raw if kind == "image" and width_raw > 0 else None,
        height=height_raw if kind == "image" and height_raw > 0 else None,
    )


class AttachmentStore:
    def __init__(self, db: Database, attachments_dir: Path) -> None:
        self._db = db
        self._dir = attachments_dir

    @property
    def attachments_dir(self) -> Path:
        return self._dir

    def _path(self, relative_path: str) -> Path:
        return self._dir / relative_path

    async def create(
        self,
        raw: bytes,
        *,
        filename: str | None = None,
        content_type: str | None = None,
        image_only: bool = False,
    ) -> AttachmentItem:
        """Validate and persist an uploaded attachment (images normalized to JPEG, files raw)."""
        if not raw:
            raise AttachmentError("No image provided." if image_only else "No file provided.")
        if len(raw) > MAX_UPLOAD_BYTES:
            raise AttachmentError("Attachment is too large (max 25 MB).")

        normalized_image: tuple[bytes, int, int] | None = None
        try:
            normalized_image = await asyncio.to_thread(self._normalize, raw)
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            if image_only:
                raise AttachmentError("Unsupported or corrupt image.") from exc
            normalized_image = None

        attachment_id = f"att_{uuid4().hex[:16]}"
        created_at = datetime.now(UTC).isoformat()

        if normalized_image is not None:
            jpeg, width, height = normalized_image
            kind: Literal["image", "file"] = "image"
            safe_name = sanitize_filename(filename, fallback="image.jpg")
            mime_type = "image/jpeg"
            relative_path = f"{attachment_id}.jpg"
            stored_bytes = jpeg
        else:
            kind = "file"
            width = 0
            height = 0
            safe_name = sanitize_filename(filename, fallback="attachment")
            mime_type = _resolve_mime_type(content_type, safe_name)
            ext = _safe_disk_extension(safe_name)
            relative_path = f"{attachment_id}{ext}"
            stored_bytes = raw

        await asyncio.to_thread(self._write, relative_path, stored_bytes)
        await self._db.connection.execute(
            "INSERT INTO attachments "
            "(attachment_id, relative_path, width, height, byte_size, created_at, "
            "kind, filename, mime_type) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                attachment_id,
                relative_path,
                width,
                height,
                len(stored_bytes),
                created_at,
                kind,
                safe_name,
                mime_type,
            ),
        )
        await self._db.connection.commit()
        await self.prune_orphans()
        return AttachmentItem(
            attachment_id=attachment_id,
            kind=kind,
            filename=safe_name,
            mime_type=mime_type,
            byte_size=len(stored_bytes),
            width=width if kind == "image" else None,
            height=height if kind == "image" else None,
        )

    @staticmethod
    def _normalize(raw: bytes) -> tuple[bytes, int, int]:
        with Image.open(BytesIO(raw)) as probe:
            if probe.format not in ALLOWED_IMAGE_FORMATS:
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
            raise AttachmentError(f"At most {MAX_ATTACHMENTS_PER_MESSAGE} attachments per message.")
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

    async def list_library(
        self,
        *,
        role: Literal["assistant", "user", "all"] = "assistant",
        limit: int = 100,
    ) -> list[AttachmentLibraryItem]:
        """List linked Timeline attachments newest-first, optionally filtered by sender role."""
        capped = max(1, min(limit, 200))
        if role == "all":
            sql = """
                SELECT a.attachment_id, a.width, a.height, a.byte_size, a.kind,
                       a.filename, a.mime_type, a.created_at, m.role, m.seq
                FROM attachments a
                JOIN timeline_messages m ON m.message_id = a.message_id
                ORDER BY a.created_at DESC, a.attachment_id DESC
                LIMIT ?
            """
            params: tuple[Any, ...] = (capped,)
        else:
            sql = """
                SELECT a.attachment_id, a.width, a.height, a.byte_size, a.kind,
                       a.filename, a.mime_type, a.created_at, m.role, m.seq
                FROM attachments a
                JOIN timeline_messages m ON m.message_id = a.message_id
                WHERE m.role = ?
                ORDER BY a.created_at DESC, a.attachment_id DESC
                LIMIT ?
            """
            params = (role, capped)
        cursor = await self._db.connection.execute(sql, params)
        rows = await cursor.fetchall()
        await cursor.close()
        items: list[AttachmentLibraryItem] = []
        for row in rows:
            base = _row_to_item(row)
            msg_role: Literal["user", "assistant"] = (
                "assistant" if str(row["role"]) == "assistant" else "user"
            )
            items.append(
                AttachmentLibraryItem(
                    **base.model_dump(),
                    role=msg_role,
                    message_seq=int(row["seq"]),
                    created_at=str(row["created_at"]),
                )
            )
        return items

    async def for_messages(self, message_ids: list[str]) -> dict[str, list[AttachmentItem]]:
        result: dict[str, list[AttachmentItem]] = {}
        if not message_ids:
            return result
        marks = ",".join("?" for _ in message_ids)
        cursor = await self._db.connection.execute(
            "SELECT attachment_id, message_id, width, height, byte_size, kind, filename, mime_type "
            f"FROM attachments WHERE message_id IN ({marks}) ORDER BY created_at, attachment_id",
            tuple(message_ids),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        for row in rows:
            result.setdefault(str(row["message_id"]), []).append(_row_to_item(row))
        return result

    async def get_records(self, attachment_ids: list[str]) -> list[AttachmentRecord]:
        if not attachment_ids:
            return []
        marks = ",".join("?" for _ in attachment_ids)
        cursor = await self._db.connection.execute(
            "SELECT attachment_id, relative_path, width, height, byte_size, "
            "kind, filename, mime_type "
            f"FROM attachments WHERE attachment_id IN ({marks})",
            tuple(attachment_ids),
        )
        rows = await cursor.fetchall()
        await cursor.close()
        by_id: dict[str, AttachmentRecord] = {}
        for row in rows:
            item = _row_to_item(row)
            rel = str(row["relative_path"])
            by_id[item.attachment_id] = AttachmentRecord(
                attachment_id=item.attachment_id,
                kind=item.kind,
                filename=item.filename,
                mime_type=item.mime_type,
                byte_size=item.byte_size,
                width=item.width,
                height=item.height,
                relative_path=rel,
                path=self._path(rel).resolve(),
            )
        return [by_id[aid] for aid in attachment_ids if aid in by_id]

    async def has_images(self, attachment_ids: list[str]) -> bool:
        records = await self.get_records(attachment_ids)
        return any(record.kind == "image" for record in records)

    async def read_attachment(self, attachment_id: str) -> tuple[bytes, str, str, str] | None:
        """Return (bytes, mime_type, filename, kind) for HTTP download, or None if missing."""
        cursor = await self._db.connection.execute(
            "SELECT relative_path, mime_type, filename, kind FROM attachments "
            "WHERE attachment_id = ?",
            (attachment_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return None
        path = self._path(str(row["relative_path"]))
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError:
            return None
        mime_type = str(row["mime_type"] or "application/octet-stream")
        filename = str(row["filename"] or "attachment")
        kind = str(row["kind"] or "image")
        return data, mime_type, filename, kind

    async def read_bytes(self, attachment_id: str) -> bytes | None:
        loaded = await self.read_attachment(attachment_id)
        return loaded[0] if loaded is not None else None

    async def data_urls(self, attachment_ids: list[str]) -> list[str]:
        urls: list[str] = []
        for record in await self.get_records(attachment_ids):
            if record.kind != "image":
                continue
            try:
                data = await asyncio.to_thread(record.path.read_bytes)
            except OSError:
                continue
            urls.append("data:image/jpeg;base64," + base64.b64encode(data).decode("ascii"))
        return urls

    async def build_turn_payload(
        self,
        attachment_ids: list[str],
        *,
        supports_pdf: bool,
    ) -> TurnAttachmentPayload:
        """Build hybrid multimodal + text payload for the active Turn."""
        payload = TurnAttachmentPayload()
        remaining_inline = MAX_INLINE_TEXT_TOTAL_BYTES

        for record in await self.get_records(attachment_ids):
            if record.kind == "image":
                try:
                    data = await asyncio.to_thread(record.path.read_bytes)
                except OSError:
                    continue
                url = "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
                payload.image_parts.append({"type": "image_url", "image_url": {"url": url}})
                continue

            size_label = format_byte_size(record.byte_size)
            header = (
                f"[Attached file: {record.filename} "
                f"({record.mime_type}, {size_label}) — local path: {record.path}]"
            )

            if _is_pdf_record(record) and supports_pdf and record.byte_size <= MAX_NATIVE_PDF_BYTES:
                try:
                    data = await asyncio.to_thread(record.path.read_bytes)
                except OSError:
                    payload.text_blocks.append(f"{header}\n(File unavailable on disk.)")
                    continue
                file_data = "data:application/pdf;base64," + base64.b64encode(data).decode("ascii")
                payload.file_parts.append(
                    {
                        "type": "file",
                        "file": {
                            "filename": record.filename,
                            "file_data": file_data,
                        },
                    }
                )
                payload.text_blocks.append(
                    f"{header}\n(PDF attached natively; use local path for tools if needed.)"
                )
                continue

            if _should_convert_with_markitdown(record):
                extracted = await self._extract_markitdown(record.path)
                if extracted:
                    budget = min(MAX_INLINE_TEXT_FILE_BYTES, remaining_inline)
                    if budget > 0:
                        snippet, truncated = _truncate_utf8(extracted, budget)
                        remaining_inline -= len(snippet.encode("utf-8"))
                        note = (
                            f"\n[Truncated — read full file at {record.path}]"
                            if truncated
                            else ""
                        )
                        payload.text_blocks.append(f"{header}\n{snippet}{note}")
                    else:
                        payload.text_blocks.append(
                            f"{header}\n"
                            "(Inline text budget reached; inspect local path with tools.)"
                        )
                else:
                    payload.text_blocks.append(
                        f"{header}\n"
                        "(Automatic text extraction unavailable; inspect local path with tools.)"
                    )
                continue

            try:
                raw = await asyncio.to_thread(record.path.read_bytes)
            except OSError:
                payload.text_blocks.append(f"{header}\n(File unavailable on disk.)")
                continue

            decoded = _try_decode_utf8_text(raw)
            if decoded is not None:
                budget = min(MAX_INLINE_TEXT_FILE_BYTES, remaining_inline)
                if budget > 0:
                    snippet, truncated = _truncate_utf8(decoded, budget)
                    remaining_inline -= len(snippet.encode("utf-8"))
                    note = (
                        f"\n[Truncated — read full file at {record.path}]"
                        if truncated
                        else ""
                    )
                    payload.text_blocks.append(f"{header}\n{snippet}{note}")
                else:
                    payload.text_blocks.append(
                        f"{header}\n(Inline text budget reached; inspect local path with tools.)"
                    )
            else:
                payload.text_blocks.append(
                    f"{header}\n(Binary file; inspect local path with tools if needed.)"
                )

        return payload

    async def _extract_markitdown(self, path: Path) -> str | None:
        try:
            text = await asyncio.wait_for(
                asyncio.to_thread(_convert_with_markitdown_sync, path),
                timeout=MARKITDOWN_TIMEOUT_SECONDS,
            )
        except Exception:
            return None
        return text or None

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
