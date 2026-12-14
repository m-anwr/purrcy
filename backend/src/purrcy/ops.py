"""Linux Host Node operational helpers: doctor checks and systemd --user service management."""

from __future__ import annotations

import fcntl
import getpass
import importlib.util
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from purrcy.config import HostConfig, load_config_readonly
from purrcy.deps import ProductionSecretStore
from purrcy.paths import resolve_paths
from purrcy.secrets import SecretStoreError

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


def run_doctor(env: Mapping[str, str] | None = None) -> list[DoctorCheck]:
    """Run Host Node environment, config, SecretStore, tunnel binary, and lockfile checks."""
    resolved_env = os.environ if env is None else env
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
    try:
        store.get("__purrcy_doctor_probe__")
        checks.append(
            DoctorCheck(
                name="secret_store",
                status="ok",
                detail=f"SecretStore ({secret_backend}) is unlocked and accessible.",
            )
        )
    except SecretStoreError as exc:
        checks.append(
            DoctorCheck(
                name="secret_store",
                status="fail",
                detail=f"SecretStore ({secret_backend}) error [{exc.code}]: {exc.message}",
            )
        )
    except Exception as exc:
        checks.append(
            DoctorCheck(
                name="secret_store",
                status="fail",
                detail=f"SecretStore ({secret_backend}) probe failed: {exc}",
            )
        )

    # Tunnel binary & token check
    tunnel_provider = config.tunnel.provider if config is not None else "none"
    path_env = resolved_env.get("PATH")
    if tunnel_provider == "none":
        checks.append(
            DoctorCheck(
                name="tunnel",
                status="ok",
                detail="Tunnel provider is 'none' (local-only 127.0.0.1 mode).",
            )
        )
    elif tunnel_provider in ("cloudflared_named", "cloudflared_quick"):
        binary = shutil.which("cloudflared", path=path_env)
        if binary is None:
            checks.append(
                DoctorCheck(
                    name="tunnel",
                    status="fail",
                    detail=(
                        f"Tunnel provider '{tunnel_provider}' requires 'cloudflared' on PATH, "
                        "but it was not found."
                    ),
                )
            )
        elif tunnel_provider == "cloudflared_named":
            has_env_token = bool(
                (
                    resolved_env.get("TUNNEL_TOKEN")
                    or resolved_env.get("PURRCY_TUNNEL_TOKEN")
                    or ""
                ).strip()
            )
            has_stored_token = False
            try:
                has_stored_token = bool((store.get("tunnel:cloudflared_token") or "").strip())
            except Exception:
                has_stored_token = False
            if not (has_env_token or has_stored_token):
                checks.append(
                    DoctorCheck(
                        name="tunnel",
                        status="fail",
                        detail=(
                            f"Found cloudflared ({binary}), but no TUNNEL_TOKEN found in "
                            "SecretStore ('tunnel:cloudflared_token') or environment."
                        ),
                    )
                )
            else:
                checks.append(
                    DoctorCheck(
                        name="tunnel",
                        status="ok",
                        detail=f"cloudflared ({binary}) and TUNNEL_TOKEN are ready.",
                    )
                )
        else:
            checks.append(
                DoctorCheck(
                    name="tunnel",
                    status="ok",
                    detail=f"cloudflared ({binary}) is available for Quick Tunnel.",
                )
            )
    elif tunnel_provider == "tailscale_funnel":
        binary = shutil.which("tailscale", path=path_env)
        if binary is None:
            checks.append(
                DoctorCheck(
                    name="tunnel",
                    status="fail",
                    detail=(
                        "Tunnel provider 'tailscale_funnel' requires 'tailscale' on PATH, "
                        "but it was not found."
                    ),
                )
            )
        else:
            checks.append(
                DoctorCheck(
                    name="tunnel",
                    status="ok",
                    detail=f"tailscale ({binary}) is available for Funnel.",
                )
            )

    checks.append(_check_lockfile(paths.lock_file))
    return checks


def resolve_systemd_unit_path(env: Mapping[str, str] | None = None) -> Path:
    resolved_env = os.environ if env is None else env
    xdg_config = resolved_env.get("XDG_CONFIG_HOME")
    base = Path(xdg_config).expanduser() if xdg_config else Path.home() / ".config"
    return base / "systemd" / "user" / "purrcy.service"


def _resolve_purrcy_exec_start() -> str:
    found = shutil.which("purrcy")
    if found:
        return f"{found} start"
    return f"{sys.executable} -m purrcy.cli start"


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
    if env.get("PURRCY_SKIP_SYSTEMCTL") == "1":
        return True, "Skipped systemctl (PURRCY_SKIP_SYSTEMCTL=1)."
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
