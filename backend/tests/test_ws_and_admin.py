"""Tests for /ws/agent first-frame auth, revocation disconnect, 0600 admin.sock, and CLI."""

from __future__ import annotations

import asyncio
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import pytest
from asgi_lifespan import LifespanManager
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from purrcy.admin_ipc import send_admin_request
from purrcy.app import create_app
from purrcy.cli import main as cli_main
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


class _FakeTunnelProvider:
    public_url: str | None = "https://purrcy.example.com"

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def ready(self) -> bool:
        return True


def _deps(home: Path, extra_env: dict[str, str] | None = None) -> HostNodeDeps:
    env = {"PURRCY_HOME": str(home)}
    if extra_env:
        env.update(extra_env)
    return HostNodeDeps(
        llm_router=_FakeLLMRouter(),
        embedder=_FakeEmbedder(),
        secret_store=InMemorySecretStore(),
        tunnel_provider=_FakeTunnelProvider(),
        env=env,
    )


class TestWebSocketAuthAndRevocation:
    def test_first_frame_auth_hello_succeeds_and_emits_session_snapshot(
        self, tmp_path: Path
    ) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            code = app.state.auth.create_pairing_code().code
            pair_resp = client.post("/api/auth/pair", json={"code": code, "device_name": "Browser"})
            assert pair_resp.status_code == 200
            token = pair_resp.json()["access_token"]

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                snapshot = ws.receive_json()
                assert snapshot["type"] == "session.snapshot"
                assert snapshot["latest_seq"] == 0

                ws.send_json({"type": "ping", "ts": 12345})
                pong = ws.receive_json()
                assert pong == {"type": "pong", "ts": 12345}

    def test_rejects_query_string_token_and_bad_first_frame_with_4401(self, tmp_path: Path) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            code = app.state.auth.create_pairing_code().code
            token = client.post(
                "/api/auth/pair", json={"code": code, "device_name": "Browser"}
            ).json()["access_token"]

            # Query-string token is forbidden -> 4401
            with (
                pytest.raises(WebSocketDisconnect) as exc_qs,
                client.websocket_connect(f"/ws/agent?token={token}") as ws,
            ):
                ws.receive_json()
            assert exc_qs.value.code == 4401

            # Invalid token in auth.hello -> 4401
            with (
                pytest.raises(WebSocketDisconnect) as exc_bad,
                client.websocket_connect("/ws/agent") as ws,
            ):
                ws.send_json({"type": "auth.hello", "token": "not-a-valid-jwt"})
                ws.receive_json()
            assert exc_bad.value.code == 4401

            # Timeout waiting for auth.hello -> 4401
            app.state.ws_auth_timeout = 0.05
            with (
                pytest.raises(WebSocketDisconnect) as exc_timeout,
                client.websocket_connect("/ws/agent") as ws,
            ):
                ws.receive_json()
            assert exc_timeout.value.code == 4401

    def test_rejects_disallowed_origin_on_websocket_upgrade(self, tmp_path: Path) -> None:
        app = create_app(
            deps=_deps(
                tmp_path / "home",
                extra_env={"PURRCY_SECURITY_ALLOWED_ORIGINS": "https://app.purrcy.ai"},
            )
        )
        with (
            TestClient(app) as client,
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/ws/agent", headers={"Origin": "https://evil.example"}),
        ):
            pass

    def test_revoking_device_immediately_closes_active_websocket(self, tmp_path: Path) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            code1 = app.state.auth.create_pairing_code().code
            code2 = app.state.auth.create_pairing_code().code
            dev1 = client.post(
                "/api/auth/pair", json={"code": code1, "device_name": "Admin"}
            ).json()
            dev2 = client.post(
                "/api/auth/pair", json={"code": code2, "device_name": "Phone"}
            ).json()

            with client.websocket_connect("/ws/agent") as ws:
                ws.send_json({"type": "auth.hello", "token": dev2["access_token"]})
                snapshot = ws.receive_json()
                assert snapshot["type"] == "session.snapshot"

                # Revoke dev2 via REST from dev1
                revoke = client.delete(
                    f"/api/auth/devices/{dev2['device_id']}",
                    headers={"Authorization": f"Bearer {dev1['access_token']}"},
                )
                assert revoke.status_code == 200

                with pytest.raises(WebSocketDisconnect) as exc_info:
                    ws.receive_json()
                assert exc_info.value.code == 4401

    def test_allows_android_appassets_origin_on_websocket_upgrade_by_default(
        self, tmp_path: Path
    ) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            code = app.state.auth.create_pairing_code().code
            token = client.post(
                "/api/auth/pair",
                json={"code": code, "device_name": "Android Shell", "platform": "android"},
            ).json()["access_token"]

            with client.websocket_connect(
                "/ws/agent",
                headers={"Origin": "https://appassets.androidplatform.net"},
            ) as ws:
                ws.send_json({"type": "auth.hello", "token": token})
                snapshot = ws.receive_json()
                assert snapshot["type"] == "session.snapshot"

    def test_device_service_skips_streaming_and_never_marks_presence_visible(
        self, tmp_path: Path
    ) -> None:
        app = create_app(deps=_deps(tmp_path / "home"))
        with TestClient(app) as raw_client:
            client: Any = cast(Any, raw_client)
            code = app.state.auth.create_pairing_code().code
            paired = client.post(
                "/api/auth/pair",
                json={"code": code, "device_name": "Pixel 9", "platform": "android"},
            ).json()
            device_id = paired["device_id"]
            token = paired["access_token"]

            with (
                client.websocket_connect("/ws/agent") as svc_ws,
                client.websocket_connect("/ws/agent") as ui_ws,
            ):
                svc_ws.send_json(
                    {
                        "type": "auth.hello",
                        "token": token,
                        "client_role": "device_service",
                        "capabilities": ["native_notifications", "device_tools"],
                    }
                )
                # device_service skips session.snapshot and answers ping directly.
                svc_ws.send_json({"type": "ping", "ts": 101})
                assert svc_ws.receive_json() == {"type": "pong", "ts": 101}

                # Trying to report presence=visible from device_service is ignored.
                svc_ws.send_json({"type": "client.presence", "state": "visible"})
                svc_ws.send_json({"type": "ping", "ts": 102})
                assert svc_ws.receive_json() == {"type": "pong", "ts": 102}
                assert device_id not in app.state.ws_manager.visible_device_ids()
                assert device_id not in app.state.ws_manager.connected_ui_device_ids()

                # ConnectionManager exposes global & per-device device_service helpers.
                all_svc = app.state.ws_manager.list_device_service_sockets()
                assert [c.device_id for c in all_svc] == [device_id]
                assert "native_notifications" in all_svc[0].capabilities
                assert len(app.state.ws_manager.device_service_sockets_for_device(device_id)) == 1
                assert (
                    len(
                        app.state.ws_manager.list_device_service_sockets(
                            capability="native_notifications"
                        )
                    )
                    == 1
                )
                assert (
                    app.state.ws_manager.list_device_service_sockets(capability="nonexistent") == []
                )

                # UI socket on the same Paired Device still receives snapshot & streaming frames.
                ui_ws.send_json({"type": "auth.hello", "token": token})
                assert ui_ws.receive_json()["type"] == "session.snapshot"
                assert device_id in app.state.ws_manager.connected_ui_device_ids()

                # Broadcast streaming frames: UI gets them, device_service skips them.
                async def _broadcast_all() -> None:
                    await app.state.ws_manager.broadcast_json(
                        {
                            "type": "status.update",
                            "turn_id": "t1",
                            "mascot_state": "thinking",
                            "stage_text": "Thinking",
                            "started_at": "2026-01-01T00:00:00+00:00",
                        }
                    )
                    await app.state.ws_manager.broadcast_json(
                        {"type": "token.delta", "turn_id": "t1", "delta": "hi"}
                    )
                    await app.state.ws_manager.broadcast_json(
                        {
                            "type": "timeline.message",
                            "seq": 1,
                            "message_id": "m1",
                            "turn_id": "t1",
                            "role": "assistant",
                            "content": "hi",
                            "created_at": "2026-01-01T00:00:00+00:00",
                        }
                    )

                assert raw_client.portal is not None
                raw_client.portal.call(_broadcast_all)

                assert ui_ws.receive_json()["type"] == "status.update"
                assert ui_ws.receive_json()["type"] == "token.delta"
                assert ui_ws.receive_json()["type"] == "timeline.message"

                # device_service socket skipped all three and immediately receives pong.
                svc_ws.send_json({"type": "ping", "ts": 103})
                assert svc_ws.receive_json() == {"type": "pong", "ts": 103}


