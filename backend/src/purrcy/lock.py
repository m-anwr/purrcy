"""Exclusive single-instance file lock using Linux flock."""

from __future__ import annotations

import fcntl
import os
from pathlib import Path


class InstanceLockError(RuntimeError):
    """Raised when another Host Node instance already holds the lockfile."""


class InstanceLock:
    """Non-blocking exclusive flock wrapper for Host Node single-instance safety."""

    def __init__(self, lock_path: Path) -> None:
        self._lock_path = lock_path
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise InstanceLockError(
                "Another Purrcy Host Node instance is already running "
                f"(lock held: {self._lock_path})"
            ) from exc
        except OSError:
            os.close(fd)
            raise
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
