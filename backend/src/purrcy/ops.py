"""Host Node operational helpers: doctor checks and user service management (systemd / launchd)."""

from __future__ import annotations

import asyncio
import fcntl
import getpass
import importlib.util
import os
import plistlib
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from purrcy.config import HostConfig, load_config_readonly
from purrcy.deps import ProductionSecretStore
from purrcy.diagnostics import probe_secret_store
from purrcy.ingress import discover_ingress
from purrcy.paths import resolve_paths

LAUNCHD_LABEL = "ai.purrcy.host"
_DARWIN_UNIX_SOCK_MAX_BYTES = 103  # 104-byte sun_path minus trailing NUL byte

_REQUIRED_MODULES: tuple[str, ...] = (
    "aiosqlite",
    "cryptography",
    "fastapi",
    "fastembed",
    "keyring",
    "litellm",
    "platformdirs",
    "pydantic",
    "jwt",
    "qdrant_client",
    "segno",
    "uvicorn",
)


@dataclass(frozen=True, slots=True)
class DoctorCheck:
    name: str
    status: Literal["ok", "warn", "fail"]
    detail: str

    @property
    def ok(self) -> bool:
        return self.status != "fail"


def _check_python_and_deps() -> DoctorCheck:
    py_ver = sys.version_info
    if (py_ver.major, py_ver.minor) < (3, 12):
        return DoctorCheck(
            name="python",
            status="fail",
            detail=f"Python {py_ver.major}.{py_ver.minor} detected; Python 3.12+ is required.",
        )
    missing = [mod for mod in _REQUIRED_MODULES if importlib.util.find_spec(mod) is None]
    if missing:
        return DoctorCheck(
            name="python",
            status="fail",
            detail=f"Missing required Python packages: {', '.join(missing)}",
        )
    return DoctorCheck(
        name="python",
        status="ok",
        detail=f"Python {py_ver.major}.{py_ver.minor}.{py_ver.micro} with all core dependencies.",
    )


