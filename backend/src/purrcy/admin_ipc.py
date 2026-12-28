"""Local-only 0600 Unix domain socket server and client for Host Node CLI operations."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

from purrcy.auth import AuthService
from purrcy.config import HostConfig
from purrcy.contracts import DiagnosticsResponse, IngressDiagnostics
from purrcy.ingress import discover_ingress

DEFAULT_PWA_ORIGIN = "https://app.purrcy.ai"


def build_pairing_deep_link(pwa_origin: str, host_url: str, code: str) -> str:
    """Build the fragment-encoded /pair deep link so secrets never hit HTTP logs."""
    base = pwa_origin.rstrip("/")
    encoded_host = quote(host_url, safe="")
    encoded_code = quote(code, safe="")
    return f"{base}/pair#host={encoded_host}&code={encoded_code}"


class AdminSocketServer:
    """Line-delimited JSON IPC server bound to a 0600 local Unix domain socket."""

    def __init__(
        self,
        sock_path: Path,
        auth: AuthService,
        config: HostConfig,
        get_ingress: Callable[[], Awaitable[IngressDiagnostics]] | None = None,
        get_diagnostics: Callable[[], Awaitable[DiagnosticsResponse]] | None = None,
        acquire_browser_lease: Callable[[str, bool], Awaitable[dict[str, Any]]] | None = None,
        release_browser_lease: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        reset_push_keys: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self._sock_path = sock_path
        self._auth = auth
        self._config = config
        self._get_ingress = get_ingress
        self._get_diagnostics = get_diagnostics
        self._acquire_browser_lease = acquire_browser_lease
        self._release_browser_lease = release_browser_lease
        self._reset_push_keys = reset_push_keys
        self._server: asyncio.AbstractServer | None = None

    async def _discover_ingress(self) -> IngressDiagnostics:
        if self._get_ingress is not None:
            return await self._get_ingress()
        return await discover_ingress(self._config)

    def _default_pwa_origin(self) -> str:
        if self._config.security.allowed_origins:
            return self._config.security.allowed_origins[0].rstrip("/")
        return DEFAULT_PWA_ORIGIN

    async def start(self) -> None:
        self._sock_path.parent.mkdir(parents=True, exist_ok=True)
        if self._sock_path.exists():
            self._sock_path.unlink()
        self._server = await asyncio.start_unix_server(
            self._handle_client,
            path=str(self._sock_path),
        )
        os.chmod(self._sock_path, 0o600)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if self._sock_path.exists():
            with contextlib.suppress(OSError):
                self._sock_path.unlink()

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=10.0)
            if not raw:
                return
            request_obj = json.loads(raw.decode("utf-8"))
            if not isinstance(request_obj, dict):
                response: dict[str, Any] = {"ok": False, "error": "Invalid JSON request"}
            else:
                response = await self._dispatch(cast(dict[str, Any], request_obj))
            writer.write((json.dumps(response) + "\n").encode("utf-8"))
            await writer.drain()
        except Exception as exc:
            try:
                err_payload = json.dumps({"ok": False, "error": str(exc)}) + "\n"
                writer.write(err_payload.encode("utf-8"))
                await writer.drain()
            except Exception:
                pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _dispatch(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = payload.get("action")

        if action == "pair.create":
            ttl_raw = payload.get("ttl_seconds", 300)
            ttl_seconds = int(ttl_raw) if isinstance(ttl_raw, int) else 300
            record = self._auth.create_pairing_code(ttl_seconds=ttl_seconds)
            ingress = await self._discover_ingress()
            endpoints = [ep.model_dump(mode="json") for ep in ingress.endpoints]
            host_url_raw = payload.get("host_url")
            if isinstance(host_url_raw, str) and host_url_raw.strip():
                host_url = host_url_raw.strip().rstrip("/")
            elif ingress.endpoints:
                host_url = ingress.endpoints[0].url
            else:
                host_url = f"http://{self._config.server.host}:{self._config.server.port}"
            pwa_origin_raw = payload.get("pwa_origin")
            pwa_origin = (
                str(pwa_origin_raw).strip()
                if isinstance(pwa_origin_raw, str) and pwa_origin_raw.strip()
                else self._default_pwa_origin()
            )
            deep_link = build_pairing_deep_link(pwa_origin, host_url, record.code)
            return {
                "ok": True,
                "code": record.code,
                "expires_at": record.expires_at.isoformat(),
                "host_url": host_url,
                "pwa_origin": pwa_origin,
                "deep_link": deep_link,
                "endpoints": endpoints,
                "bind_port": self._config.server.port,
            }

        if action == "devices.list":
            devices = await self._auth.list_devices()
            return {
                "ok": True,
                "devices": [dev.model_dump(mode="json") for dev in devices],
            }

        if action == "devices.revoke":
            device_id = payload.get("device_id")
            if not isinstance(device_id, str) or not device_id.strip():
                return {"ok": False, "error": "device_id is required"}
            revoked = await self._auth.revoke_device(device_id.strip())
            return {
                "ok": True,
                "device_id": device_id.strip(),
                "revoked": revoked,
            }

        if action == "devices.prune":
            deleted_count = await self._auth.prune_revoked_devices()
            return {
                "ok": True,
                "deleted_count": deleted_count,
            }

        if action == "diagnostics":
            if self._get_diagnostics is None:
                return {"ok": False, "error": "Diagnostics collector is not configured"}
            diag = await self._get_diagnostics()
            return {
                "ok": True,
                "diagnostics": diag.model_dump(mode="json"),
            }

        if action == "browser.lease.acquire":
            if self._acquire_browser_lease is None:
                return {"ok": False, "error": "Browser lease manager is not configured"}
            owner = payload.get("owner")
            if not isinstance(owner, str) or not owner.strip():
                return {"ok": False, "error": "owner is required"}
            stop_headless = bool(payload.get("stop_headless", True))
            return await self._acquire_browser_lease(owner.strip(), stop_headless)

        if action == "browser.lease.release":
            if self._release_browser_lease is None:
                return {"ok": False, "error": "Browser lease manager is not configured"}
            owner = payload.get("owner")
            if not isinstance(owner, str) or not owner.strip():
                return {"ok": False, "error": "owner is required"}
            return await self._release_browser_lease(owner.strip())

        if action == "push.reset_keys":
            if self._reset_push_keys is None:
                return {"ok": False, "error": "Web Push is not configured"}
            return await self._reset_push_keys()

        return {"ok": False, "error": f"Unknown admin action: {action!r}"}


def send_admin_request(
    sock_path: Path,
    payload: dict[str, Any],
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Send a synchronous JSON request to the running Host Node's 0600 admin socket."""
    if not sock_path.exists():
        raise FileNotFoundError(
            f"Admin socket not found at {sock_path}. Is the Purrcy Host Node running?"
        )
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(str(sock_path))
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break
    raw = b"".join(chunks).decode("utf-8").strip()
    if not raw:
        raise RuntimeError("Empty response from Host Node admin socket")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise RuntimeError("Unexpected non-object response from Host Node admin socket")
    return cast(dict[str, Any], parsed)
