"""WorkstationTools: local filesystem, shell subprocess, and Turn Trace tools."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
from collections.abc import Callable
from pathlib import Path
from typing import Any

from purrcy.db import Database
from purrcy.tools.registry import ToolCallContext, package_tool_output
from purrcy.tools.schemas import (
    SHELL_DEFAULT_TIMEOUT_SECONDS,
    SHELL_MAX_TIMEOUT_SECONDS,
    ToolExecutionResult,
)
from purrcy.traces import TurnTraceService

WORKSTATION_TOOL_NAMES: frozenset[str] = frozenset(
    {"file_read", "file_list", "turn_trace_read", "file_write", "shell_run"}
)


def _signal_process_group(pid: int, sig: signal.Signals) -> None:
    """Send a signal to the subprocess group; ignore if already gone."""
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(pid, sig)


class WorkstationTools:
    """Deep tool-family module for local workstation files, shell, and Turn Traces."""

    def __init__(
        self,
        *,
        db: Database,
        resolve_path: Callable[[str], Path],
        get_default_working_dir: Callable[[], Path],
    ) -> None:
        self._db = db
        self._resolve_path = resolve_path
        self._get_default_working_dir = get_default_working_dir

    def can_handle(self, tool_name: str) -> bool:
        return tool_name in WORKSTATION_TOOL_NAMES

    async def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        if tool_name == "file_read":
            return await self._file_read(args, ctx.started)
        if tool_name == "file_list":
            return await self._file_list(args, ctx.started)
        if tool_name == "turn_trace_read":
            return await self._turn_trace_read(args, ctx.started)
        if tool_name == "file_write":
            return await self._file_write(args, ctx.started)
        return await self._shell_run(args, ctx.started)

    async def _file_read(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        raw_path = str(args.get("path", "")).strip()
        if not raw_path:
            return package_tool_output(
                "Error: 'path' is required.", ok=False, exit_code=None, started=started
            )
        target = self._resolve_path(raw_path)
        if not target.exists():
            return package_tool_output(
                f"Error: File not found: {target}", ok=False, exit_code=None, started=started
            )
        if not target.is_file():
            return package_tool_output(
                f"Error: Path is not a file: {target}", ok=False, exit_code=None, started=started
            )

        start_line = args.get("start_line")
        end_line = args.get("end_line")
        try:
            text = await asyncio.to_thread(target.read_text, encoding="utf-8", errors="replace")
        except OSError as exc:
            return package_tool_output(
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
            body = "\n".join(
                f"{idx}: {line}" for idx, line in enumerate(selected, start=start_idx)
            )

        header = f"File: {target} (lines {start_idx}-{end_idx} of {total_lines})"
        combined = f"{header}\n{body}" if body else header
        return package_tool_output(combined, ok=True, exit_code=0, started=started)

    async def _file_list(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        raw_path = str(args.get("path", ".")).strip() or "."
        pattern = args.get("glob")
        target = self._resolve_path(raw_path)
        if not target.exists():
            return package_tool_output(
                f"Error: Directory not found: {target}", ok=False, exit_code=None, started=started
            )
        if not target.is_dir():
            return package_tool_output(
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
            return package_tool_output(
                f"Error listing {target}: {exc}", ok=False, exit_code=None, started=started
            )

        header = f"Directory: {target} ({len(entries)} entries)"
        combined = f"{header}\n" + "\n".join(entries) if entries else f"{header}\n(empty)"
        return package_tool_output(combined, ok=True, exit_code=0, started=started)

    async def _turn_trace_read(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        raw_limit = args.get("limit", 3)
        limit = max(1, min(20, int(raw_limit) if isinstance(raw_limit, int) else 3))
        raw_turn_id = args.get("turn_id")
        turn_id = (
            raw_turn_id.strip() if isinstance(raw_turn_id, str) and raw_turn_id.strip() else None
        )

        service = TurnTraceService(self._db)
        trace_models = await service.list_recent_traces(limit=limit, turn_id=turn_id)

        traces: list[dict[str, Any]] = []
        for trace in trace_models:
            tool_runs = [
                {
                    "ordinal": tr.ordinal,
                    "tool_name": tr.tool_name,
                    "args": tr.args_json,
                    "approval_status": tr.approval_status,
                    "exit_code": tr.exit_code,
                    "duration_ms": tr.duration_ms,
                    "output_preview": (tr.output_text or "")[:512],
                    "truncated": tr.truncated,
                    "created_at": tr.created_at,
                }
                for tr in trace.tool_runs
            ]
            traces.append(
                {
                    "turn_id": trace.turn_id,
                    "status": trace.status,
                    "started_at": trace.started_at,
                    "completed_at": trace.completed_at,
                    "model_provider": trace.model_provider,
                    "model_id": trace.model_id,
                    "fallback_used": trace.fallback_used,
                    "prompt_tokens": trace.prompt_tokens,
                    "completion_tokens": trace.completion_tokens,
                    "latency_ms": trace.latency_ms,
                    "error_code": trace.error_code,
                    "error_message": trace.error_message,
                    "memory_trace": trace.memory_trace,
                    "tool_runs": tool_runs,
                }
            )

        payload = json.dumps({"traces": traces}, indent=2)
        return package_tool_output(payload, ok=True, exit_code=0, started=started)

    async def _file_write(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        raw_path = str(args.get("path", "")).strip()
        if not raw_path:
            return package_tool_output(
                "Error: 'path' is required.", ok=False, exit_code=None, started=started
            )
        content = args.get("content")
        if not isinstance(content, str):
            return package_tool_output(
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
            return package_tool_output(
                f"Error writing {target}: {exc}", ok=False, exit_code=None, started=started
            )

        return package_tool_output(
            f"Wrote {written} bytes to {target}", ok=True, exit_code=0, started=started
        )

    async def _shell_run(self, args: dict[str, Any], started: float) -> ToolExecutionResult:
        command = str(args.get("command", "")).strip()
        if not command:
            return package_tool_output(
                "Error: 'command' is required.", ok=False, exit_code=None, started=started
            )

        raw_cwd = args.get("working_dir")
        cwd = (
            self._resolve_path(raw_cwd.strip())
            if isinstance(raw_cwd, str) and raw_cwd.strip()
            else self._get_default_working_dir()
        )
        if not cwd.exists() or not cwd.is_dir():
            return package_tool_output(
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
            return package_tool_output(
                output,
                ok=(exit_code == 0),
                exit_code=exit_code,
                started=started,
            )
        except TimeoutError:
            await _cleanup_group()
            return package_tool_output(
                f"Error: Command timed out after {timeout:g}s and process group was terminated.",
                ok=False,
                exit_code=-1,
                started=started,
            )
        except asyncio.CancelledError:
            await _cleanup_group()
            raise
