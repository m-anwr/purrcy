"""Device pairing, JWT Bearer auth, rotating refresh tokens, origin checks, and rate limiting."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from fastapi import HTTPException, Request, status

from purrcy.contracts import DevicePlatform, PairedDeviceInfo, TokenResponse
from purrcy.db import Database
from purrcy.deps import SecretStore

ACCESS_TOKEN_TTL_SECONDS = 15 * 60  # 15 minutes
REFRESH_TOKEN_TTL_SECONDS = 30 * 24 * 60 * 60  # 30 days
PAIRING_CODE_TTL_SECONDS = 5 * 60  # 5 minutes
MAX_ACTIVE_PAIRING_CODES = 16
RATE_LIMIT_MAX_ATTEMPTS = 5
RATE_LIMIT_WINDOW_SECONDS = 60.0
RATE_LIMIT_MAX_BUCKETS = 10_000
JWT_SIGNING_KEY_NAME = "jwt_signing_key"
JWT_ALGORITHM = "HS256"

_PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _format_iso(dt: datetime) -> str:
    return dt.isoformat()


def _parse_iso(raw: str) -> datetime:
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _normalize_origin(origin: str) -> str:
    return origin.strip().rstrip("/")


def is_origin_allowed(origin: str | None, allowed_origins: list[str]) -> bool:
    """Validate an Origin header against explicit allowed_origins.

    Requests without an Origin header (native clients, CLI tools) are allowed
    and remain protected by Bearer / first-frame WebSocket authentication.
    """
    if origin is None or origin == "":
        return True
    normalized = _normalize_origin(origin)
    allowed = {_normalize_origin(item) for item in allowed_origins if item.strip()}
    return normalized in allowed


def resolve_client_ip(request: Request) -> str:
    """Resolve client IP, trusting forwarded headers strictly from loopback peers."""
    peer_host = request.client.host if request.client is not None else "unknown"
    if peer_host in _LOOPBACK_HOSTS:
        cf_ip = request.headers.get("cf-connecting-ip")
        if cf_ip and cf_ip.strip():
            return cf_ip.strip()
        xff = request.headers.get("x-forwarded-for")
        if xff:
            first_ip = xff.split(",")[0].strip()
            if first_ip:
                return first_ip
    return peer_host


class SlidingWindowRateLimiter:
    """Per-IP sliding-window rate limiter (5 attempts/minute default)."""

    def __init__(
        self,
        max_attempts: int = RATE_LIMIT_MAX_ATTEMPTS,
        window_seconds: float = RATE_LIMIT_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        max_buckets: int = RATE_LIMIT_MAX_BUCKETS,
    ) -> None:
        self._max_attempts = max_attempts
        self._window_seconds = window_seconds
        self._clock = clock
        self._max_buckets = max(1, max_buckets)
        self._buckets: dict[str, deque[float]] = {}
        self._last_prune: float = clock()

    @property
    def bucket_count(self) -> int:
        """Number of IP buckets currently tracked in memory."""
        return len(self._buckets)

    def reset(self) -> None:
        """Clear all tracked rate-limit buckets (used by E2E/test harnesses)."""
        self._buckets.clear()
        self._last_prune = self._clock()

    def _prune_stale_buckets(self, cutoff: float) -> None:
        stale_keys = [
            bucket_key
            for bucket_key, timestamps in self._buckets.items()
            if not timestamps or timestamps[-1] <= cutoff
        ]
        for bucket_key in stale_keys:
            self._buckets.pop(bucket_key, None)

    def check(self, key: str) -> int | None:
        """Record an attempt for ``key``. Returns retry_after seconds if rate-limited, else None."""
        now = self._clock()
        cutoff = now - self._window_seconds
        if (
            now - self._last_prune >= self._window_seconds
            or len(self._buckets) >= self._max_buckets
        ):
            self._prune_stale_buckets(cutoff)
            self._last_prune = now

        bucket = self._buckets.pop(key, None)
        if bucket is None:
            while len(self._buckets) >= self._max_buckets:
                oldest_key = next(iter(self._buckets))
                self._buckets.pop(oldest_key, None)
            bucket = deque[float]()

        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= self._max_attempts:
            self._buckets[key] = bucket
            retry_after = max(1, int(self._window_seconds - (now - bucket[0])) + 1)
            return retry_after
        bucket.append(now)
        self._buckets[key] = bucket
        return None


@dataclass(slots=True)
class PairingCodeRecord:
    code: str
    expires_at: datetime
    used: bool = False


class AuthService:
    """Manages Pairing Codes, Paired Devices, JWTs, and rotating refresh tokens."""

    def __init__(
        self,
        db: Database,
        secret_store: SecretStore,
        on_device_revoked: Callable[[str], Awaitable[None]] | None = None,
        max_pairing_codes: int = MAX_ACTIVE_PAIRING_CODES,
    ) -> None:
        self._db = db
        self._secret_store = secret_store
        self._on_device_revoked = on_device_revoked
        self._max_pairing_codes = max(1, max_pairing_codes)
        self._pairing_codes: dict[str, PairingCodeRecord] = {}
        self._signing_key: str | None = None
        self._refresh_lock = asyncio.Lock()

    @property
    def active_pairing_code_count(self) -> int:
        """Number of currently active (unused and unexpired) Pairing Codes."""
        now = _utc_now()
        return sum(
            1 for rec in self._pairing_codes.values() if not rec.used and rec.expires_at > now
        )

    def ensure_signing_key(self) -> str:
        """Load or generate the HS256 JWT signing key inside SecretStore."""
        if self._signing_key is not None:
            return self._signing_key
        existing = self._secret_store.get(JWT_SIGNING_KEY_NAME)
        if existing:
            self._signing_key = existing
            return existing
        generated = secrets.token_urlsafe(48)
        self._secret_store.set(JWT_SIGNING_KEY_NAME, generated)
        self._signing_key = generated
        return generated

    def create_pairing_code(self, ttl_seconds: int = PAIRING_CODE_TTL_SECONDS) -> PairingCodeRecord:
        """Generate a short-lived, single-use Pairing Code."""
        self._prune_old_codes()
        self._enforce_pairing_code_cap()
        part_a = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(4))
        part_b = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(4))
        code = f"{part_a}-{part_b}"
        record = PairingCodeRecord(
            code=code,
            expires_at=_utc_now() + timedelta(seconds=ttl_seconds),
        )
        self._pairing_codes[code] = record
        return record

    def _prune_old_codes(self) -> None:
        cutoff = _utc_now() - timedelta(hours=1)
        expired_keys = [
            code for code, rec in self._pairing_codes.items() if rec.expires_at < cutoff
        ]
        for key in expired_keys:
            self._pairing_codes.pop(key, None)

    def _enforce_pairing_code_cap(self) -> None:
        if len(self._pairing_codes) < self._max_pairing_codes:
            return
        now = _utc_now()
        inactive_keys = [
            code for code, rec in self._pairing_codes.items() if rec.used or rec.expires_at <= now
        ]
        for key in inactive_keys:
            self._pairing_codes.pop(key, None)
            if len(self._pairing_codes) < self._max_pairing_codes:
                return
        while len(self._pairing_codes) >= self._max_pairing_codes:
            oldest_key = next(iter(self._pairing_codes))
            self._pairing_codes.pop(oldest_key, None)

    def _mint_access_token(self, device_id: str) -> str:
        now = int(time.time())
        payload = {
            "sub": device_id,
            "jti": uuid.uuid4().hex,
            "iat": now,
            "exp": now + ACCESS_TOKEN_TTL_SECONDS,
            "typ": "access",
        }
        return jwt.encode(payload, self.ensure_signing_key(), algorithm=JWT_ALGORITHM)

    async def pair_device(
        self,
        code: str,
        device_name: str,
        platform: DevicePlatform = "web",
    ) -> TokenResponse:
        """Exchange a valid Pairing Code for a persisted Paired Device and token pair."""
        normalized_code = code.strip().upper()
        record = self._pairing_codes.get(normalized_code)
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Pairing Code.",
            )
        if record.used or record.expires_at <= _utc_now():
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Pairing Code has expired or was already used.",
            )

        record.used = True
        now = _utc_now()
        device_id = f"dev_{uuid.uuid4().hex[:16]}"
        refresh_token = secrets.token_urlsafe(32)
        refresh_hash = _hash_token(refresh_token)
        refresh_expires_at = now + timedelta(seconds=REFRESH_TOKEN_TTL_SECONDS)

        await self._db.connection.execute(
            """
            INSERT INTO paired_devices (
                device_id,
                device_name,
                platform,
                refresh_token_hash,
                previous_refresh_hash,
                created_at,
                last_seen_at,
                revoked_at,
                refresh_expires_at
            ) VALUES (?, ?, ?, ?, NULL, ?, ?, NULL, ?)
            """,
            (
                device_id,
                device_name.strip(),
                platform,
                refresh_hash,
                _format_iso(now),
                _format_iso(now),
                _format_iso(refresh_expires_at),
            ),
        )
        await self._db.connection.commit()

        return TokenResponse(
            device_id=device_id,
            device_name=device_name.strip(),
            access_token=self._mint_access_token(device_id),
            refresh_token=refresh_token,
            token_type="Bearer",
            expires_in=ACCESS_TOKEN_TTL_SECONDS,
        )

    async def refresh_tokens(self, refresh_token: str) -> TokenResponse:
        """Rotate a refresh token; revoke the Paired Device immediately on reuse detection."""
        async with self._refresh_lock:
            presented_hash = _hash_token(refresh_token)
            cursor = await self._db.connection.execute(
                """
                SELECT device_id, device_name, refresh_token_hash, previous_refresh_hash,
                       revoked_at, refresh_expires_at
                FROM paired_devices
                WHERE refresh_token_hash = ? OR previous_refresh_hash = ?
                """,
                (presented_hash, presented_hash),
            )
            row = await cursor.fetchone()
            await cursor.close()

            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid refresh token.",
                )

            device_id = str(row["device_id"])
            device_name = str(row["device_name"])
            current_hash = str(row["refresh_token_hash"])
            previous_hash = row["previous_refresh_hash"]
            revoked_at = row["revoked_at"]
            refresh_expires_at_raw = row["refresh_expires_at"]

            if revoked_at is not None:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Paired Device has been revoked.",
                )

            if previous_hash is not None and str(previous_hash) == presented_hash:
                await self.revoke_device(device_id)
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Refresh token reuse detected; Paired Device revoked.",
                )

            if current_hash != presented_hash:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid refresh token.",
                )

            now = _utc_now()
            if (
                refresh_expires_at_raw is not None
                and _parse_iso(str(refresh_expires_at_raw)) <= now
            ):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Refresh token expired; re-pair this device.",
                )

            new_refresh_token = secrets.token_urlsafe(32)
            new_hash = _hash_token(new_refresh_token)
            new_expiry = now + timedelta(seconds=REFRESH_TOKEN_TTL_SECONDS)

            update_cursor = await self._db.connection.execute(
                """
                UPDATE paired_devices
                SET previous_refresh_hash = ?,
                    refresh_token_hash = ?,
                    last_seen_at = ?,
                    refresh_expires_at = ?
                WHERE device_id = ? AND refresh_token_hash = ? AND revoked_at IS NULL
                """,
                (
                    current_hash,
                    new_hash,
                    _format_iso(now),
                    _format_iso(new_expiry),
                    device_id,
                    current_hash,
                ),
            )
            await self._db.connection.commit()
            updated = update_cursor.rowcount
            await update_cursor.close()
            if updated != 1:
                await self.revoke_device(device_id)
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Refresh token reuse detected; Paired Device revoked.",
                )

            return TokenResponse(
                device_id=device_id,
                device_name=device_name,
                access_token=self._mint_access_token(device_id),
                refresh_token=new_refresh_token,
                token_type="Bearer",
                expires_in=ACCESS_TOKEN_TTL_SECONDS,
            )

    async def verify_access_token(self, token: str) -> str:
        """Verify a Bearer JWT access token and confirm the Paired Device is active."""
        try:
            payload = jwt.decode(
                token,
                self.ensure_signing_key(),
                algorithms=[JWT_ALGORITHM],
            )
        except jwt.PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired access token.",
            ) from exc

        if payload.get("typ") != "access" or not isinstance(payload.get("sub"), str):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token payload.",
            )

        device_id = str(payload["sub"])
        cursor = await self._db.connection.execute(
            "SELECT revoked_at FROM paired_devices WHERE device_id = ?",
            (device_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()

        if row is None or row["revoked_at"] is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Paired Device is revoked or unknown.",
            )

        await self._db.connection.execute(
            "UPDATE paired_devices SET last_seen_at = ? WHERE device_id = ?",
            (_format_iso(_utc_now()), device_id),
        )
        await self._db.connection.commit()
        return device_id

    async def list_devices(self) -> list[PairedDeviceInfo]:
        cursor = await self._db.connection.execute(
            """
            SELECT device_id, device_name, platform, created_at, last_seen_at, revoked_at
            FROM paired_devices
            ORDER BY created_at DESC
            """
        )
        rows = await cursor.fetchall()
        await cursor.close()
        return [
            PairedDeviceInfo(
                device_id=str(row["device_id"]),
                device_name=str(row["device_name"]),
                platform="android" if str(row["platform"]) == "android" else "web",
                created_at=str(row["created_at"]),
                last_seen_at=str(row["last_seen_at"]),
                revoked_at=None if row["revoked_at"] is None else str(row["revoked_at"]),
            )
            for row in rows
        ]

    async def revoke_device(self, device_id: str) -> bool:
        now = _format_iso(_utc_now())
        cursor = await self._db.connection.execute(
            """
            UPDATE paired_devices
            SET revoked_at = COALESCE(revoked_at, ?)
            WHERE device_id = ?
            """,
            (now, device_id),
        )
        await self._db.connection.commit()
        found = cursor.rowcount > 0
        await cursor.close()
        if found and self._on_device_revoked is not None:
            await self._on_device_revoked(device_id)
        return found

    async def mark_device_platform(
        self,
        device_id: str,
        platform: DevicePlatform,
    ) -> bool:
        """Update a non-revoked Paired Device's platform if it differs; return True if changed."""
        cursor = await self._db.connection.execute(
            """
            UPDATE paired_devices
            SET platform = ?
            WHERE device_id = ? AND revoked_at IS NULL AND platform != ?
            """,
            (platform, device_id, platform),
        )
        changed = cursor.rowcount > 0
        await cursor.close()
        if changed:
            await self._db.connection.commit()
        return changed

    async def prune_revoked_devices(self) -> int:
        cursor = await self._db.connection.execute(
            "DELETE FROM paired_devices WHERE revoked_at IS NOT NULL"
        )
        await self._db.connection.commit()
        deleted = cursor.rowcount
        await cursor.close()
        return max(0, deleted)
