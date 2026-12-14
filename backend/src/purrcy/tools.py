"""Minimal v1 local workstation tool runner, schemas, and capability-tier policy."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import signal
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from purrcy.config import ToolsConfig
from purrcy.db import Database

LLM_OUTPUT_MAX_BYTES = 16 * 1024  # 16 KB head+tail returned to LLM
DB_OUTPUT_MAX_BYTES = 64 * 1024  # 64 KB retained in tool_runs table
SHELL_DEFAULT_TIMEOUT_SECONDS = 30
SHELL_MAX_TIMEOUT_SECONDS = 120
MAX_TOOL_ITERATIONS = 10
APPROVAL_TIMEOUT_SECONDS = 300.0  # 5 minutes

READ_ONLY_TOOLS: frozenset[str] = frozenset({"file_read", "file_list", "turn_trace_read"})
SIDE_EFFECT_TOOLS: frozenset[str] = frozenset({"file_write", "shell_run"})
ALL_TOOL_NAMES: frozenset[str] = READ_ONLY_TOOLS | SIDE_EFFECT_TOOLS

_SHELL_METACHAR_RE = re.compile(r"[;&|`$><\n\r]")

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-+/=]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"), "[REDACTED]"),
    (
        re.compile(
            r"(?i)((?:api[_-]?key|token|secret|password|passwd|authorization)\s*[:=]\s*['\"]?)"
            r"[^\s'\",;}{]{6,}"
        ),
        r"\1[REDACTED]",
    ),
)

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "file_read",
            "description": (
                "Read a local text file from the workstation, optionally specifying an inclusive "
                "1-based line range. Read-only and runs autonomously."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "Absolute path or path relative to the default working directory."
                        ),
                    },
                    "start_line": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Optional 1-based starting line number (inclusive).",
                    },
                    "end_line": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Optional 1-based ending line number (inclusive).",
                    },
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "file_list",
            "description": (
                "List files and directories under a local path, optionally filtering with a glob "
                "pattern. Read-only and runs autonomously."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "Directory path (absolute or relative to the default working "
                            "directory). Defaults to '.'."
                        ),
                    },
                    "glob": {
                        "type": "string",
                        "description": "Optional glob pattern (e.g. '*.py' or '**/*.md').",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "turn_trace_read",
            "description": (
                "Inspect recent sanitized Turn Traces (status, latency, errors, and tool runs) "
                "to diagnose recent behavior. Never exposes secrets. Read-only and runs "
                "autonomously."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 20,
                        "description": "Number of recent Turns to return (default 5, max 20).",
                    },
                    "turn_id": {
                        "type": "string",
                        "description": "Optional specific turn_id to inspect.",
                    },
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "file_write",
            "description": (
                "Create or overwrite a local file on the workstation. Requires explicit user "
                "approval."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "Absolute path or path relative to the default working directory."
                        ),
                    },
                    "content": {
                        "type": "string",
                        "description": "Full UTF-8 text content to write to the file.",
                    },
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell_run",
            "description": (
                "Run a shell command on the Linux workstation. Requires explicit user approval "
                "unless it matches the user's safe-command allowlist."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The shell command to execute.",
                    },
                    "working_dir": {
                        "type": "string",
                        "description": (
                            "Optional working directory (absolute or relative to the default "
                            "working directory)."
                        ),
                    },
                    "timeout_seconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": SHELL_MAX_TIMEOUT_SECONDS,
                        "description": ("Execution timeout in seconds (default 30, max 120)."),
                    },
                },
                "required": ["command"],
            },
        },
    },
]


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    """Outcome of running a local tool with bounded outputs for LLM and DB persistence."""

    ok: bool
    llm_output: str
    db_output: str
    truncated: bool
    exit_code: int | None
    duration_ms: int


def sanitize_text(text: str) -> str:
    """Scrub secret-like tokens/keys from text before returning in Turn Traces."""
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def truncate_head_tail(text: str, max_bytes: int) -> tuple[str, bool]:
    """Truncate UTF-8 text keeping head and tail halves within max_bytes."""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text, False

    marker = "\n... [output truncated] ...\n"
    marker_bytes = len(marker.encode("utf-8"))
    budget = max(0, max_bytes - marker_bytes)
    head_budget = budget // 2
    tail_budget = budget - head_budget

    head = raw[:head_budget].decode("utf-8", errors="ignore")
    tail = raw[len(raw) - tail_budget :].decode("utf-8", errors="ignore") if tail_budget > 0 else ""
    return f"{head}{marker}{tail}", True


def is_shell_command_allowlisted(command: str, allowlist_prefixes: Sequence[str]) -> bool:
    """Return True iff command has no shell chaining/redirection metacharacters and matches
    a configured safe command prefix by shell tokens.
    """
    stripped = command.strip()
    if not stripped or not allowlist_prefixes:
        return False
    if _SHELL_METACHAR_RE.search(stripped):
        return False
    try:
        cmd_tokens = shlex.split(stripped)
    except ValueError:
        return False
    if not cmd_tokens:
        return False

    for raw_prefix in allowlist_prefixes:
        prefix_str = raw_prefix.strip()
        if not prefix_str or _SHELL_METACHAR_RE.search(prefix_str):
            continue
        try:
            prefix_tokens = shlex.split(prefix_str)
        except ValueError:
            continue
        if not prefix_tokens or len(cmd_tokens) < len(prefix_tokens):
            continue
        if cmd_tokens[: len(prefix_tokens)] == prefix_tokens:
            return True
    return False


def requires_approval(tool_name: str, args: dict[str, Any], config: ToolsConfig) -> bool:
    """Capability-tier Approval Gate policy: read-only auto-runs, side effects pause."""
    if tool_name in READ_ONLY_TOOLS:
        return False
    if tool_name == "shell_run":
        command = str(args.get("command", ""))
        return not is_shell_command_allowlisted(command, config.shell_allowlist_prefixes)
    return True


def build_approval_preview(tool_name: str, args: dict[str, Any]) -> tuple[str, str]:
    """Build (action_summary, monospace_detail) for the Floating Status Stage Approval Gate."""
    if tool_name == "shell_run":
        command = str(args.get("command", "")).strip()
        working_dir = str(args.get("working_dir", "")).strip()
        summary = f"Run shell command: {command[:80]}" if command else "Run shell command"
        lines = [f"$ {command}"]
        if working_dir:
            lines.insert(0, f"cwd: {working_dir}")
        detail, _ = truncate_head_tail("\n".join(lines), 4096)
        return summary, detail

    if tool_name == "file_write":
        path = str(args.get("path", "")).strip()
        content = str(args.get("content", ""))
        byte_len = len(content.encode("utf-8"))
        summary = (
            f"Write file {path} ({byte_len} bytes)" if path else f"Write file ({byte_len} bytes)"
        )
        preview, _ = truncate_head_tail(content, 4096)
        detail = f"path: {path}\n---\n{preview}" if path else preview
        return summary, detail

    summary = f"Run tool {tool_name}"
    detail, _ = truncate_head_tail(json.dumps(args, indent=2, sort_keys=True), 4096)
    return summary, detail


def _signal_process_group(pid: int, sig: signal.Signals) -> None:
    """Send a signal to the subprocess group; ignore if already gone."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pid, sig)


