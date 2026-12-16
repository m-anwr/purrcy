"""On-demand browser screenshot JPEG normalization, disk persistence, and retention pruning."""

from __future__ import annotations

import contextlib
import json
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any, cast

from PIL import Image

from purrcy.contracts import ScreenshotTraceMeta

SCREENSHOT_JPEG_QUALITY = 80
SCREENSHOT_MAX_EDGE_PX = 1280
_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True, slots=True)
class StoredScreenshotMeta:
    """Metadata stored in tool_runs.screenshot_meta_json (never base64 blobs)."""

    relative_path: str
    width: int
    height: int
    byte_size: int

    def to_json(self) -> str:
        return json.dumps(
            {
                "relative_path": self.relative_path,
                "width": self.width,
                "height": self.height,
                "byte_size": self.byte_size,
            },
            sort_keys=True,
        )


def _sanitize_segment(raw: str) -> str:
    cleaned = _SAFE_SEGMENT_RE.sub("_", raw.strip()).strip("._")
    return cleaned or "unknown"


def _chmod_private(path: Path, mode: int) -> None:
    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.chmod(path, mode)


def normalize_screenshot_jpeg(
    raw_bytes: bytes,
    *,
    max_edge: int = SCREENSHOT_MAX_EDGE_PX,
    quality: int = SCREENSHOT_JPEG_QUALITY,
) -> tuple[bytes, int, int]:
    """Decode an image, bound its longest edge to max_edge px, and encode as JPEG (quality 80)."""
    with Image.open(BytesIO(raw_bytes)) as img:
        rgb = img.convert("RGB")
        width, height = rgb.size
        longest = max(width, height)
        if longest > max_edge and max_edge > 0:
            scale = max_edge / float(longest)
            new_w = max(1, round(width * scale))
            new_h = max(1, round(height * scale))
            rgb = rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
            width, height = rgb.size

        out = BytesIO()
        rgb.save(out, format="JPEG", quality=quality, optimize=True)
        return out.getvalue(), width, height


def save_trace_screenshot(
    traces_dir: Path,
    *,
    execution_id: str,
    tool_run_id: str,
    jpeg_bytes: bytes,
    width: int,
    height: int,
) -> StoredScreenshotMeta:
    """Persist a JPEG screenshot under traces_dir/<execution_id>/<tool_run_id>.jpg (0700/0600)."""
    safe_exec = _sanitize_segment(execution_id)
    safe_run = _sanitize_segment(tool_run_id)

    traces_dir.mkdir(parents=True, exist_ok=True)
    _chmod_private(traces_dir, 0o700)

    exec_dir = traces_dir / safe_exec
    exec_dir.mkdir(parents=True, exist_ok=True)
    _chmod_private(exec_dir, 0o700)

    filename = f"{safe_run}.jpg"
    target = exec_dir / filename
    target.write_bytes(jpeg_bytes)
    _chmod_private(target, 0o600)

    rel_path = f"{safe_exec}/{filename}"
    return StoredScreenshotMeta(
        relative_path=rel_path,
        width=width,
        height=height,
        byte_size=len(jpeg_bytes),
    )


def resolve_screenshot_file(traces_dir: Path, relative_path: str) -> Path | None:
    """Resolve a stored relative screenshot path safely within traces_dir."""
    if not relative_path or relative_path.startswith("/") or ".." in Path(relative_path).parts:
        return None
    root = traces_dir.resolve()
    candidate = (root / relative_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def parse_screenshot_meta_json(
    raw: Any,
    *,
    tool_run_id: str,
    traces_dir: Path | None = None,
) -> ScreenshotTraceMeta | None:
    """Parse tool_runs.screenshot_meta_json into ScreenshotTraceMeta with availability check."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    mapping = cast(dict[str, Any], parsed)

    rel_path = mapping.get("relative_path")
    width = mapping.get("width")
    height = mapping.get("height")
    byte_size = mapping.get("byte_size")
    if (
        not isinstance(rel_path, str)
        or not isinstance(width, int)
        or not isinstance(height, int)
        or not isinstance(byte_size, int)
    ):
        return None

    available = False
    if traces_dir is not None:
        resolved = resolve_screenshot_file(traces_dir, rel_path)
        available = resolved is not None and resolved.is_file()

    return ScreenshotTraceMeta(
        path_id=tool_run_id,
        width=width,
        height=height,
        byte_size=byte_size,
        available=available,
    )


def parse_stored_screenshot_meta(raw: Any) -> StoredScreenshotMeta | None:
    """Parse raw screenshot_meta_json into StoredScreenshotMeta."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    mapping = cast(dict[str, Any], parsed)
    rel_path = mapping.get("relative_path")
    width = mapping.get("width")
    height = mapping.get("height")
    byte_size = mapping.get("byte_size")
    if (
        not isinstance(rel_path, str)
        or not isinstance(width, int)
        or not isinstance(height, int)
        or not isinstance(byte_size, int)
    ):
        return None
    return StoredScreenshotMeta(
        relative_path=rel_path,
        width=width,
        height=height,
        byte_size=byte_size,
    )


def prune_browser_trace_screenshots(
    traces_dir: Path,
    *,
    retention_days: int = 7,
    max_mb: int = 250,
    max_bytes: int | None = None,
    now: datetime | None = None,
) -> int:
    """Enforce both age (retention_days) and oldest-first disk size (max_mb) caps.

    Returns the number of screenshot files deleted.
    """
    if not traces_dir.is_dir():
        return 0

    reference = now if now is not None else datetime.now(UTC)
    cutoff_ts = (
        (reference - timedelta(days=retention_days)).timestamp() if retention_days > 0 else None
    )
    byte_cap = max_bytes if max_bytes is not None else max(0, max_mb) * 1024 * 1024

    entries: list[tuple[float, int, Path]] = []
    for file_path in traces_dir.rglob("*.jpg"):
        if not file_path.is_file():
            continue
        try:
            st = file_path.stat()
        except OSError:
            continue
        entries.append((st.st_mtime, st.st_size, file_path))

    entries.sort(key=lambda item: (item[0], str(item[2])))

    deleted = 0
    remaining: list[tuple[float, int, Path]] = []

    # 1. Age-based pruning
    for mtime, size, path in entries:
        if cutoff_ts is not None and mtime < cutoff_ts:
            with contextlib.suppress(OSError):
                path.unlink()
                deleted += 1
        else:
            remaining.append((mtime, size, path))

    # 2. Oldest-first disk size cap pruning
    total_bytes = sum(size for _, size, _ in remaining)
    if byte_cap >= 0 and total_bytes > byte_cap:
        for _mtime, size, path in remaining:
            if total_bytes <= byte_cap:
                break
            with contextlib.suppress(OSError):
                path.unlink()
                deleted += 1
                total_bytes -= size

    # 3. Clean up empty subdirectories under traces_dir
    for subdir in sorted(traces_dir.rglob("*"), reverse=True):
        if subdir.is_dir():
            with contextlib.suppress(OSError):
                subdir.rmdir()

    return deleted
