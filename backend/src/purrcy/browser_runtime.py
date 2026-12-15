"""Cross-platform Playwright MCP browser runtime provisioning and profile management."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from purrcy.config import HostConfig
from purrcy.paths import HostPaths

PINNED_PLAYWRIGHT_MCP_VERSION = "0.0.68"
MIN_NODE_MAJOR = 20

BrowserStatusValue = Literal["ready", "not_installed", "running", "handed_off", "disabled"]
BrowserChannel = Literal["chromium", "chrome", "msedge"]


@dataclass(frozen=True, slots=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


CommandRunner = Callable[[list[str], Path | None, dict[str, str] | None], CommandResult]
WhichResolver = Callable[[str], str | None]


@dataclass(frozen=True, slots=True)
class BrowserInstallResult:
    ok: bool
    node_version: str | None
    playwright_mcp_version: str
    runtime_dir: Path
    browsers_dir: Path
    message: str
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class BrowserRuntimeStatus:
    status: BrowserStatusValue
    channel: BrowserChannel
    node_version: str | None
    playwright_mcp_version: str
    installed_playwright_mcp_version: str | None
    runtime_dir: str
    profile_dir: str
    profile_size_bytes: int
    active_lease_owner: str | None
    install_hint: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class BrowserProfileResetResult:
    ok: bool
    profile_dir: Path
    message: str


def _default_run_cmd(
    argv: list[str],
    cwd: Path | None,
    env: dict[str, str] | None,
) -> CommandResult:
    proc = subprocess.run(
        argv,
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return CommandResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def _parse_node_version(raw: str) -> tuple[str | None, int | None]:
    match = re.search(r"v?(\d+)\.(\d+)\.(\d+)", raw.strip())
    if not match:
        return None, None
    major = int(match.group(1))
    version_str = f"{match.group(1)}.{match.group(2)}.{match.group(3)}"
    return version_str, major


def _detect_node_version(
    *,
    which: WhichResolver,
    run_cmd: CommandRunner,
    env: Mapping[str, str] | None = None,
) -> tuple[str | None, str | None, int | None]:
    node_bin = which("node")
    if not node_bin:
        return None, None, None
    cmd_env = dict(env) if env is not None else None
    result = run_cmd([node_bin, "--version"], None, cmd_env)
    if result.returncode != 0:
        return node_bin, None, None
    version_str, major = _parse_node_version(result.stdout or result.stderr)
    return node_bin, version_str, major


def _read_installed_mcp_version(runtime_dir: Path) -> str | None:
    pkg_json = runtime_dir / "node_modules" / "@playwright" / "mcp" / "package.json"
    if not pkg_json.is_file():
        return None
    try:
        data = json.loads(pkg_json.read_text(encoding="utf-8"))
        version = data.get("version")
        return str(version) if isinstance(version, str) and version.strip() else None
    except Exception:
        return None


def playwright_mcp_binary(runtime_dir: Path, *, platform_name: str | None = None) -> Path | None:
    plat = platform_name or sys.platform
    bin_dir = runtime_dir / "node_modules" / ".bin"
    candidates = (
        ["playwright-mcp.cmd", "playwright-mcp"] if plat.startswith("win") else ["playwright-mcp"]
    )
    for name in candidates:
        candidate = bin_dir / name
        if candidate.is_file():
            return candidate
    return None


def _playwright_cli_binary(runtime_dir: Path, *, platform_name: str | None = None) -> Path | None:
    plat = platform_name or sys.platform
    bin_dir = runtime_dir / "node_modules" / ".bin"
    names = (
        ["playwright.cmd", "playwright-core.cmd", "playwright", "playwright-core"]
        if plat.startswith("win")
        else ["playwright", "playwright-core"]
    )
    for name in names:
        candidate = bin_dir / name
        if candidate.is_file():
            return candidate
    return None


def _has_managed_chromium(browsers_dir: Path) -> bool:
    if not browsers_dir.is_dir():
        return False
    try:
        for entry in browsers_dir.iterdir():
            if entry.is_dir() and entry.name.startswith("chromium"):
                return True
    except OSError:
        return False
    return False


def _dir_size_bytes(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    total = 0
    for root, _dirs, files in os.walk(directory):
        for fname in files:
            try:
                total += (Path(root) / fname).stat().st_size
            except OSError:
                continue
    return total


def _node_install_hint(platform_name: str) -> str:
    if platform_name.startswith("linux"):
        return (
            "Install Node.js 20+ (e.g. via nvm, fnm, or your distro package manager) "
            "and re-run 'purrcy browser install'."
        )
    if platform_name == "darwin":
        return (
            "Install Node.js 20+ (e.g. 'brew install node@22' or nvm) "
            "and re-run 'purrcy browser install'."
        )
    return "Install Node.js 20+ (https://nodejs.org/) and re-run 'purrcy browser install'."


def install_browser_runtime(
    paths: HostPaths,
    config: HostConfig,
    *,
    which: WhichResolver | None = None,
    run_cmd: CommandRunner | None = None,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
) -> BrowserInstallResult:
    """Install pinned @playwright/mcp and Playwright-managed Chromium under Purrcy's data dir."""
    which_fn = shutil.which if which is None else which
    runner = _default_run_cmd if run_cmd is None else run_cmd
    plat = platform_name or sys.platform
    base_env = dict(os.environ if env is None else env)

    node_bin, node_version, node_major = _detect_node_version(
        which=which_fn,
        run_cmd=runner,
        env=base_env,
    )
    if node_bin is None or node_major is None:
        return BrowserInstallResult(
            ok=False,
            node_version=node_version,
            playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
            runtime_dir=paths.browser_runtime_dir,
            browsers_dir=paths.playwright_browsers_dir,
            message="Node.js 20+ is required for browser automation, but 'node' was not found.",
            hint=_node_install_hint(plat),
        )
    if node_major < MIN_NODE_MAJOR:
        return BrowserInstallResult(
            ok=False,
            node_version=node_version,
            playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
            runtime_dir=paths.browser_runtime_dir,
            browsers_dir=paths.playwright_browsers_dir,
            message=(f"Node.js {MIN_NODE_MAJOR}+ is required, but found v{node_version}."),
            hint=_node_install_hint(plat),
        )

    npm_bin = which_fn("npm")
    if not npm_bin:
        return BrowserInstallResult(
            ok=False,
            node_version=node_version,
            playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
            runtime_dir=paths.browser_runtime_dir,
            browsers_dir=paths.playwright_browsers_dir,
            message="'npm' was not found alongside Node.js.",
            hint=_node_install_hint(plat),
        )

    paths.browser_runtime_dir.mkdir(parents=True, exist_ok=True)
    paths.playwright_browsers_dir.mkdir(parents=True, exist_ok=True)
    if not paths.browser_profile_dir.exists():
        paths.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        if not plat.startswith("win"):
            os.chmod(paths.browser_profile_dir, 0o700)

    install_env = dict(base_env)
    install_env["PLAYWRIGHT_BROWSERS_PATH"] = str(paths.playwright_browsers_dir)

    npm_argv = [
        npm_bin,
        "install",
        "--no-audit",
        "--no-fund",
        "--prefix",
        str(paths.browser_runtime_dir),
        f"@playwright/mcp@{PINNED_PLAYWRIGHT_MCP_VERSION}",
    ]
    npm_res = runner(npm_argv, paths.browser_runtime_dir, install_env)
    if npm_res.returncode != 0:
        err_detail = (npm_res.stderr or npm_res.stdout).strip()
        return BrowserInstallResult(
            ok=False,
            node_version=node_version,
            playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
            runtime_dir=paths.browser_runtime_dir,
            browsers_dir=paths.playwright_browsers_dir,
            message=(
                f"Failed to install @playwright/mcp@{PINNED_PLAYWRIGHT_MCP_VERSION}: {err_detail}"
            ),
            hint=(
                "Verify network connectivity and npm registry access, "
                "then retry 'purrcy browser install'."
            ),
        )

    if config.browser.channel == "chromium":
        pw_bin = _playwright_cli_binary(paths.browser_runtime_dir, platform_name=plat)
        if pw_bin is None:
            return BrowserInstallResult(
                ok=False,
                node_version=node_version,
                playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
                runtime_dir=paths.browser_runtime_dir,
                browsers_dir=paths.playwright_browsers_dir,
                message=(
                    "Installed @playwright/mcp but could not locate local Playwright CLI binary."
                ),
                hint=(
                    "Try removing the browser-runtime directory and "
                    "re-running 'purrcy browser install'."
                ),
            )
        pw_res = runner(
            [str(pw_bin), "install", "chromium"],
            paths.browser_runtime_dir,
            install_env,
        )
        if pw_res.returncode != 0:
            err_detail = (pw_res.stderr or pw_res.stdout).strip()
            hint: str | None = None
            if plat.startswith("linux"):
                hint = (
                    f"If Linux system libraries are missing, run: "
                    f"sudo {pw_bin} install-deps chromium"
                )
            else:
                hint = (
                    "Check disk space and network connectivity, "
                    "then retry 'purrcy browser install'."
                )
            return BrowserInstallResult(
                ok=False,
                node_version=node_version,
                playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
                runtime_dir=paths.browser_runtime_dir,
                browsers_dir=paths.playwright_browsers_dir,
                message=f"Failed to install Playwright Chromium: {err_detail}",
                hint=hint,
            )

    return BrowserInstallResult(
        ok=True,
        node_version=node_version,
        playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
        runtime_dir=paths.browser_runtime_dir,
        browsers_dir=paths.playwright_browsers_dir,
        message=(
            f"Installed @playwright/mcp@{PINNED_PLAYWRIGHT_MCP_VERSION} "
            f"(channel={config.browser.channel}) into {paths.browser_runtime_dir}"
        ),
        hint=None,
    )


