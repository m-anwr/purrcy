"""Turn Trace persistence queries, secret sanitization, retention pruning, and JSON logging."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Literal, cast

from purrcy.browser_screenshots import (
    parse_screenshot_meta_json,
    prune_browser_trace_screenshots,
)
from purrcy.contracts import (
    ApprovalOrigin,
    BrowserToolRunMeta,
    ToolRunTraceItem,
    TurnTraceResponse,
)
from purrcy.db import Database

_TRACE_LOGGER = logging.getLogger("purrcy.traces")
_TRACE_LOG_MAX_BYTES = 10 * 1024 * 1024  # 10 MB per rotated file
_TRACE_LOG_BACKUP_COUNT = 5
_PRUNE_BATCH_SIZE = 500

_TURN_TRACE_COLUMNS = (
    "turn_id, status, started_at, completed_at, model_provider, model_id, "
    "fallback_used, prompt_tokens, completion_tokens, latency_ms, "
    "error_code, error_message, memory_trace_json"
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-(?:proj-|ant-|or-v1-)?[A-Za-z0-9_\-]{12,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)((?:api[_-]?key|token|secret|password|passwd|authorization)\s*[:=]\s*['\"]?)"
            r"[^\s'\",;}{]{6,}"
        ),
        r"\1[REDACTED]",
    ),
)


def sanitize_text(text: str) -> str:
    """Scrub secret-like tokens/keys from text before exposing in Turn Traces or logs."""
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def sanitize_value(value: Any) -> Any:
    """Recursively sanitize strings inside JSON-like structures."""
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        mapping = cast(dict[Any, Any], value)
        return {str(k): sanitize_value(v) for k, v in mapping.items()}
    if isinstance(value, list):
        items = cast(list[Any], value)
        return [sanitize_value(item) for item in items]
    return value


class StructuredTraceLogger:
    """Mirrors sanitized Turn Trace lifecycle events to stdout and an optional rotating file."""

    def __init__(
        self,
        log_file: Path | None = None,
        *,
        to_file: bool = True,
        level: str = "INFO",
        max_bytes: int = _TRACE_LOG_MAX_BYTES,
        backup_count: int = _TRACE_LOG_BACKUP_COUNT,
    ) -> None:
        self._log_file = log_file if to_file else None
        self._file_handler: RotatingFileHandler | None = None
        resolved_level = getattr(logging, level.upper(), logging.INFO)
        _TRACE_LOGGER.setLevel(resolved_level)
        existing_stdout = next(
            (h for h in _TRACE_LOGGER.handlers if h.get_name() == "purrcy_trace_stdout"),
            None,
        )
        if existing_stdout is None:
            stdout_handler = logging.StreamHandler(sys.stdout)
            stdout_handler.set_name("purrcy_trace_stdout")
            stdout_handler.setFormatter(logging.Formatter("%(message)s"))
            _TRACE_LOGGER.addHandler(stdout_handler)
            _TRACE_LOGGER.propagate = False
        elif isinstance(existing_stdout, logging.StreamHandler):
            existing_stdout.stream = sys.stdout

        if self._log_file is not None:
            self._log_file.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                self._log_file,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
            )
            handler.setFormatter(logging.Formatter("%(message)s"))
            self._file_handler = handler

    @property
    def log_file(self) -> Path | None:
        return self._log_file

    def close(self) -> None:
        if self._file_handler is not None:
            self._file_handler.close()
            self._file_handler = None

    def emit(self, event_type: str, **fields: Any) -> dict[str, Any]:
        """Sanitize and emit a single structured JSON trace event."""
        record: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(),
            "event": event_type,
        }
        for key, value in fields.items():
            record[key] = sanitize_value(value)

        line = json.dumps(record, sort_keys=True, separators=(",", ":"))
        _TRACE_LOGGER.info(line)

        if self._file_handler is not None:
            log_record = _TRACE_LOGGER.makeRecord(
                _TRACE_LOGGER.name,
                logging.INFO,
                __file__,
                0,
                line,
                (),
                None,
            )
            self._file_handler.emit(log_record)

        return record


def parse_browser_meta_json(raw: Any) -> BrowserToolRunMeta | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    sanitized = sanitize_text(raw)
    try:
        parsed = json.loads(sanitized)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    try:
        return BrowserToolRunMeta.model_validate(sanitize_value(parsed))
    except Exception:
        return None


def _parse_memory_trace(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    sanitized = sanitize_text(raw)
    try:
        parsed = json.loads(sanitized)
    except json.JSONDecodeError:
        return {"raw": sanitized}
    if isinstance(parsed, dict):
        return cast(dict[str, Any], sanitize_value(parsed))
    return {"value": sanitize_value(parsed)}


class TurnTraceService:
    """Read sanitized Turn Traces and enforce configurable trace retention pruning."""

    def __init__(
        self,
        db: Database,
        trace_logger: StructuredTraceLogger | None = None,
        *,
        browser_traces_dir: Path | None = None,
        screenshot_retention_days: int = 7,
        screenshot_max_mb: int = 250,
    ) -> None:
        self._db = db
        self._logger = trace_logger
        self._browser_traces_dir = browser_traces_dir
        self._screenshot_retention_days = screenshot_retention_days
        self._screenshot_max_mb = screenshot_max_mb

    async def get_trace(self, turn_id: str) -> TurnTraceResponse | None:
        """Fetch a single sanitized Turn Trace with its ordered Tool Runs."""
        cursor = await self._db.connection.execute(
            f"SELECT {_TURN_TRACE_COLUMNS} FROM turns WHERE turn_id = ?",
            (turn_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return None
        return await self._hydrate_trace(row)

    async def list_recent_traces(
        self,
        *,
        limit: int = 3,
        turn_id: str | None = None,
    ) -> list[TurnTraceResponse]:
        """Fetch recent sanitized Turn Traces (or a specific turn_id)."""
        if turn_id is not None and turn_id.strip():
            single = await self.get_trace(turn_id.strip())
            return [] if single is None else [single]

        bounded_limit = max(1, min(20, limit))
        cursor = await self._db.connection.execute(
            f"SELECT {_TURN_TRACE_COLUMNS} FROM turns ORDER BY started_at DESC LIMIT ?",
            (bounded_limit,),
        )
        rows = list(await cursor.fetchall())
        await cursor.close()

        traces: list[TurnTraceResponse] = []
        for row in rows:
            traces.append(await self._hydrate_trace(row))
        return traces

    async def _hydrate_trace(self, row: Any) -> TurnTraceResponse:
        tid = str(row["turn_id"])
        tr_cursor = await self._db.connection.execute(
            """
            SELECT tool_run_id, ordinal, tool_name, args_json, approval_status, approval_id,
                   exit_code, duration_ms, output_text, truncated, created_at, browser_meta_json,
                   screenshot_meta_json, approval_origin, approval_reason, device_id
            FROM tool_runs
            WHERE turn_id = ?
            ORDER BY ordinal ASC
            """,
            (tid,),
        )
        tool_rows = list(await tr_cursor.fetchall())
        await tr_cursor.close()

        tool_runs = [
            ToolRunTraceItem(
                tool_run_id=str(tr["tool_run_id"]),
                ordinal=int(tr["ordinal"]),
                tool_name=str(tr["tool_name"]),
                args_json=sanitize_text(str(tr["args_json"])),
                approval_status=cast(
                    Literal["auto", "approved", "rejected", "expired"],
                    str(tr["approval_status"]),
                ),
                approval_origin=(
                    None
                    if tr["approval_origin"] is None
                    else cast(ApprovalOrigin, str(tr["approval_origin"]))
                ),
                approval_reason=(
                    None
                    if tr["approval_reason"] is None
                    else sanitize_text(str(tr["approval_reason"]))
                ),
                approval_id=None if tr["approval_id"] is None else str(tr["approval_id"]),
                device_id=None if tr["device_id"] is None else str(tr["device_id"]),
                exit_code=None if tr["exit_code"] is None else int(tr["exit_code"]),
                duration_ms=None if tr["duration_ms"] is None else int(tr["duration_ms"]),
                output_text=(
                    None if tr["output_text"] is None else sanitize_text(str(tr["output_text"]))
                ),
                truncated=bool(tr["truncated"]),
                created_at=str(tr["created_at"]),
                browser_meta=parse_browser_meta_json(tr["browser_meta_json"]),
                screenshot=parse_screenshot_meta_json(
                    tr["screenshot_meta_json"],
                    tool_run_id=str(tr["tool_run_id"]),
                    traces_dir=self._browser_traces_dir,
                ),
            )
            for tr in tool_rows
        ]

        return TurnTraceResponse(
            turn_id=tid,
            status=cast(
                Literal["running", "completed", "cancelled", "error", "backgrounded"],
                str(row["status"]),
            ),
            started_at=str(row["started_at"]),
            completed_at=None if row["completed_at"] is None else str(row["completed_at"]),
            model_provider=(None if row["model_provider"] is None else str(row["model_provider"])),
            model_id=None if row["model_id"] is None else str(row["model_id"]),
            fallback_used=bool(row["fallback_used"]),
            prompt_tokens=None if row["prompt_tokens"] is None else int(row["prompt_tokens"]),
            completion_tokens=(
                None if row["completion_tokens"] is None else int(row["completion_tokens"])
            ),
            latency_ms=None if row["latency_ms"] is None else int(row["latency_ms"]),
            error_code=None if row["error_code"] is None else str(row["error_code"]),
            error_message=(
                None if row["error_message"] is None else sanitize_text(str(row["error_message"]))
            ),
            memory_trace=_parse_memory_trace(row["memory_trace_json"]),
            tool_runs=tool_runs,
        )

    async def prune_expired_traces(
        self,
        retention_days: int,
        *,
        now: datetime | None = None,
    ) -> int:
        """Prune expired Turn Trace diagnostic fields and Tool Runs without deleting Timeline data.

        Returns the number of turns whose trace data was pruned. When ``retention_days <= 0``,
        traces are kept forever and ``0`` is returned.
        """
        reference = now if now is not None else datetime.now(UTC)

        if self._browser_traces_dir is not None:
            pruned_screenshots = prune_browser_trace_screenshots(
                self._browser_traces_dir,
                retention_days=self._screenshot_retention_days,
                max_mb=self._screenshot_max_mb,
                now=reference,
            )
            if pruned_screenshots > 0 and self._logger is not None:
                self._logger.emit(
                    "browser_screenshots.pruned",
                    pruned_count=pruned_screenshots,
                    retention_days=self._screenshot_retention_days,
                    max_mb=self._screenshot_max_mb,
                )

        if retention_days <= 0:
            return 0

        cutoff = (reference - timedelta(days=retention_days)).isoformat()

        cursor = await self._db.connection.execute(
            """
            SELECT t.turn_id
            FROM turns t
            WHERE t.status != 'running'
              AND COALESCE(t.completed_at, t.started_at) < ?
              AND (
                  t.model_provider IS NOT NULL
                  OR t.model_id IS NOT NULL
                  OR t.fallback_used != 0
                  OR t.prompt_tokens IS NOT NULL
                  OR t.completion_tokens IS NOT NULL
                  OR t.latency_ms IS NOT NULL
                  OR t.error_code IS NOT NULL
                  OR t.error_message IS NOT NULL
                  OR t.memory_trace_json IS NOT NULL
                  OR EXISTS (SELECT 1 FROM tool_runs tr WHERE tr.turn_id = t.turn_id)
              )
            """,
            (cutoff,),
        )
        expired_ids = [str(row["turn_id"]) for row in await cursor.fetchall()]
        await cursor.close()

        if not expired_ids:
            return 0

        for start in range(0, len(expired_ids), _PRUNE_BATCH_SIZE):
            batch = expired_ids[start : start + _PRUNE_BATCH_SIZE]
            placeholders = ",".join("?" for _ in batch)
            await self._db.connection.execute(
                f"DELETE FROM tool_runs WHERE turn_id IN ({placeholders})",
                batch,
            )
            await self._db.connection.execute(
                f"""
                UPDATE turns
                SET model_provider = NULL,
                    model_id = NULL,
                    fallback_used = 0,
                    prompt_tokens = NULL,
                    completion_tokens = NULL,
                    latency_ms = NULL,
                    error_code = NULL,
                    error_message = NULL,
                    memory_trace_json = NULL
                WHERE turn_id IN ({placeholders})
                """,
                batch,
            )
        await self._db.connection.commit()

        if self._logger is not None:
            self._logger.emit(
                "traces.pruned",
                pruned_turn_count=len(expired_ids),
                retention_days=retention_days,
                cutoff=cutoff,
            )

        return len(expired_ids)
