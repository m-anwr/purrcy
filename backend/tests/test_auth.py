"""Tests for pairing, Bearer JWT auth, refresh rotation/reuse, origin checks, and rate limits."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from asgi_lifespan import LifespanManager
from starlette.requests import Request

from purrcy.app import create_app
from purrcy.auth import MAX_ACTIVE_PAIRING_CODES, SlidingWindowRateLimiter, resolve_client_ip
from purrcy.config import SecurityConfig, load_or_create_config
from purrcy.deps import HostNodeDeps
from purrcy.secrets import InMemorySecretStore


class _FakeLLMRouter:
    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return "ok"

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        yield "ok"


class _FakeEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] for _ in texts]


def _deps(home: Path, extra_env: dict[str, str] | None = None) -> HostNodeDeps:
    env = {"PURRCY_HOME": str(home)}
    if extra_env:
        env.update(extra_env)
    return HostNodeDeps(
        llm_router=_FakeLLMRouter(),
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        env=env,
    )


class TestPairingAndTokenLifecycle:
    async def test_pair_device_issues_jwt_and_refresh_and_lists_devices(
        self, tmp_path: Path
    ) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                pair_resp = await client.post(
                    "/api/auth/pair",
                    json={"code": pairing.code, "device_name": "Pixel 9"},
                )
                assert pair_resp.status_code == 200
                tokens = pair_resp.json()
                assert tokens["device_name"] == "Pixel 9"
                assert tokens["token_type"] == "Bearer"
                assert tokens["expires_in"] == 900
                assert tokens["access_token"]
                assert tokens["refresh_token"]

                # Pairing code is single-use -> 410 Gone on second attempt
                replay_resp = await client.post(
                    "/api/auth/pair",
                    json={"code": pairing.code, "device_name": "Another"},
                )
                assert replay_resp.status_code == 410

                # Authenticated GET /api/auth/devices returns the paired device
                devices_resp = await client.get(
                    "/api/auth/devices",
                    headers={"Authorization": f"Bearer {tokens['access_token']}"},
                )
                assert devices_resp.status_code == 200
                devices = devices_resp.json()["devices"]
                assert len(devices) == 1
                assert devices[0]["device_id"] == tokens["device_id"]
                assert devices[0]["device_name"] == "Pixel 9"
                assert devices[0]["revoked_at"] is None

    async def test_expired_and_invalid_pairing_codes_return_410_and_401(
        self, tmp_path: Path
    ) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            expired = app.state.auth.create_pairing_code(ttl_seconds=-1)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                expired_resp = await client.post(
                    "/api/auth/pair",
                    json={"code": expired.code, "device_name": "Laptop"},
                )
                assert expired_resp.status_code == 410

                invalid_resp = await client.post(
                    "/api/auth/pair",
                    json={"code": "INVALID-CODE", "device_name": "Laptop"},
                )
                assert invalid_resp.status_code == 401

    async def test_refresh_rotates_token_and_reuse_revokes_device(self, tmp_path: Path) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                pair_resp = await client.post(
                    "/api/auth/pair",
                    json={"code": pairing.code, "device_name": "Workstation"},
                )
                first = pair_resp.json()

                # Rotate refresh token
                refreshed_resp = await client.post(
                    "/api/auth/refresh",
                    json={"refresh_token": first["refresh_token"]},
                )
                assert refreshed_resp.status_code == 200
                second = refreshed_resp.json()
                assert second["refresh_token"] != first["refresh_token"]
                assert second["access_token"] != first["access_token"]

                # Reusing the rotated (old) refresh token immediately revokes the device
                reuse_resp = await client.post(
                    "/api/auth/refresh",
                    json={"refresh_token": first["refresh_token"]},
                )
                assert reuse_resp.status_code == 401

                # Even the newly issued tokens are now rejected because the device is revoked
                after_revoke_devices = await client.get(
                    "/api/auth/devices",
                    headers={"Authorization": f"Bearer {second['access_token']}"},
                )
                assert after_revoke_devices.status_code == 401

                after_revoke_refresh = await client.post(
                    "/api/auth/refresh",
                    json={"refresh_token": second["refresh_token"]},
                )
                assert after_revoke_refresh.status_code == 401

    async def test_delete_device_revokes_and_blocks_future_auth(self, tmp_path: Path) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            code1 = app.state.auth.create_pairing_code().code
            code2 = app.state.auth.create_pairing_code().code
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                dev1 = (
                    await client.post("/api/auth/pair", json={"code": code1, "device_name": "Dev1"})
                ).json()
                dev2 = (
                    await client.post("/api/auth/pair", json={"code": code2, "device_name": "Dev2"})
                ).json()

                revoke_resp = await client.delete(
                    f"/api/auth/devices/{dev2['device_id']}",
                    headers={"Authorization": f"Bearer {dev1['access_token']}"},
                )
                assert revoke_resp.status_code == 200
                assert revoke_resp.json() == {"device_id": dev2["device_id"], "revoked": True}

                # Dev2 token is now rejected, Dev1 still works
                assert (
                    await client.get(
                        "/api/auth/devices",
                        headers={"Authorization": f"Bearer {dev2['access_token']}"},
                    )
                ).status_code == 401
                assert (
                    await client.get(
                        "/api/auth/devices",
                        headers={"Authorization": f"Bearer {dev1['access_token']}"},
                    )
                ).status_code == 200

    async def test_active_pairing_codes_are_capped_and_evict_oldest(self, tmp_path: Path) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            overflow = 4
            codes = [
                app.state.auth.create_pairing_code().code
                for _ in range(MAX_ACTIVE_PAIRING_CODES + overflow)
            ]
            assert app.state.auth.active_pairing_code_count == MAX_ACTIVE_PAIRING_CODES

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # Oldest codes beyond the cap were evicted -> 401 Unauthorized
                evicted_resp = await client.post(
                    "/api/auth/pair",
                    headers={"X-Forwarded-For": "203.0.113.50"},
                    json={"code": codes[0], "device_name": "Evicted"},
                )
                assert evicted_resp.status_code == 401

                # Oldest surviving code and newest code remain valid -> 200 OK
                oldest_kept = await client.post(
                    "/api/auth/pair",
                    headers={"X-Forwarded-For": "203.0.113.51"},
                    json={"code": codes[overflow], "device_name": "Kept Oldest"},
                )
                assert oldest_kept.status_code == 200

                newest_kept = await client.post(
                    "/api/auth/pair",
                    headers={"X-Forwarded-For": "203.0.113.52"},
                    json={"code": codes[-1], "device_name": "Kept Newest"},
                )
                assert newest_kept.status_code == 200

    async def test_pairing_code_cap_evicts_expired_before_active_codes(
        self, tmp_path: Path
    ) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            for _ in range(MAX_ACTIVE_PAIRING_CODES):
                app.state.auth.create_pairing_code(ttl_seconds=-1)

            fresh = [
                app.state.auth.create_pairing_code().code for _ in range(MAX_ACTIVE_PAIRING_CODES)
            ]
            assert app.state.auth.active_pairing_code_count == MAX_ACTIVE_PAIRING_CODES

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/api/auth/pair",
                    headers={"X-Forwarded-For": "203.0.113.60"},
                    json={"code": fresh[0], "device_name": "Fresh First"},
                )
                assert resp.status_code == 200


class TestOriginAndRateLimiting:
    async def test_rejects_disallowed_origin_and_allows_missing_origin(
        self, tmp_path: Path
    ) -> None:
        app = create_app(
            deps=_deps(
                tmp_path / "home",
                extra_env={"PURRCY_SECURITY_ALLOWED_ORIGINS": "https://app.purrcy.ai"},
            )
        )
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                bad_origin = await client.post(
                    "/api/auth/pair",
                    headers={"Origin": "https://evil.example"},
                    json={"code": pairing.code, "device_name": "Evil"},
                )
                assert bad_origin.status_code == 403

                good_origin = await client.post(
                    "/api/auth/pair",
                    headers={"Origin": "https://app.purrcy.ai"},
                    json={"code": pairing.code, "device_name": "PWA"},
                )
                assert good_origin.status_code == 200
                assert good_origin.headers.get("access-control-allow-origin") == (
                    "https://app.purrcy.ai"
                )

                # Native/CLI client with no Origin header is allowed
                no_origin = await client.get(
                    "/api/auth/devices",
                    headers={"Authorization": f"Bearer {good_origin.json()['access_token']}"},
                )
                assert no_origin.status_code == 200

    async def test_rate_limits_pair_and_refresh_5_per_minute_per_ip(self, tmp_path: Path) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # 5 attempts from IP 203.0.113.10 (forwarded from loopback/testclient)
                for _ in range(5):
                    resp = await client.post(
                        "/api/auth/pair",
                        headers={"X-Forwarded-For": "203.0.113.10"},
                        json={"code": "WRONG", "device_name": "Bot"},
                    )
                    assert resp.status_code == 401

                # 6th attempt within the same minute is rate-limited
                limited = await client.post(
                    "/api/auth/pair",
                    headers={"X-Forwarded-For": "203.0.113.10"},
                    json={"code": "WRONG", "device_name": "Bot"},
                )
                assert limited.status_code == 429

                # A different client IP is unaffected
                other_ip = await client.post(
                    "/api/auth/pair",
                    headers={"X-Forwarded-For": "203.0.113.11"},
                    json={"code": "WRONG", "device_name": "Other"},
                )
                assert other_ip.status_code == 401

                # /api/auth/refresh is also rate-limited at 5 attempts/minute per IP
                for _ in range(5):
                    ref_resp = await client.post(
                        "/api/auth/refresh",
                        headers={"X-Forwarded-For": "203.0.113.20"},
                        json={"refresh_token": "bogus-token"},
                    )
                    assert ref_resp.status_code == 401

                ref_limited = await client.post(
                    "/api/auth/refresh",
                    headers={"X-Forwarded-For": "203.0.113.20"},
                    json={"refresh_token": "bogus-token"},
                )
                assert ref_limited.status_code == 429

    def test_ignores_forwarded_ip_headers_from_non_loopback_peer(self) -> None:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/pair",
            "headers": [
                (b"x-forwarded-for", b"198.51.100.9"),
                (b"cf-connecting-ip", b"198.51.100.10"),
            ],
            "client": ("192.0.2.55", 54321),
        }
        assert resolve_client_ip(Request(scope)) == "192.0.2.55"

    async def test_concurrent_refresh_reuse_revokes_device_atomically(self, tmp_path: Path) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            code = app.state.auth.create_pairing_code().code
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                paired = (
                    await client.post("/api/auth/pair", json={"code": code, "device_name": "Race"})
                ).json()

                r1, r2 = await asyncio.gather(
                    client.post(
                        "/api/auth/refresh", json={"refresh_token": paired["refresh_token"]}
                    ),
                    client.post(
                        "/api/auth/refresh", json={"refresh_token": paired["refresh_token"]}
                    ),
                )
                statuses = sorted([r1.status_code, r2.status_code])
                assert statuses == [200, 401]

                # Device is now revoked
                devices = await app.state.auth.list_devices()
                assert devices[0].revoked_at is not None

    async def test_prune_revoked_devices_deletes_only_revoked_entries(self, tmp_path: Path) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            c1 = app.state.auth.create_pairing_code().code
            c2 = app.state.auth.create_pairing_code().code
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                active = (
                    await client.post("/api/auth/pair", json={"code": c1, "device_name": "Active"})
                ).json()
                old = (
                    await client.post("/api/auth/pair", json={"code": c2, "device_name": "Old"})
                ).json()

                headers = {"Authorization": f"Bearer {active['access_token']}"}
                revoke_resp = await client.delete(
                    f"/api/auth/devices/{old['device_id']}", headers=headers
                )
                assert revoke_resp.status_code == 200

                prune_resp = await client.delete("/api/auth/devices/revoked", headers=headers)
                assert prune_resp.status_code == 200
                assert prune_resp.json() == {"deleted_count": 1}

                # Active device remains; revoked device is gone
                remaining = (await client.get("/api/auth/devices", headers=headers)).json()[
                    "devices"
                ]
                assert [d["device_id"] for d in remaining] == [active["device_id"]]

                # Second prune is a no-op returning 0
                prune_again = await client.delete("/api/auth/devices/revoked", headers=headers)
                assert prune_again.status_code == 200
                assert prune_again.json() == {"deleted_count": 0}

    async def test_pair_persists_platform_and_defaults_to_web(self, tmp_path: Path) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            c_web = app.state.auth.create_pairing_code().code
            c_android = app.state.auth.create_pairing_code().code
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                web_resp = await client.post(
                    "/api/auth/pair",
                    json={"code": c_web, "device_name": "Desktop Browser"},
                )
                assert web_resp.status_code == 200
                web_dev = web_resp.json()

                android_resp = await client.post(
                    "/api/auth/pair",
                    json={
                        "code": c_android,
                        "device_name": "Pixel 9",
                        "platform": "android",
                    },
                )
                assert android_resp.status_code == 200
                android_dev = android_resp.json()

                devices_resp = await client.get(
                    "/api/auth/devices",
                    headers={"Authorization": f"Bearer {android_dev['access_token']}"},
                )
                assert devices_resp.status_code == 200
                by_id = {d["device_id"]: d for d in devices_resp.json()["devices"]}
                assert by_id[web_dev["device_id"]]["platform"] == "web"
                assert by_id[android_dev["device_id"]]["platform"] == "android"

    async def test_default_allowed_origins_permits_android_appassets_cors(
        self, tmp_path: Path
    ) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/api/auth/pair",
                    headers={"Origin": "https://appassets.androidplatform.net"},
                    json={
                        "code": pairing.code,
                        "device_name": "Android Shell",
                        "platform": "android",
                    },
                )
                assert resp.status_code == 200
                assert (
                    resp.headers.get("access-control-allow-origin")
                    == "https://appassets.androidplatform.net"
                )

    async def test_default_allowed_origins_excludes_local_dev_origins(self, tmp_path: Path) -> None:
        expected_defaults = [
            "https://app.purrcy.ai",
            "https://appassets.androidplatform.net",
        ]
        assert SecurityConfig().allowed_origins == expected_defaults

        loaded = load_or_create_config(tmp_path / "config.toml", env={})
        assert loaded.security.allowed_origins == expected_defaults

        app = create_app(deps=_deps(tmp_path / "home"))
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                for dev_origin in ("http://localhost:3000", "http://127.0.0.1:3000"):
                    rejected = await client.post(
                        "/api/auth/pair",
                        headers={"Origin": dev_origin},
                        json={"code": pairing.code, "device_name": "Local Dev"},
                    )
                    assert rejected.status_code == 403

                allowed = await client.post(
                    "/api/auth/pair",
                    headers={"Origin": "https://app.purrcy.ai"},
                    json={"code": pairing.code, "device_name": "Hosted PWA"},
                )
                assert allowed.status_code == 200
                assert allowed.headers.get("access-control-allow-origin") == "https://app.purrcy.ai"

    async def test_allowed_origins_env_override_enables_local_dev_origin(
        self, tmp_path: Path
    ) -> None:
        app = create_app(
            deps=_deps(
                tmp_path / "home",
                extra_env={
                    "PURRCY_SECURITY_ALLOWED_ORIGINS": (
                        "https://app.purrcy.ai,http://localhost:3000"
                    )
                },
            )
        )
        async with LifespanManager(app):
            pairing = app.state.auth.create_pairing_code()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.post(
                    "/api/auth/pair",
                    headers={"Origin": "http://localhost:3000"},
                    json={"code": pairing.code, "device_name": "Local Dev"},
                )
                assert resp.status_code == 200
                assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"

    def test_rate_limiter_prunes_stale_ip_buckets_after_window(self) -> None:
        now = 100.0
        limiter = SlidingWindowRateLimiter(
            max_attempts=5,
            window_seconds=60.0,
            clock=lambda: now,
        )

        for i in range(25):
            assert limiter.check(f"pair:198.51.100.{i}") is None
        assert limiter.bucket_count == 25

        # Advance past the sliding window; the next check prunes all stale IP buckets.
        now += 61.0
        assert limiter.check("pair:203.0.113.1") is None
        assert limiter.bucket_count == 1

    def test_rate_limiter_bounds_bucket_count_under_unique_ip_flood(self) -> None:
        now = 100.0
        limiter = SlidingWindowRateLimiter(
            max_attempts=2,
            window_seconds=60.0,
            clock=lambda: now,
            max_buckets=5,
        )

        for i in range(12):
            assert limiter.check(f"pair:198.51.100.{i}") is None
        assert limiter.bucket_count == 5

        # Most recent IP is still tracked and rate-limited on subsequent attempts.
        assert limiter.check("pair:198.51.100.11") is None
        retry_after = limiter.check("pair:198.51.100.11")
        assert retry_after is not None and retry_after >= 1
