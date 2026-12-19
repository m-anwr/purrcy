"""Autonomy Level setting, Scratch Directory, and local path zones (ADR-0011).

The Autonomy Level is a Host Setting stored in the settings table. Path zones
classify resolved local paths for the layered Approval Gate policy; the hard
floor (credential paths, Purrcy's own protected dirs) applies at every level.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from purrcy.browser_policy import check_credential_read_path
from purrcy.paths import HostPaths

if TYPE_CHECKING:
    from purrcy.db import Database

AutonomyLevel = Literal["careful", "balanced", "auto"]
AUTONOMY_LEVELS: tuple[AutonomyLevel, ...] = ("careful", "balanced", "auto")
DEFAULT_AUTONOMY_LEVEL: AutonomyLevel = "balanced"

_SETTINGS_KEY = "autonomy_level"

PathZone = Literal[
    "scratch",
    "credential",
    "config_file",
    "purrcy_protected",
    "purrcy_readable",
    "other",
]


def is_autonomy_level(value: str) -> bool:
    return value in AUTONOMY_LEVELS


async def get_autonomy_level(db: Database) -> tuple[AutonomyLevel, str | None]:
    """Return (level, updated_at) from the settings table; default Balanced when unset."""
    cursor = await db.connection.execute(
        "SELECT value_json, updated_at FROM settings WHERE key = ?",
        (_SETTINGS_KEY,),
    )
    row = await cursor.fetchone()
    await cursor.close()
    if row is None:
        return DEFAULT_AUTONOMY_LEVEL, None
    try:
        parsed = json.loads(str(row["value_json"]))
    except json.JSONDecodeError:
        return DEFAULT_AUTONOMY_LEVEL, None
    level = parsed.get("level") if isinstance(parsed, dict) else None
    if not isinstance(level, str) or not is_autonomy_level(level):
        return DEFAULT_AUTONOMY_LEVEL, None
    return level, str(row["updated_at"])  # type: ignore[return-value]


async def set_autonomy_level(db: Database, level: AutonomyLevel) -> str:
    """Persist the Autonomy Level Host Setting and return its updated_at timestamp."""
    now = datetime.now(UTC).isoformat()
    await db.connection.execute(
        """
        INSERT INTO settings (key, value_json, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (_SETTINGS_KEY, json.dumps({"level": level}, sort_keys=True), now),
    )
    await db.connection.commit()
    return now


def resolve_scratch_dir(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the Scratch Directory: PURRCY_SCRATCH_DIR override or /tmp/purrcy-<uid>."""
    environ = os.environ if env is None else env
    explicit = environ.get("PURRCY_SCRATCH_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    return Path(f"/tmp/purrcy-{os.getuid()}").resolve()


def ensure_scratch_dir(scratch_dir: Path) -> None:
    """Create the Scratch Directory with owner-only permissions (0700)."""
    scratch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(scratch_dir, 0o700)


def classify_path(
    resolved: Path,
    *,
    scratch_dir: Path,
    host_paths: HostPaths | None,
    home_dir: Path | None = None,
) -> PathZone:
    """Classify a resolved path into its Approval Gate zone.

    Precedence: Scratch Directory > credential hard block > config.toml >
    Purrcy protected dirs > Purrcy readable dirs > everything else. When
    PURRCY_HOME collapses config/data/state into one directory, the protected
    subpaths still win over the readable zone.
    """
    if resolved == scratch_dir or resolved.is_relative_to(scratch_dir):
        return "scratch"
    if check_credential_read_path(resolved, home_dir=home_dir) is not None:
        return "credential"
    if host_paths is None:
        return "other"
    if resolved == host_paths.config_file:
        return "config_file"
    protected_roots = (
        host_paths.data_dir,
        host_paths.state_dir,
    )
    for root in protected_roots:
        root = root.expanduser().resolve()
        if resolved == root or resolved.is_relative_to(root):
            if resolved.is_relative_to(host_paths.logs_dir.expanduser().resolve()):
                return "purrcy_readable"
            return "purrcy_protected"
    config_dir = host_paths.config_dir.expanduser().resolve()
    if resolved == config_dir or resolved.is_relative_to(config_dir):
        return "purrcy_readable"
    return "other"
