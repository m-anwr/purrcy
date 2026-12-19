"""Filesystem path resolution for the Purrcy Host Node.

Precedence:
1. Granular ``PURRCY_*_DIR`` environment variables
2. Single-root ``PURRCY_HOME`` environment variable
3. Standard Linux XDG directories (via ``platformdirs``)
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from platformdirs import PlatformDirs

APP_NAME = "purrcy"


@dataclass(frozen=True, slots=True)
class HostPaths:
    config_dir: Path
    data_dir: Path
    state_dir: Path
    cache_dir: Path
    runtime_dir: Path | None

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def db_file(self) -> Path:
        return self.data_dir / "purrcy.db"

    @property
    def qdrant_dir(self) -> Path:
        return self.data_dir / "qdrant"

    @property
    def lock_file(self) -> Path:
        return self.data_dir / "purrcy.lock"

    @property
    def logs_dir(self) -> Path:
        return self.state_dir / "logs"

    @property
    def fastembed_cache_dir(self) -> Path:
        return self.cache_dir / "fastembed"

    @property
    def browser_runtime_dir(self) -> Path:
        return self.data_dir / "browser-runtime"

    @property
    def playwright_browsers_dir(self) -> Path:
        return self.browser_runtime_dir / "browsers"

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "browser-profile"

    @property
    def browser_downloads_dir(self) -> Path:
        return self.data_dir / "browser-downloads"

    @property
    def browser_traces_dir(self) -> Path:
        return self.data_dir / "browser-traces"

    @property
    def attachments_dir(self) -> Path:
        return self.data_dir / "attachments"

    @property
    def skills_dir(self) -> Path:
        return self.data_dir / "skills"

    @property
    def admin_sock(self) -> Path:
        if self.runtime_dir is not None:
            return self.runtime_dir / "admin.sock"
        return self.data_dir / "admin.sock"

    def ensure_dirs(self) -> None:
        for directory in (
            self.config_dir,
            self.data_dir,
            self.qdrant_dir,
            self.state_dir,
            self.logs_dir,
            self.cache_dir,
            self.fastembed_cache_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        if self.runtime_dir is not None:
            self.runtime_dir.mkdir(parents=True, exist_ok=True)


def _xdg_dir(
    env: Mapping[str, str],
    xdg_var: str,
    fallback: str,
) -> Path:
    explicit = env.get(xdg_var)
    if explicit:
        return Path(explicit).expanduser() / APP_NAME
    return Path(fallback)


def _override_dir(env: Mapping[str, str], var: str, default: Path) -> Path:
    explicit = env.get(var)
    return Path(explicit).expanduser() if explicit else default


def resolve_paths(env: Mapping[str, str] | None = None) -> HostPaths:
    """Resolve Host Node directories from environment and Linux XDG defaults."""
    environ = os.environ if env is None else env
    dirs = PlatformDirs(appname=APP_NAME, appauthor=False)

    purrcy_home_raw = environ.get("PURRCY_HOME")
    if purrcy_home_raw:
        home = Path(purrcy_home_raw).expanduser()
        base_config = home
        base_data = home
        base_state = home
        base_cache = home / "cache"
        base_runtime: Path | None = None
    else:
        base_config = _xdg_dir(environ, "XDG_CONFIG_HOME", dirs.user_config_dir)
        base_data = _xdg_dir(environ, "XDG_DATA_HOME", dirs.user_data_dir)
        base_state = _xdg_dir(environ, "XDG_STATE_HOME", dirs.user_state_dir)
        base_cache = _xdg_dir(environ, "XDG_CACHE_HOME", dirs.user_cache_dir)
        xdg_runtime = environ.get("XDG_RUNTIME_DIR")
        base_runtime = Path(xdg_runtime).expanduser() / APP_NAME if xdg_runtime else None

    runtime_override = environ.get("PURRCY_RUNTIME_DIR")
    runtime_dir = Path(runtime_override).expanduser() if runtime_override else base_runtime

    return HostPaths(
        config_dir=_override_dir(environ, "PURRCY_CONFIG_DIR", base_config),
        data_dir=_override_dir(environ, "PURRCY_DATA_DIR", base_data),
        state_dir=_override_dir(environ, "PURRCY_STATE_DIR", base_state),
        cache_dir=_override_dir(environ, "PURRCY_CACHE_DIR", base_cache),
        runtime_dir=runtime_dir,
    )