def _check_lockfile(lock_path: Path) -> DoctorCheck:
    if not lock_path.exists():
        return DoctorCheck(
            name="lockfile",
            status="ok",
            detail=f"No active lockfile at {lock_path}.",
        )
    fd = os.open(lock_path, os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return DoctorCheck(
                name="lockfile",
                status="ok",
                detail=f"Lockfile {lock_path} is not held.",
            )
        except BlockingIOError:
            pid_text = lock_path.read_text(encoding="utf-8", errors="replace").strip()
            pid_hint = f" (PID {pid_text})" if pid_text else ""
            return DoctorCheck(
                name="lockfile",
                status="warn",
                detail=f"Lockfile {lock_path} is currently held by a running Host Node{pid_hint}.",
            )
    finally:
        os.close(fd)


def run_doctor(
    env: Mapping[str, str] | None = None,
    *,
    platform_name: str | None = None,
) -> list[DoctorCheck]:
    """Run Host Node environment, config, SecretStore, tunnel binary, and lockfile checks."""
    resolved_env = os.environ if env is None else env
    plat = platform_name or sys.platform
    checks: list[DoctorCheck] = [_check_python_and_deps()]

    paths = resolve_paths(resolved_env)
    config: HostConfig | None = None
    try:
        config = load_config_readonly(paths.config_file, env=resolved_env)
        if paths.config_file.exists():
            checks.append(
                DoctorCheck(
                    name="config",
                    status="ok",
                    detail=f"Valid config at {paths.config_file}.",
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    name="config",
                    status="warn",
                    detail=(
                        f"No config.toml at {paths.config_file} yet "
                        "(using defaults; run 'purrcy init' to generate)."
                    ),
                )
            )
    except Exception as exc:
        checks.append(
            DoctorCheck(
                name="config",
                status="fail",
                detail=f"Invalid config at {paths.config_file}: {exc}",
            )
        )

    # SecretStore unlock probe
    secret_backend = config.security.secret_store if config is not None else "keyring"
    store = ProductionSecretStore(env=resolved_env)
    secret_diag = probe_secret_store(store, secret_backend)
    if secret_diag.ready:
        checks.append(
            DoctorCheck(
                name="secret_store",
                status="ok",
                detail=f"SecretStore ({secret_backend}) is unlocked and accessible.",
            )
        )
    else:
        hint = ""
        if secret_backend == "keyring":
            hint = (
                " See https://purrcy.ai/docs/guides/headless-vps-vault for encrypted vault "
                "setup on WSL2 or headless hosts."
            )
        checks.append(
            DoctorCheck(
                name="secret_store",
                status="fail",
                detail=f"SecretStore ({secret_backend}) error: {secret_diag.error}{hint}",
            )
        )

    # macOS AF_UNIX sun_path 104-byte limit check
    if plat == "darwin":
        sock_bytes = len(str(paths.admin_sock).encode("utf-8"))
        if sock_bytes > _DARWIN_UNIX_SOCK_MAX_BYTES:
            checks.append(
                DoctorCheck(
                    name="admin_socket",
                    status="warn",
                    detail=(
                        f"Admin socket path ({sock_bytes} bytes) exceeds macOS's 103-byte "
                        f"Unix socket limit: {paths.admin_sock}. "
                        "Set PURRCY_RUNTIME_DIR=/tmp/purrcy or use a shorter PURRCY_HOME."
                    ),
                )
            )

    # Passive ingress / Tailscale informational check (never fails doctor)
    resolved_cfg = config if config is not None else HostConfig()
    ingress = asyncio.run(discover_ingress(resolved_cfg, env=resolved_env))
    remote_eps = [ep for ep in ingress.endpoints if ep.scope != "local"]
    if remote_eps:
        summary = ", ".join(f"{ep.label}: {ep.url}" for ep in remote_eps)
        checks.append(
            DoctorCheck(
                name="ingress",
                status="ok",
                detail=f"Detected reachable endpoint(s): {summary}.",
            )
        )
    elif ingress.tailscale_status == "running":
        checks.append(
            DoctorCheck(
                name="ingress",
                status="ok",
                detail=(
                    f"Local-only ({ingress.bind_host}:{ingress.bind_port}). "
                    f"Tailscale is running; expose Purrcy with "
                    f"'tailscale serve --bg {ingress.bind_port}' (tailnet) or "
                    f"'tailscale funnel --bg {ingress.bind_port}' (public)."
                ),
            )
        )
    else:
        checks.append(
            DoctorCheck(
                name="ingress",
                status="ok",
                detail=(
                    f"Local-only ({ingress.bind_host}:{ingress.bind_port}); "
                    f"Tailscale status: {ingress.tailscale_status}."
                ),
            )
        )

    checks.append(_check_lockfile(paths.lock_file))
    return checks


def resolve_systemd_unit_path(env: Mapping[str, str] | None = None) -> Path:
    resolved_env = os.environ if env is None else env
    xdg_config = resolved_env.get("XDG_CONFIG_HOME")
    base = Path(xdg_config).expanduser() if xdg_config else Path.home() / ".config"
    return base / "systemd" / "user" / "purrcy.service"


def _resolve_purrcy_exec_args() -> list[str]:
    found = shutil.which("purrcy")
    if found:
        return [found, "start"]
    return [sys.executable, "-m", "purrcy.cli", "start"]


def _resolve_purrcy_exec_start() -> str:
    return " ".join(_resolve_purrcy_exec_args())


def render_systemd_unit(exec_start: str | None = None) -> str:
    cmd = exec_start or _resolve_purrcy_exec_start()
    return f"""\
[Unit]
Description=Purrcy Host Node (Personal Companion AI)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart={cmd}
Restart=on-failure
RestartSec=3
KillSignal=SIGTERM
TimeoutStopSec=15
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
"""


def _run_systemctl(args: list[str], env: Mapping[str, str]) -> tuple[bool, str]:
    systemctl_bin = shutil.which("systemctl", path=env.get("PATH"))
    if systemctl_bin is None:
        return False, "systemctl not found on PATH."
    proc = subprocess.run(
        [systemctl_bin, "--user", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return False, detail
    return True, (proc.stdout or "ok").strip()


@dataclass(frozen=True, slots=True)
class ServiceInstallResult:
    unit_path: Path
    systemctl_ok: bool
    systemctl_note: str
    linger_command: str


def install_systemd_service(
    env: Mapping[str, str] | None = None,
    *,
    exec_start: str | None = None,
) -> ServiceInstallResult:
    resolved_env = os.environ if env is None else env
    unit_path = resolve_systemd_unit_path(resolved_env)
    unit_path.parent.mkdir(parents=True, exist_ok=True)
    unit_path.write_text(render_systemd_unit(exec_start=exec_start), encoding="utf-8")

    reload_ok, reload_note = _run_systemctl(["daemon-reload"], resolved_env)
    if reload_ok:
        enable_ok, enable_note = _run_systemctl(["enable", "--now", "purrcy.service"], resolved_env)
        systemctl_ok = enable_ok
        systemctl_note = enable_note
    else:
        systemctl_ok = False
        systemctl_note = reload_note

    user = resolved_env.get("USER") or getpass.getuser()
    return ServiceInstallResult(
        unit_path=unit_path,
        systemctl_ok=systemctl_ok,
        systemctl_note=systemctl_note,
        linger_command=f"loginctl enable-linger {user}",
    )


def uninstall_systemd_service(env: Mapping[str, str] | None = None) -> tuple[Path, bool, str]:
    resolved_env = os.environ if env is None else env
    unit_path = resolve_systemd_unit_path(resolved_env)
    disable_ok, disable_note = _run_systemctl(["disable", "--now", "purrcy.service"], resolved_env)
    if unit_path.exists():
        unit_path.unlink()
    reload_ok, reload_note = _run_systemctl(["daemon-reload"], resolved_env)
    ok = disable_ok and reload_ok
    note = reload_note if disable_ok else disable_note
    return unit_path, ok, note


def resolve_launchd_plist_path(env: Mapping[str, str] | None = None) -> Path:
    resolved_env = os.environ if env is None else env
    home_override = resolved_env.get("HOME")
    base = Path(home_override).expanduser() if home_override else Path.home()
    return base / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def render_launchd_plist(
    exec_args: list[str] | None = None,
    *,
    log_path: Path | None = None,
) -> str:
    args = exec_args or _resolve_purrcy_exec_args()
    resolved_log = log_path or (resolve_paths().logs_dir / "launchd.log")
    payload: dict[str, object] = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": args,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(resolved_log),
        "StandardErrorPath": str(resolved_log),
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True).decode("utf-8")


def _run_launchctl(args: list[str], env: Mapping[str, str]) -> tuple[bool, str]:
    launchctl_bin = shutil.which("launchctl", path=env.get("PATH"))
    if launchctl_bin is None:
        return False, "launchctl not found on PATH."
    proc = subprocess.run(
        [launchctl_bin, *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        return False, detail
    return True, (proc.stdout or "ok").strip()


@dataclass(frozen=True, slots=True)
class HostServiceInstallResult:
    manager: Literal["systemd", "launchd"]
    unit_path: Path
    activated: bool
    activation_note: str
    next_step_note: str | None = None


def install_launchd_service(
    env: Mapping[str, str] | None = None,
    *,
    exec_args: list[str] | None = None,
) -> HostServiceInstallResult:
    resolved_env = os.environ if env is None else env
    paths = resolve_paths(resolved_env)
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = paths.logs_dir / "launchd.log"

    plist_path = resolve_launchd_plist_path(resolved_env)
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_path.write_text(
        render_launchd_plist(exec_args=exec_args, log_path=log_path),
        encoding="utf-8",
    )

    domain = f"gui/{os.getuid()}"
    # Unload any prior agent definition before bootstrapping the updated plist.
    _run_launchctl(["bootout", f"{domain}/{LAUNCHD_LABEL}"], resolved_env)
    ok, note = _run_launchctl(["bootstrap", domain, str(plist_path)], resolved_env)
    return HostServiceInstallResult(
        manager="launchd",
        unit_path=plist_path,
        activated=ok,
        activation_note=note,
        next_step_note=(
            f"Manual load command: launchctl bootstrap {domain} {plist_path}"
            if not ok
            else f"Logs will be written to {log_path}"
        ),
    )


def uninstall_launchd_service(env: Mapping[str, str] | None = None) -> tuple[Path, bool, str]:
    resolved_env = os.environ if env is None else env
    plist_path = resolve_launchd_plist_path(resolved_env)
    domain = f"gui/{os.getuid()}"
    ok, note = _run_launchctl(["bootout", f"{domain}/{LAUNCHD_LABEL}"], resolved_env)
    if plist_path.exists():
        plist_path.unlink()
    return plist_path, ok, note


def install_host_service(
    env: Mapping[str, str] | None = None,
    *,
    platform_name: str | None = None,
) -> HostServiceInstallResult:
    plat = platform_name or sys.platform
    if plat == "darwin":
        return install_launchd_service(env=env)
    res = install_systemd_service(env=env)
    return HostServiceInstallResult(
        manager="systemd",
        unit_path=res.unit_path,
        activated=res.systemctl_ok,
        activation_note=res.systemctl_note,
        next_step_note=(
            f"To keep Purrcy running after logout, enable lingering with:\n  {res.linger_command}"
        ),
    )


def uninstall_host_service(
    env: Mapping[str, str] | None = None,
    *,
    platform_name: str | None = None,
) -> tuple[Literal["systemd", "launchd"], Path, bool, str]:
    plat = platform_name or sys.platform
    if plat == "darwin":
        plist_path, ok, note = uninstall_launchd_service(env=env)
        return "launchd", plist_path, ok, note
    unit_path, ok, note = uninstall_systemd_service(env=env)
    return "systemd", unit_path, ok, note
