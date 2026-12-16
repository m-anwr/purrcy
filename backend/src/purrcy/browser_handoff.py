"""Injectable headed browser launcher seam and `purrcy browser login` orchestration."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from purrcy.browser_runtime import BrowserChannel
from purrcy.config import HostConfig
from purrcy.mcp_client import build_sanitized_mcp_env
from purrcy.paths import HostPaths

CLI_LOGIN_LEASE_OWNER = "cli:login"

_DISPLAY_ENV_KEYS: tuple[str, ...] = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "DBUS_SESSION_BUS_ADDRESS",
    "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP",
)


class DisplayUnavailableError(RuntimeError):
    """Raised when a headed workstation browser cannot be launched (e.g. no graphical display)."""


@runtime_checkable
class HeadedBrowserProcess(Protocol):
    """Handle to a launched headed workstation browser process."""

    @property
    def is_running(self) -> bool: ...

    async def wait(self) -> int: ...

    async def terminate(self) -> None: ...


@runtime_checkable
class HeadedBrowserLauncher(Protocol):
    """Injectable Host Node seam for launching a headed browser on the Browser Profile."""

    async def launch(
        self,
        *,
        profile_dir: Path,
        url: str | None,
        channel: BrowserChannel,
        browsers_dir: Path,
        env: Mapping[str, str] | None = None,
    ) -> HeadedBrowserProcess: ...


class _SubprocessHeadedBrowserProcess:
    """Real asyncio subprocess wrapper for a headed Chromium/Chrome/Edge window."""

    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self._proc = proc

    @property
    def is_running(self) -> bool:
        return self._proc.returncode is None

    async def wait(self) -> int:
        return await self._proc.wait()

    async def terminate(self) -> None:
        if self._proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError, OSError):
            self._proc.terminate()
        try:
            await asyncio.wait_for(self._proc.wait(), timeout=3.0)
            return
        except TimeoutError:
            pass
        with contextlib.suppress(ProcessLookupError, OSError):
            self._proc.kill()
        with contextlib.suppress(TimeoutError, OSError):
            await asyncio.wait_for(self._proc.wait(), timeout=2.0)


def _find_managed_chromium_executable(browsers_dir: Path, platform_name: str) -> Path | None:
    if not browsers_dir.is_dir():
        return None
    if platform_name.startswith("win"):
        patterns = ("chromium-*/chrome-win*/chrome.exe",)
    elif platform_name == "darwin":
        patterns = ("chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",)
    else:
        patterns = (
            "chromium-*/chrome-linux/chrome",
            "chromium-*/chrome-linux64/chrome",
        )
    for pattern in patterns:
        matches = sorted(browsers_dir.glob(pattern), reverse=True)
        for candidate in matches:
            if candidate.is_file():
                return candidate
    return None


def _resolve_browser_executable(
    channel: BrowserChannel,
    browsers_dir: Path,
    *,
    platform_name: str,
    which: Callable[[str], str | None],
) -> str | None:
    if channel == "chrome":
        for name in ("google-chrome", "google-chrome-stable", "chrome"):
            found = which(name)
            if found:
                return found
        if platform_name == "darwin":
            mac_chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
            if mac_chrome.is_file():
                return str(mac_chrome)
        return None

    if channel == "msedge":
        for name in ("microsoft-edge", "microsoft-edge-stable", "msedge"):
            found = which(name)
            if found:
                return found
        if platform_name == "darwin":
            mac_edge = Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
            if mac_edge.is_file():
                return str(mac_edge)
        return None

    managed = _find_managed_chromium_executable(browsers_dir, platform_name)
    if managed is not None:
        return str(managed)
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = which(name)
        if found:
            return found
    return None


class ProductionHeadedBrowserLauncher:
    """Production headed workstation browser launcher against Purrcy's Browser Profile."""

    def __init__(
        self,
        *,
        platform_name: str | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> None:
        self._platform_name = platform_name or sys.platform
        self._which = shutil.which if which is None else which

    async def launch(
        self,
        *,
        profile_dir: Path,
        url: str | None,
        channel: BrowserChannel,
        browsers_dir: Path,
        env: Mapping[str, str] | None = None,
    ) -> HeadedBrowserProcess:
        source_env = os.environ if env is None else env
        if self._platform_name.startswith("linux"):
            has_display = bool(
                (source_env.get("DISPLAY") or "").strip()
                or (source_env.get("WAYLAND_DISPLAY") or "").strip()
            )
            if not has_display:
                raise DisplayUnavailableError(
                    "No graphical display is available on the workstation "
                    "(DISPLAY and WAYLAND_DISPLAY are unset). Unlock or attach a display and retry."
                )

        executable = _resolve_browser_executable(
            channel,
            browsers_dir,
            platform_name=self._platform_name,
            which=self._which,
        )
        if executable is None:
            raise DisplayUnavailableError(
                f"Could not locate a browser executable for channel '{channel}'. "
                "Run 'purrcy browser install' and retry."
            )

        profile_dir.mkdir(parents=True, exist_ok=True)
        if not self._platform_name.startswith("win"):
            with contextlib.suppress(OSError):
                os.chmod(profile_dir, 0o700)

        child_env = build_sanitized_mcp_env(source_env, playwright_browsers_dir=browsers_dir)
        for key in _DISPLAY_ENV_KEYS:
            val = source_env.get(key)
            if val:
                child_env[key] = val

        argv = [
            executable,
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if url and url.strip():
            argv.append(url.strip())

        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=child_env,
            )
        except OSError as exc:
            raise DisplayUnavailableError(
                f"Failed to launch headed workstation browser: {exc}"
            ) from exc

        return _SubprocessHeadedBrowserProcess(proc)


@dataclass(frozen=True, slots=True)
class FakeHeadedLaunchCall:
    profile_dir: Path
    url: str | None
    channel: BrowserChannel
    browsers_dir: Path


class FakeHeadedBrowserProcess:
    """Deterministic offline test double for a headed workstation browser window."""

    def __init__(self, *, auto_close_after_seconds: float | None = None) -> None:
        self._closed = asyncio.Event()
        self._returncode: int | None = None
        self.terminated = False
        self._auto_close_task: asyncio.Task[None] | None = None
        if auto_close_after_seconds is not None:

            async def _auto_close() -> None:
                await asyncio.sleep(auto_close_after_seconds)
                self.close_window()

            self._auto_close_task = asyncio.create_task(_auto_close())

    @property
    def is_running(self) -> bool:
        return self._returncode is None

    def close_window(self, returncode: int = 0) -> None:
        """Simulate the user closing the headed browser window."""
        if self._returncode is None:
            self._returncode = returncode
            self._closed.set()

    async def wait(self) -> int:
        await self._closed.wait()
        return 0 if self._returncode is None else self._returncode

    async def terminate(self) -> None:
        self.terminated = True
        if self._auto_close_task is not None and not self._auto_close_task.done():
            self._auto_close_task.cancel()
        if self._returncode is None:
            self._returncode = -15
            self._closed.set()


class FakeHeadedBrowserLauncher:
    """Deterministic offline test double for HeadedBrowserLauncher."""

    def __init__(
        self,
        *,
        fail_with_error: str | None = None,
        auto_close_after_seconds: float | None = None,
    ) -> None:
        self.fail_with_error = fail_with_error
        self.auto_close_after_seconds = auto_close_after_seconds
        self.queued_errors: list[str] = []
        self.launches: list[FakeHeadedLaunchCall] = []
        self.processes: list[FakeHeadedBrowserProcess] = []

    def queue_error(self, message: str) -> None:
        self.queued_errors.append(message)

    @property
    def latest_process(self) -> FakeHeadedBrowserProcess | None:
        return self.processes[-1] if self.processes else None

    async def launch(
        self,
        *,
        profile_dir: Path,
        url: str | None,
        channel: BrowserChannel,
        browsers_dir: Path,
        env: Mapping[str, str] | None = None,
    ) -> FakeHeadedBrowserProcess:
        del env
        if self.queued_errors:
            raise DisplayUnavailableError(self.queued_errors.pop(0))
        if self.fail_with_error is not None:
            raise DisplayUnavailableError(self.fail_with_error)
        self.launches.append(
            FakeHeadedLaunchCall(
                profile_dir=profile_dir,
                url=url,
                channel=channel,
                browsers_dir=browsers_dir,
            )
        )
        proc = FakeHeadedBrowserProcess(auto_close_after_seconds=self.auto_close_after_seconds)
        self.processes.append(proc)
        return proc


@dataclass(frozen=True, slots=True)
class BrowserLoginResult:
    ok: bool
    profile_dir: Path
    message: str


AdminRequestFn = Callable[[Path, dict[str, Any]], dict[str, Any]]


async def run_browser_login(
    paths: HostPaths,
    config: HostConfig,
    *,
    url: str | None = None,
    launcher: HeadedBrowserLauncher | None = None,
    env: Mapping[str, str] | None = None,
    admin_request_fn: AdminRequestFn | None = None,
) -> BrowserLoginResult:
    """Acquire exclusive browser lease, open headed Browser Profile, and release on close."""
    if not config.browser.enabled:
        return BrowserLoginResult(
            ok=False,
            profile_dir=paths.browser_profile_dir,
            message="Browser automation is disabled in config.toml.",
        )

    if admin_request_fn is None:
        from purrcy.admin_ipc import send_admin_request

        admin_fn: AdminRequestFn = send_admin_request
    else:
        admin_fn = admin_request_fn
    resolved_launcher = ProductionHeadedBrowserLauncher() if launcher is None else launcher

    lease_acquired_via_host = False
    if paths.admin_sock.exists():
        try:
            resp = await asyncio.to_thread(
                admin_fn,
                paths.admin_sock,
                {
                    "action": "browser.lease.acquire",
                    "owner": CLI_LOGIN_LEASE_OWNER,
                    "stop_headless": True,
                },
            )
        except Exception as exc:
            return BrowserLoginResult(
                ok=False,
                profile_dir=paths.browser_profile_dir,
                message=f"Failed to coordinate browser lease with Host Node: {exc}",
            )
        if not resp.get("ok"):
            err = str(resp.get("error") or "Browser lease is currently held by an active task.")
            return BrowserLoginResult(
                ok=False,
                profile_dir=paths.browser_profile_dir,
                message=err,
            )
        lease_acquired_via_host = True

    try:
        try:
            proc = await resolved_launcher.launch(
                profile_dir=paths.browser_profile_dir,
                url=url,
                channel=config.browser.channel,
                browsers_dir=paths.playwright_browsers_dir,
                env=env,
            )
        except DisplayUnavailableError as exc:
            return BrowserLoginResult(
                ok=False,
                profile_dir=paths.browser_profile_dir,
                message=str(exc),
            )

        try:
            await proc.wait()
        except asyncio.CancelledError:
            await proc.terminate()
            raise

        return BrowserLoginResult(
            ok=True,
            profile_dir=paths.browser_profile_dir,
            message=(
                f"Browser login session closed; cookies saved in Browser Profile "
                f"{paths.browser_profile_dir}"
            ),
        )
    finally:
        if lease_acquired_via_host:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(
                    admin_fn,
                    paths.admin_sock,
                    {
                        "action": "browser.lease.release",
                        "owner": CLI_LOGIN_LEASE_OWNER,
                    },
                )