class LocalToolRunner:
    """Executes the 5 v1 local tools on the Host Node with bounded output and timeouts."""

    def __init__(self, db: Database, config: ToolsConfig) -> None:
        self._db = db
        self._config = config

    @property
    def default_working_dir(self) -> Path:
        configured = self._config.default_working_dir.strip()
        if configured:
            return Path(configured).expanduser().resolve()
        return Path.cwd().resolve()

    def _resolve_path(self, raw_path: str) -> Path:
        candidate = Path(raw_path).expanduser()
        if candidate.is_absolute():
            return candidate
        return (self.default_working_dir / candidate).resolve()

    def needs_approval(self, tool_name: str, args: dict[str, Any]) -> bool:
        return requires_approval(tool_name, args, self._config)

    async def execute(self, tool_name: str, args: dict[str, Any]) -> ToolExecutionResult:
        started = time.monotonic()
        if tool_name == "file_read":
            return await self._file_read(args, started)
        if tool_name == "file_list":
            return await self._file_list(args, started)
        if tool_name == "turn_trace_read":
            return await self._turn_trace_read(args, started)
        if tool_name == "file_write":
            return await self._file_write(args, started)
        if tool_name == "shell_run":
            return await self._shell_run(args, started)

        duration_ms = int((time.monotonic() - started) * 1000)
        msg = f"Unknown tool: {tool_name}"
        return ToolExecutionResult(
            ok=False,
            llm_output=msg,
            db_output=msg,
            truncated=False,
            exit_code=None,
            duration_ms=duration_ms,
        )

    def _package_output(
        self,
        raw_output: str,
        *,
        ok: bool,
        exit_code: int | None,
        started: float,
    ) -> ToolExecutionResult:
        duration_ms = int((time.monotonic() - started) * 1000)
        db_output, db_truncated = truncate_head_tail(raw_output, DB_OUTPUT_MAX_BYTES)
        llm_output, llm_truncated = truncate_head_tail(raw_output, LLM_OUTPUT_MAX_BYTES)
        return ToolExecutionResult(
            ok=ok,
            llm_output=llm_output,
            db_output=db_output,
            truncated=db_truncated or llm_truncated,
            exit_code=exit_code,
            duration_ms=duration_ms,
        )

    async def _file_read(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        raw_path = str(args.get("path", "")).strip()
        if not raw_path:
            return self._package_output(
                "Error: 'path' is required.", ok=False, exit_code=None, started=started
            )
        target = self._resolve_path(raw_path)
        if not target.exists():
            return self._package_output(
                f"Error: File not found: {target}", ok=False, exit_code=None, started=started
            )
        if not target.is_file():
            return self._package_output(
                f"Error: Path is not a file: {target}", ok=False, exit_code=None, started=started
            )

        start_line = args.get("start_line")
        end_line = args.get("end_line")
        try:
            text = await asyncio.to_thread(target.read_text, encoding="utf-8", errors="replace")
        except OSError as exc:
            return self._package_output(
                f"Error reading {target}: {exc}", ok=False, exit_code=None, started=started
            )

        lines = text.splitlines()
        total_lines = len(lines)
        start_idx = max(1, int(start_line)) if isinstance(start_line, int) else 1
        end_idx = min(total_lines, int(end_line)) if isinstance(end_line, int) else total_lines

        if start_idx > total_lines and total_lines > 0:
            body = ""
        else:
            selected = lines[start_idx - 1 : end_idx]
            body = "\n".join(f"{idx}: {line}" for idx, line in enumerate(selected, start=start_idx))

        header = f"File: {target} (lines {start_idx}-{end_idx} of {total_lines})"
        combined = f"{header}\n{body}" if body else header
        return self._package_output(combined, ok=True, exit_code=0, started=started)

    async def _file_list(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        raw_path = str(args.get("path", ".")).strip() or "."
        pattern = args.get("glob")
        target = self._resolve_path(raw_path)
        if not target.exists():
            return self._package_output(
                f"Error: Directory not found: {target}", ok=False, exit_code=None, started=started
            )
        if not target.is_dir():
            return self._package_output(
                f"Error: Path is not a directory: {target}",
                ok=False,
                exit_code=None,
                started=started,
            )

        def _collect() -> list[str]:
            if isinstance(pattern, str) and pattern.strip():
                matched = sorted(target.glob(pattern.strip()))
            else:
                matched = sorted(target.iterdir())
            entries: list[str] = []
            for entry in matched[:500]:
                rel = entry.relative_to(target)
                suffix = "/" if entry.is_dir() else ""
                entries.append(f"{rel}{suffix}")
            return entries

        try:
            entries = await asyncio.to_thread(_collect)
        except OSError as exc:
            return self._package_output(
                f"Error listing {target}: {exc}", ok=False, exit_code=None, started=started
            )

        header = f"Directory: {target} ({len(entries)} entries)"
        combined = f"{header}\n" + "\n".join(entries) if entries else f"{header}\n(empty)"
        return self._package_output(combined, ok=True, exit_code=0, started=started)

    async def _turn_trace_read(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        raw_limit = args.get("limit", 5)
        limit = max(1, min(20, int(raw_limit) if isinstance(raw_limit, int) else 5))
        turn_id = args.get("turn_id")

        if isinstance(turn_id, str) and turn_id.strip():
            cursor = await self._db.connection.execute(
                """
                SELECT turn_id, status, started_at, completed_at, model_provider, model_id,
                       fallback_used, prompt_tokens, completion_tokens, latency_ms,
                       error_code, error_message, memory_trace_json
                FROM turns
                WHERE turn_id = ?
                """,
                (turn_id.strip(),),
            )
        else:
            cursor = await self._db.connection.execute(
                """
                SELECT turn_id, status, started_at, completed_at, model_provider, model_id,
                       fallback_used, prompt_tokens, completion_tokens, latency_ms,
                       error_code, error_message, memory_trace_json
                FROM turns
                ORDER BY started_at DESC
                LIMIT ?
                """,
                (limit,),
            )
        turn_rows = list(await cursor.fetchall())
        await cursor.close()

        traces: list[dict[str, Any]] = []
        for row in turn_rows:
            tid = str(row["turn_id"])
            tr_cursor = await self._db.connection.execute(
                """
                SELECT ordinal, tool_name, args_json, approval_status, exit_code,
                       duration_ms, output_text, truncated, created_at
                FROM tool_runs
                WHERE turn_id = ?
                ORDER BY ordinal ASC
                """,
                (tid,),
            )
            tool_rows = list(await tr_cursor.fetchall())
            await tr_cursor.close()

            tool_runs = [
                {
                    "ordinal": int(tr["ordinal"]),
                    "tool_name": str(tr["tool_name"]),
                    "args": sanitize_text(str(tr["args_json"])),
                    "approval_status": str(tr["approval_status"]),
                    "exit_code": tr["exit_code"],
                    "duration_ms": tr["duration_ms"],
                    "output_preview": sanitize_text(str(tr["output_text"] or "")[:512]),
                    "truncated": bool(tr["truncated"]),
                    "created_at": str(tr["created_at"]),
                }
                for tr in tool_rows
            ]

            raw_memory_trace = row["memory_trace_json"]
            memory_trace: Any = None
            if isinstance(raw_memory_trace, str) and raw_memory_trace.strip():
                sanitized_mt = sanitize_text(raw_memory_trace)
                try:
                    memory_trace = json.loads(sanitized_mt)
                except json.JSONDecodeError:
                    memory_trace = sanitized_mt

            traces.append(
                {
                    "turn_id": tid,
                    "status": str(row["status"]),
                    "started_at": str(row["started_at"]),
                    "completed_at": row["completed_at"],
                    "model_provider": row["model_provider"],
                    "model_id": row["model_id"],
                    "fallback_used": bool(row["fallback_used"]),
                    "prompt_tokens": row["prompt_tokens"],
                    "completion_tokens": row["completion_tokens"],
                    "latency_ms": row["latency_ms"],
                    "error_code": row["error_code"],
                    "error_message": (
                        None
                        if row["error_message"] is None
                        else sanitize_text(str(row["error_message"]))
                    ),
                    "memory_trace": memory_trace,
                    "tool_runs": tool_runs,
                }
            )

        payload = json.dumps({"traces": traces}, indent=2)
        return self._package_output(payload, ok=True, exit_code=0, started=started)

    async def _file_write(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        raw_path = str(args.get("path", "")).strip()
        if not raw_path:
            return self._package_output(
                "Error: 'path' is required.", ok=False, exit_code=None, started=started
            )
        content = args.get("content")
        if not isinstance(content, str):
            return self._package_output(
                "Error: 'content' must be a string.", ok=False, exit_code=None, started=started
            )

        target = self._resolve_path(raw_path)

        def _write() -> int:
            target.parent.mkdir(parents=True, exist_ok=True)
            data = content.encode("utf-8")
            target.write_bytes(data)
            return len(data)

        try:
            written = await asyncio.to_thread(_write)
        except OSError as exc:
            return self._package_output(
                f"Error writing {target}: {exc}", ok=False, exit_code=None, started=started
            )

        return self._package_output(
            f"Wrote {written} bytes to {target}", ok=True, exit_code=0, started=started
        )

    async def _shell_run(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        command = str(args.get("command", "")).strip()
        if not command:
            return self._package_output(
                "Error: 'command' is required.", ok=False, exit_code=None, started=started
            )

        raw_cwd = args.get("working_dir")
        cwd = (
            self._resolve_path(str(raw_cwd).strip())
            if isinstance(raw_cwd, str) and raw_cwd.strip()
            else self.default_working_dir
        )
        if not cwd.exists() or not cwd.is_dir():
            return self._package_output(
                f"Error: Working directory not found: {cwd}",
                ok=False,
                exit_code=None,
                started=started,
            )

        raw_timeout = args.get("timeout_seconds", SHELL_DEFAULT_TIMEOUT_SECONDS)
        if isinstance(raw_timeout, (int, float)):
            timeout = max(0.1, min(float(SHELL_MAX_TIMEOUT_SECONDS), float(raw_timeout)))
        else:
            timeout = float(SHELL_DEFAULT_TIMEOUT_SECONDS)

        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )

        async def _cleanup_group() -> None:
            pgid = proc.pid
            _signal_process_group(pgid, signal.SIGTERM)
            with contextlib.suppress(TimeoutError, Exception):
                await asyncio.wait_for(proc.wait(), timeout=0.5)
            _signal_process_group(pgid, signal.SIGKILL)
            with contextlib.suppress(TimeoutError, Exception):
                await asyncio.wait_for(proc.wait(), timeout=0.5)

        try:
            stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            output = stdout_bytes.decode("utf-8", errors="replace")
            exit_code = proc.returncode if proc.returncode is not None else -1
            return self._package_output(
                output,
                ok=(exit_code == 0),
                exit_code=exit_code,
                started=started,
            )
        except TimeoutError:
            await _cleanup_group()
            return self._package_output(
                f"Error: Command timed out after {timeout:g}s and process group was terminated.",
                ok=False,
                exit_code=-1,
                started=started,
            )
        except asyncio.CancelledError:
            await _cleanup_group()
            raise
