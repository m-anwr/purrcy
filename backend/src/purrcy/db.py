"""Async SQLite persistence with WAL mode and numbered PRAGMA user_version migrations."""

from __future__ import annotations

import re
from pathlib import Path

import aiosqlite

_MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_PATTERN = re.compile(r"^(\d+)_.*\.sql$")


class Database:
    """Thin aiosqlite wrapper managing WAL pragmas and schema migrations."""

    def __init__(self, db_path: Path, migrations_dir: Path | None = None) -> None:
        self._db_path = db_path
        self._migrations_dir = migrations_dir or _MIGRATIONS_DIR
        self._conn: aiosqlite.Connection | None = None

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not open")
        return self._conn

    async def open(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self._db_path)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.execute("PRAGMA foreign_keys=ON")
        self._conn = conn
        await self._apply_migrations()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def get_pragma(self, pragma_name: str) -> object:
        cursor = await self.connection.execute(f"PRAGMA {pragma_name}")
        row = await cursor.fetchone()
        await cursor.close()
        return None if row is None else row[0]

    async def _apply_migrations(self) -> None:
        current_version_raw = await self.get_pragma("user_version")
        current_version = int(current_version_raw) if isinstance(current_version_raw, int) else 0

        migrations: list[tuple[int, Path]] = []
        if self._migrations_dir.exists():
            for path in sorted(self._migrations_dir.iterdir()):
                match = _MIGRATION_PATTERN.match(path.name)
                if match and path.is_file():
                    migrations.append((int(match.group(1)), path))

        migrations.sort(key=lambda item: item[0])

        for version, sql_path in migrations:
            if version <= current_version:
                continue
            sql = sql_path.read_text(encoding="utf-8")
            await self.connection.execute("PRAGMA foreign_keys=OFF")
            try:
                await self.connection.executescript(
                    f"BEGIN;\n{sql}\nPRAGMA user_version = {version};\nCOMMIT;"
                )
            finally:
                await self.connection.execute("PRAGMA foreign_keys=ON")
            fk_cursor = await self.connection.execute("PRAGMA foreign_key_check")
            fk_violations = list(await fk_cursor.fetchall())
            await fk_cursor.close()
            if fk_violations:
                raise RuntimeError(
                    f"Foreign key check failed after migration {sql_path.name}: {fk_violations}"
                )
            current_version = version