def inspect_browser_runtime(
    paths: HostPaths,
    config: HostConfig,
    *,
    which: WhichResolver | None = None,
    run_cmd: CommandRunner | None = None,
    env: Mapping[str, str] | None = None,
    active_lease_owner: str | None = None,
    live_status: Literal["running", "handed_off"] | None = None,
    platform_name: str | None = None,
) -> BrowserRuntimeStatus:
    """Inspect browser runtime readiness, versions, profile size, and lease state."""
    which_fn = shutil.which if which is None else which
    runner = _default_run_cmd if run_cmd is None else run_cmd
    plat = platform_name or sys.platform

    profile_size = _dir_size_bytes(paths.browser_profile_dir)
    installed_mcp_version = _read_installed_mcp_version(paths.browser_runtime_dir)
    mcp_bin = playwright_mcp_binary(paths.browser_runtime_dir, platform_name=plat)
    has_chromium = _has_managed_chromium(paths.playwright_browsers_dir)

    if not config.browser.enabled:
        return BrowserRuntimeStatus(
            status="disabled",
            channel=config.browser.channel,
            node_version=None,
            playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
            installed_playwright_mcp_version=installed_mcp_version,
            runtime_dir=str(paths.browser_runtime_dir),
            profile_dir=str(paths.browser_profile_dir),
            profile_size_bytes=profile_size,
            active_lease_owner=active_lease_owner,
            install_hint=None,
        )

    node_bin, node_version, node_major = _detect_node_version(
        which=which_fn,
        run_cmd=runner,
        env=env,
    )

    if live_status in ("running", "handed_off"):
        return BrowserRuntimeStatus(
            status=live_status,
            channel=config.browser.channel,
            node_version=node_version,
            playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
            installed_playwright_mcp_version=installed_mcp_version,
            runtime_dir=str(paths.browser_runtime_dir),
            profile_dir=str(paths.browser_profile_dir),
            profile_size_bytes=profile_size,
            active_lease_owner=active_lease_owner,
            install_hint=None,
        )

    node_ok = node_bin is not None and node_major is not None and node_major >= MIN_NODE_MAJOR
    mcp_ok = mcp_bin is not None and installed_mcp_version is not None
    browser_ok = True if config.browser.channel != "chromium" else has_chromium

    if node_ok and mcp_ok and browser_ok:
        return BrowserRuntimeStatus(
            status="ready",
            channel=config.browser.channel,
            node_version=node_version,
            playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
            installed_playwright_mcp_version=installed_mcp_version,
            runtime_dir=str(paths.browser_runtime_dir),
            profile_dir=str(paths.browser_profile_dir),
            profile_size_bytes=profile_size,
            active_lease_owner=active_lease_owner,
            install_hint=None,
        )

    if not node_ok:
        hint = _node_install_hint(plat)
    else:
        hint = "Run 'purrcy browser install' to install @playwright/mcp and Chromium."

    return BrowserRuntimeStatus(
        status="not_installed",
        channel=config.browser.channel,
        node_version=node_version,
        playwright_mcp_version=PINNED_PLAYWRIGHT_MCP_VERSION,
        installed_playwright_mcp_version=installed_mcp_version,
        runtime_dir=str(paths.browser_runtime_dir),
        profile_dir=str(paths.browser_profile_dir),
        profile_size_bytes=profile_size,
        active_lease_owner=active_lease_owner,
        install_hint=hint,
    )


def reset_browser_profile(
    paths: HostPaths,
    *,
    force: bool = False,
    active_lease_owner: str | None = None,
    platform_name: str | None = None,
) -> BrowserProfileResetResult:
    """Wipe and recreate the dedicated Browser Profile directory (0700)."""
    plat = platform_name or sys.platform
    if active_lease_owner and not force:
        return BrowserProfileResetResult(
            ok=False,
            profile_dir=paths.browser_profile_dir,
            message=(
                f"Cannot reset Browser Profile while active browser lease is held by "
                f"'{active_lease_owner}'. Wait for completion or pass --force."
            ),
        )

    if paths.browser_profile_dir.exists():
        shutil.rmtree(paths.browser_profile_dir)

    paths.browser_profile_dir.mkdir(parents=True, exist_ok=True)
    if not plat.startswith("win"):
        os.chmod(paths.browser_profile_dir, 0o700)

    return BrowserProfileResetResult(
        ok=True,
        profile_dir=paths.browser_profile_dir,
        message=f"Reset Browser Profile at {paths.browser_profile_dir}",
    )
