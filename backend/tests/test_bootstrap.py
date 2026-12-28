"""Tests for Host Node bootstrap: XDG paths, TOML config, flock lock, and SQLite migrations."""

from __future__ import annotations

from pathlib import Path

import aiosqlite
import pytest

from purrcy.config import HostConfig, load_or_create_config
from purrcy.db import Database
from purrcy.lock import InstanceLock, InstanceLockError
from purrcy.paths import resolve_paths


class TestPathResolution:
    def test_defaults_to_xdg_directories(self, tmp_path: Path) -> None:
        env = {
            "XDG_CONFIG_HOME": str(tmp_path / "xdg-config"),
            "XDG_DATA_HOME": str(tmp_path / "xdg-data"),
            "XDG_STATE_HOME": str(tmp_path / "xdg-state"),
            "XDG_CACHE_HOME": str(tmp_path / "xdg-cache"),
            "XDG_RUNTIME_DIR": str(tmp_path / "xdg-runtime"),
        }
        paths = resolve_paths(env)

        assert paths.config_dir == tmp_path / "xdg-config" / "purrcy"
        assert paths.data_dir == tmp_path / "xdg-data" / "purrcy"
        assert paths.state_dir == tmp_path / "xdg-state" / "purrcy"
        assert paths.cache_dir == tmp_path / "xdg-cache" / "purrcy"
        assert paths.config_file == paths.config_dir / "config.toml"
        assert paths.db_file == paths.data_dir / "purrcy.db"
        assert paths.qdrant_dir == paths.data_dir / "qdrant"
        assert paths.lock_file == paths.data_dir / "purrcy.lock"
        assert paths.logs_dir == paths.state_dir / "logs"
        assert paths.fastembed_cache_dir == paths.cache_dir / "fastembed"
        assert paths.admin_sock == tmp_path / "xdg-runtime" / "purrcy" / "admin.sock"

    def test_purrcy_home_single_root_override(self, tmp_path: Path) -> None:
        home = tmp_path / "purrcy-home"
        paths = resolve_paths({"PURRCY_HOME": str(home)})

        assert paths.config_dir == home
        assert paths.data_dir == home
        assert paths.state_dir == home
        assert paths.cache_dir == home / "cache"
        assert paths.config_file == home / "config.toml"
        assert paths.db_file == home / "purrcy.db"
        assert paths.qdrant_dir == home / "qdrant"
        assert paths.lock_file == home / "purrcy.lock"
        assert paths.logs_dir == home / "logs"
        assert paths.fastembed_cache_dir == home / "cache" / "fastembed"
        assert paths.admin_sock == home / "admin.sock"

    def test_granular_overrides_take_precedence_over_purrcy_home(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        custom_config = tmp_path / "custom-config"
        custom_data = tmp_path / "custom-data"
        custom_state = tmp_path / "custom-state"
        custom_cache = tmp_path / "custom-cache"
        paths = resolve_paths(
            {
                "PURRCY_HOME": str(home),
                "PURRCY_CONFIG_DIR": str(custom_config),
                "PURRCY_DATA_DIR": str(custom_data),
                "PURRCY_STATE_DIR": str(custom_state),
                "PURRCY_CACHE_DIR": str(custom_cache),
            }
        )

        assert paths.config_dir == custom_config
        assert paths.data_dir == custom_data
        assert paths.state_dir == custom_state
        assert paths.cache_dir == custom_cache
        assert paths.config_file == custom_config / "config.toml"
        assert paths.db_file == custom_data / "purrcy.db"
        assert paths.logs_dir == custom_state / "logs"
        assert paths.fastembed_cache_dir == custom_cache / "fastembed"


class TestConfigLoading:
    def test_generates_commented_default_toml_if_missing(self, tmp_path: Path) -> None:
        config_file = tmp_path / "config.toml"
        assert not config_file.exists()

        cfg = load_or_create_config(config_file, env={})

        assert config_file.exists()
        raw_text = config_file.read_text(encoding="utf-8")
        assert "#" in raw_text
        assert "[server]" in raw_text
        assert "[tunnel]" not in raw_text
        assert "public_url" in raw_text
        assert isinstance(cfg, HostConfig)
        assert cfg.server.host == "127.0.0.1"
        assert cfg.server.port == 8787

    def test_preserves_existing_toml_and_applies_env_overrides(self, tmp_path: Path) -> None:
        config_file = tmp_path / "config.toml"
        original = (
            "# My custom comment\n"
            "[server]\n"
            'host = "127.0.0.1"\n'
            "port = 9001\n"
            "\n"
            "[tunnel]\n"
            'provider = "none"\n'
        )
        config_file.write_text(original, encoding="utf-8")

        cfg = load_or_create_config(
            config_file,
            env={
                "PURRCY_SERVER_PORT": "9123",
                "PURRCY_SERVER_PUBLIC_URL": "https://purrcy.example.com",
            },
        )

        assert config_file.read_text(encoding="utf-8") == original
        assert cfg.server.port == 9123
        assert cfg.server.public_url == "https://purrcy.example.com"


class TestInstanceLock:
    def test_second_instance_fails_fast_while_lock_held(self, tmp_path: Path) -> None:
        lock_path = tmp_path / "purrcy.lock"
        lock1 = InstanceLock(lock_path)
        lock2 = InstanceLock(lock_path)

        lock1.acquire()
        try:
            with pytest.raises(InstanceLockError):
                lock2.acquire()
        finally:
            lock1.release()

        # After release, another instance can acquire cleanly.
        lock2.acquire()
        lock2.release()


class TestSqliteMigrations:
    async def test_opens_wal_mode_and_applies_initial_migrations(self, tmp_path: Path) -> None:
        db_path = tmp_path / "purrcy.db"
        db = Database(db_path)
        await db.open()
        try:
            async with aiosqlite.connect(db_path) as conn:
                cursor = await conn.execute("PRAGMA journal_mode")
                journal_row = await cursor.fetchone()
                assert journal_row is not None
                assert str(journal_row[0]).lower() == "wal"

                cursor = await conn.execute("PRAGMA user_version")
                version_row = await cursor.fetchone()
                assert version_row is not None
                user_version = int(version_row[0])
                assert user_version >= 1

                cursor = await conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
                tables = {row[0] for row in await cursor.fetchall()}
                expected_tables = {
                    "timeline_messages",
                    "turns",
                    "tool_runs",
                    "rolling_summary",
                    "summary_chunks",
                    "paired_devices",
                    "settings",
                }
                assert expected_tables.issubset(tables)

            # Verify live connection pragmas
            assert await db.get_pragma("busy_timeout") == 5000
            assert await db.get_pragma("foreign_keys") == 1
        finally:
            await db.close()

        # Re-opening is idempotent
        db2 = Database(db_path)
        await db2.open()
        try:
            assert await db2.get_pragma("user_version") == user_version
        finally:
            await db2.close()