class TestAdminSocketAndCli:
    async def test_admin_socket_0600_and_cli_pair_and_devices(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        home = tmp_path / "home"
        app = create_app(deps=_deps(home))

        async with LifespanManager(app):
            sock_path = app.state.paths.admin_sock
            assert sock_path.exists()
            mode = stat.S_IMODE(sock_path.stat().st_mode)
            assert mode == 0o600

            monkeypatch.setenv("PURRCY_HOME", str(home))

            # CLI `purrcy pair` generates a pairing code and prints QR + hosted PWA deep link
            exit_code = await asyncio.to_thread(cli_main, ["pair"])
            assert exit_code == 0
            pair_output = capsys.readouterr().out
            assert "https://app.purrcy.ai/pair#host=" in pair_output
            assert "&code=" in pair_output

            # Admin IPC pair.create directly returns structured code
            ipc_pair = await asyncio.to_thread(
                send_admin_request, sock_path, {"action": "pair.create"}
            )
            assert ipc_pair["ok"] is True
            code = str(ipc_pair["code"])

            # Pair a device via AuthService
            tokens = await app.state.auth.pair_device(code=code, device_name="CLI Test Phone")

            # CLI `purrcy devices list` shows the device
            list_exit = await asyncio.to_thread(cli_main, ["devices", "list"])
            assert list_exit == 0
            list_out = capsys.readouterr().out
            assert tokens.device_id in list_out
            assert "CLI Test Phone" in list_out

            # CLI `purrcy devices revoke <id>` revokes the device
            revoke_exit = await asyncio.to_thread(cli_main, ["devices", "revoke", tokens.device_id])
            assert revoke_exit == 0
            revoke_out = capsys.readouterr().out
            assert tokens.device_id in revoke_out

            # Verify device is now revoked
            devices = await app.state.auth.list_devices()
            assert devices[0].revoked_at is not None

            # CLI `purrcy devices prune` deletes revoked devices
            prune_exit = await asyncio.to_thread(cli_main, ["devices", "prune"])
            assert prune_exit == 0
            prune_out = capsys.readouterr().out
            assert "Deleted 1 revoked Paired Device." in prune_out
            assert await app.state.auth.list_devices() == []
