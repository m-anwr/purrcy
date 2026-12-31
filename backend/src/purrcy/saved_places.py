"""Host-owned Saved Places store synced to Android Paired Devices (ADR-0024)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from aiosqlite import Row

from purrcy.contracts import SavedPlaceRecord
from purrcy.db import Database


class SavedPlaceNotFoundError(LookupError):
    """Raised when a Saved Place ID does not exist."""


class SavedPlaceValidationError(ValueError):
    """Raised when Saved Place inputs fail validation or duplicate a name."""


def _row_to_place(row: Row) -> SavedPlaceRecord:
    return SavedPlaceRecord(
        id=str(row["id"]),
        name=str(row["name"]),
        latitude=float(row["latitude"]),
        longitude=float(row["longitude"]),
        radius_meters=int(row["radius_meters"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


class SavedPlaceService:
    """CRUD manager for Saved Places stored as a Host Setting."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def list_places(self) -> list[SavedPlaceRecord]:
        cursor = await self._db.connection.execute(
            "SELECT * FROM saved_places ORDER BY name COLLATE NOCASE ASC"
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [_row_to_place(row) for row in rows]

    async def get_place(self, place_id: str) -> SavedPlaceRecord:
        cursor = await self._db.connection.execute(
            "SELECT * FROM saved_places WHERE id = ?",
            (place_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            raise SavedPlaceNotFoundError(f"Saved Place not found: {place_id}")
        return _row_to_place(row)

    async def create_place(
        self,
        *,
        name: str,
        latitude: float,
        longitude: float,
        radius_meters: int = 150,
    ) -> SavedPlaceRecord:
        cleaned = name.strip()
        if not cleaned or len(cleaned) > 80:
            raise SavedPlaceValidationError("Place name must be 1 to 80 characters.")
        if not (-90.0 <= latitude <= 90.0) or not (-180.0 <= longitude <= 180.0):
            raise SavedPlaceValidationError("Latitude/longitude out of range.")
        if not (50 <= radius_meters <= 5000):
            raise SavedPlaceValidationError("Radius must be between 50 and 5000 meters.")
        now = datetime.now(UTC).isoformat()
        place_id = f"place_{uuid4().hex[:12]}"
        try:
            await self._db.connection.execute(
                """
                INSERT INTO saved_places (
                    id, name, latitude, longitude, radius_meters, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (place_id, cleaned, latitude, longitude, radius_meters, now, now),
            )
            await self._db.connection.commit()
        except Exception as exc:
            if "UNIQUE" in str(exc).upper():
                raise SavedPlaceValidationError(
                    f"A Saved Place named {cleaned!r} already exists."
                ) from exc
            raise
        return await self.get_place(place_id)

    async def update_place(
        self,
        place_id: str,
        *,
        name: str | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
        radius_meters: int | None = None,
    ) -> SavedPlaceRecord:
        existing = await self.get_place(place_id)
        next_name = existing.name if name is None else name.strip()
        next_lat = existing.latitude if latitude is None else latitude
        next_lon = existing.longitude if longitude is None else longitude
        next_radius = existing.radius_meters if radius_meters is None else radius_meters
        if not next_name or len(next_name) > 80:
            raise SavedPlaceValidationError("Place name must be 1 to 80 characters.")
        if not (-90.0 <= next_lat <= 90.0) or not (-180.0 <= next_lon <= 180.0):
            raise SavedPlaceValidationError("Latitude/longitude out of range.")
        if not (50 <= next_radius <= 5000):
            raise SavedPlaceValidationError("Radius must be between 50 and 5000 meters.")
        now = datetime.now(UTC).isoformat()
        try:
            await self._db.connection.execute(
                """
                UPDATE saved_places
                SET name = ?, latitude = ?, longitude = ?, radius_meters = ?, updated_at = ?
                WHERE id = ?
                """,
                (next_name, next_lat, next_lon, next_radius, now, place_id),
            )
            await self._db.connection.commit()
        except Exception as exc:
            if "UNIQUE" in str(exc).upper():
                raise SavedPlaceValidationError(
                    f"A Saved Place named {next_name!r} already exists."
                ) from exc
            raise
        return await self.get_place(place_id)

    async def delete_place(self, place_id: str) -> None:
        await self.get_place(place_id)
        await self._db.connection.execute("DELETE FROM saved_places WHERE id = ?", (place_id,))
        await self._db.connection.commit()
