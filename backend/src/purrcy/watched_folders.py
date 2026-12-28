"""Allowlisted Linux watched-folder scanner for event-triggered Routines (ADR-0024)."""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import logging
from pathlib import Path

from purrcy.routines import RoutineService

logger = logging.getLogger(__name__)
_DEFAULT_POLL_INTERVAL_SECONDS = 3.0


class WatchedFolderService:
    """Monitors allowlisted directories configured on enabled watched-folder Routines."""

    def __init__(
        self,
        routines: RoutineService,
        *,
        poll_interval_seconds: float = _DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> None:
        self._routines = routines
        self._poll_interval = poll_interval_seconds
        self._seen: dict[str, set[tuple[str, int, int]]] = {}
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        await self._seed_baselines()
        self._task = asyncio.create_task(self._loop(), name="purrcy-watched-folders")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def _seed_baselines(self) -> None:
        routines = await self._routines.list()
        for routine in routines:
            trig = routine.watched_folder_trigger
            if trig is None or not routine.enabled:
                continue
            self._seen[routine.id] = self._snapshot_dir(trig.path, trig.glob_pattern)

    async def scan_once(self) -> int:
        """Scan all enabled watched-folder Routines once and fire on newly dropped files."""
        routines = await self._routines.list()
        active_ids: set[str] = set()
        triggered = 0
        for routine in routines:
            trig = routine.watched_folder_trigger
            if trig is None or not routine.enabled:
                continue
            active_ids.add(routine.id)
            current = self._snapshot_dir(trig.path, trig.glob_pattern)
            if routine.id not in self._seen:
                # First observation of a newly created Routine: treat existing files as baseline.
                self._seen[routine.id] = current
                continue
            previous = self._seen[routine.id]
            new_entries = sorted(current - previous)
            self._seen[routine.id] = current
            for file_path_str, _mtime_ns, _size in new_entries:
                fired = await self._routines.on_watched_folder_file(
                    routine_id=routine.id,
                    file_path=Path(file_path_str),
                )
                if fired:
                    triggered += 1
        for stale_id in list(self._seen):
            if stale_id not in active_ids:
                self._seen.pop(stale_id, None)
        return triggered

    def _snapshot_dir(self, raw_path: str, glob_pattern: str) -> set[tuple[str, int, int]]:
        folder = Path(raw_path).expanduser()
        if not folder.is_dir():
            return set()
        entries: set[tuple[str, int, int]] = set()
        try:
            for item in folder.iterdir():
                if not item.is_file():
                    continue
                if glob_pattern and not fnmatch.fnmatch(item.name, glob_pattern):
                    continue
                try:
                    stat = item.stat()
                except OSError:
                    continue
                entries.add((str(item), stat.st_mtime_ns, stat.st_size))
        except OSError:
            return set()
        return entries

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._poll_interval)
                await self.scan_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("WatchedFolderService scan failed")
