"""Pluggable TunnelProvider adapters and crash-restarting TunnelSupervisor."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import socket
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

import httpx

from purrcy.deps import SecretStore, TunnelProvider

TunnelStatus = Literal["disabled", "starting", "ready", "degraded", "stopped"]

_TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)

ProcessSpawner = Callable[..., Awaitable[Any]]
ReadyProbe = Callable[[str], Awaitable[bool]]
SleepFn = Callable[[float], Awaitable[None]]


class _TraceLoggerLike(Protocol):
    def emit(self, event_type: str, **fields: Any) -> dict[str, Any]: ...


def _pick_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _default_spawn_process(
    *args: str,
    env: dict[str, str] | None = None,
    capture_output: bool = False,
) -> asyncio.subprocess.Process:
    stdio = asyncio.subprocess.PIPE if capture_output else asyncio.subprocess.DEVNULL
    return await asyncio.create_subprocess_exec(
        *args,
        stdout=stdio,
        stderr=stdio,
        env=env,
    )


def resolve_cloudflared_token(
    *,
    explicit_token: str | None = None,
    secret_store: SecretStore | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve Cloudflare Named Tunnel token from explicit arg, SecretStore, or env."""
    if explicit_token and explicit_token.strip():
        return explicit_token.strip()
    if secret_store is not None:
        stored = secret_store.get("tunnel:cloudflared_token")
        if stored and stored.strip():
            return stored.strip()
    resolved_env = os.environ if env is None else env
    env_token = resolved_env.get("TUNNEL_TOKEN") or resolved_env.get("PURRCY_TUNNEL_TOKEN")
    if env_token and env_token.strip():
        return env_token.strip()
    return None


async def _default_http_ready_probe(url: str) -> bool:
    try:
        async with httpx.AsyncClient(timeout=1.5) as client:
            resp = await client.get(url)
            return resp.status_code == 200
    except Exception:
        return False


async def _terminate_process(proc: Any, timeout: float = 5.0) -> None:
    if proc is None or proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=2.0)


class NoneTunnelProvider:
    """Local-only TunnelProvider (127.0.0.1) with no external ingress process."""

    public_url: str | None = None

    async def start(self) -> None:
        self.public_url = None

    async def stop(self) -> None:
        self.public_url = None

    async def ready(self) -> bool:
        return True


class CloudflaredNamedTunnelProvider:
    """Cloudflare Named Tunnel adapter passing TUNNEL_TOKEN strictly via env var."""

    def __init__(
        self,
        *,
        tunnel_token: str | None = None,
        secret_store: SecretStore | None = None,
        env: Mapping[str, str] | None = None,
        public_url: str | None = None,
        metrics_port: int | None = None,
        binary: str = "cloudflared",
        spawn_process: ProcessSpawner | None = None,
        probe_ready: ReadyProbe | None = None,
    ) -> None:
        self._explicit_token = tunnel_token
        self._secret_store = secret_store
        self._env = os.environ if env is None else env
        self._configured_public_url = (public_url or "").strip().rstrip("/") or None
        self._configured_metrics_port = metrics_port
        self._metrics_port: int | None = metrics_port
        self._binary = binary
        self._spawn = _default_spawn_process if spawn_process is None else spawn_process
        self._probe_ready = _default_http_ready_probe if probe_ready is None else probe_ready
        self._process: Any = None
        self.public_url: str | None = None

    def _resolve_token(self) -> str:
        token = resolve_cloudflared_token(
            explicit_token=self._explicit_token,
            secret_store=self._secret_store,
            env=self._env,
        )
        if token is not None:
            return token
        raise RuntimeError(
            "Cloudflare Named Tunnel requires TUNNEL_TOKEN in SecretStore "
            "('tunnel:cloudflared_token') or TUNNEL_TOKEN environment variable."
        )

    async def start(self) -> None:
        await self.stop()
        token = self._resolve_token()
        self._metrics_port = (
            self._configured_metrics_port
            if self._configured_metrics_port is not None
            else _pick_loopback_port()
        )
        proc_env = dict(self._env)
        proc_env["TUNNEL_TOKEN"] = token
        self._process = await self._spawn(
            self._binary,
            "tunnel",
            "--no-autoupdate",
            "--metrics",
            f"127.0.0.1:{self._metrics_port}",
            "run",
            env=proc_env,
        )
        self.public_url = self._configured_public_url

    async def stop(self) -> None:
        proc = self._process
        self._process = None
        self.public_url = None
        await _terminate_process(proc)

    async def ready(self) -> bool:
        if self._process is None or self._process.returncode is not None:
            return False
        if self._metrics_port is None:
            return False
        return await self._probe_ready(f"http://127.0.0.1:{self._metrics_port}/ready")


class CloudflaredQuickTunnelProvider:
    """Cloudflare Quick Tunnel adapter parsing ephemeral https://*.trycloudflare.com URL."""

    def __init__(
        self,
        *,
        target_url: str,
        metrics_port: int | None = None,
        binary: str = "cloudflared",
        env: Mapping[str, str] | None = None,
        spawn_process: ProcessSpawner | None = None,
        probe_ready: ReadyProbe | None = None,
    ) -> None:
        self._target_url = target_url
        self._configured_metrics_port = metrics_port
        self._metrics_port: int | None = metrics_port
        self._binary = binary
        self._env = os.environ if env is None else env
        self._spawn = _default_spawn_process if spawn_process is None else spawn_process
        self._probe_ready = _default_http_ready_probe if probe_ready is None else probe_ready
        self._process: Any = None
        self._reader_tasks: list[asyncio.Task[None]] = []
        self.public_url: str | None = None

    async def _consume_stream(self, stream: Any) -> None:
        if stream is None:
            return
        while True:
            line_bytes: bytes = await stream.readline()
            if not line_bytes:
                break
            text = line_bytes.decode("utf-8", errors="replace")
            match = _TRYCLOUDFLARE_RE.search(text)
            if match:
                self.public_url = match.group(0).rstrip("/")

    async def start(self) -> None:
        await self.stop()
        self._metrics_port = (
            self._configured_metrics_port
            if self._configured_metrics_port is not None
            else _pick_loopback_port()
        )
        self._process = await self._spawn(
            self._binary,
            "tunnel",
            "--no-autoupdate",
            "--metrics",
            f"127.0.0.1:{self._metrics_port}",
            "--url",
            self._target_url,
            env=dict(self._env),
            capture_output=True,
        )
        self._reader_tasks = [
            asyncio.create_task(self._consume_stream(getattr(self._process, "stderr", None))),
            asyncio.create_task(self._consume_stream(getattr(self._process, "stdout", None))),
        ]

    async def stop(self) -> None:
        for task in self._reader_tasks:
            if not task.done():
                task.cancel()
        for task in self._reader_tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._reader_tasks.clear()
        proc = self._process
        self._process = None
        self.public_url = None
        await _terminate_process(proc)

    async def ready(self) -> bool:
        if self._process is None or self._process.returncode is not None:
            return False
        if not self.public_url or self._metrics_port is None:
            return False
        return await self._probe_ready(f"http://127.0.0.1:{self._metrics_port}/ready")


class TailscaleFunnelTunnelProvider:
    """Tailscale Funnel adapter exposing the local port over https://<machine>.<tailnet>.ts.net."""

    def __init__(
        self,
        *,
        local_port: int,
        binary: str = "tailscale",
        env: Mapping[str, str] | None = None,
        spawn_process: ProcessSpawner | None = None,
    ) -> None:
        self._local_port = local_port
        self._binary = binary
        self._env = os.environ if env is None else env
        self._spawn = _default_spawn_process if spawn_process is None else spawn_process
        self._process: Any = None
        self.public_url: str | None = None

    async def _query_public_url(self) -> str | None:
        try:
            proc = await self._spawn(
                self._binary,
                "status",
                "--json",
                env=dict(self._env),
                capture_output=True,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
            if proc.returncode not in (0, None):
                return None
            payload: Any = json.loads(stdout.decode("utf-8", errors="replace"))
            if not isinstance(payload, dict):
                return None
            payload_dict = cast(dict[str, Any], payload)
            self_node = payload_dict.get("Self")
            if not isinstance(self_node, dict):
                return None
            self_dict = cast(dict[str, Any], self_node)
            dns_name = self_dict.get("DNSName")
            if isinstance(dns_name, str) and dns_name.strip():
                cleaned = dns_name.strip().rstrip(".")
                if cleaned:
                    return f"https://{cleaned}"
        except Exception:
            return None
        return None

    async def start(self) -> None:
        await self.stop()
        self._process = await self._spawn(
            self._binary,
            "funnel",
            str(self._local_port),
            env=dict(self._env),
        )
        self.public_url = await self._query_public_url()

    async def stop(self) -> None:
        proc = self._process
        self._process = None
        self.public_url = None
        await _terminate_process(proc)

    async def ready(self) -> bool:
        if self._process is None or self._process.returncode is not None:
            return False
        if not self.public_url:
            self.public_url = await self._query_public_url()
        return self.public_url is not None


@dataclass(frozen=True, slots=True)
class TunnelSnapshot:
    provider: str
    status: TunnelStatus
    ready: bool
    public_url: str | None
    startup_latency_ms: int | None
    restart_count: int
    error: str | None


class TunnelSupervisor:
    """Supervises a TunnelProvider concurrently with readiness timeout and backoff restarts."""

    def __init__(
        self,
        *,
        provider: TunnelProvider,
        provider_name: str,
        readiness_timeout_seconds: float = 10.0,
        poll_interval_seconds: float = 0.2,
        monitor_interval_seconds: float = 1.0,
        base_backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 15.0,
        trace_logger: _TraceLoggerLike | None = None,
        sleep_fn: SleepFn | None = None,
    ) -> None:
        self._provider = provider
        self._provider_name = provider_name
        self._readiness_timeout = readiness_timeout_seconds
        self._poll_interval = poll_interval_seconds
        self._monitor_interval = monitor_interval_seconds
        self._base_backoff = base_backoff_seconds
        self._max_backoff = max_backoff_seconds
        self._trace_logger = trace_logger
        self._sleep = asyncio.sleep if sleep_fn is None else sleep_fn

        self._status: TunnelStatus = "disabled" if provider_name == "none" else "starting"
        self._ready = provider_name == "none"
        self._startup_latency_ms: int | None = 0 if provider_name == "none" else None
        self._restart_count = 0
        self._error: str | None = None
        self._stop_event = asyncio.Event()
        self._ready_event = asyncio.Event()
        if self._ready:
            self._ready_event.set()
        self._task: asyncio.Task[None] | None = None

    def _emit(self, event_type: str, **fields: Any) -> None:
        if self._trace_logger is not None:
            self._trace_logger.emit(event_type, provider=self._provider_name, **fields)

    def snapshot(self) -> TunnelSnapshot:
        return TunnelSnapshot(
            provider=self._provider_name,
            status=self._status,
            ready=self._ready,
            public_url=self._provider.public_url,
            startup_latency_ms=self._startup_latency_ms,
            restart_count=self._restart_count,
            error=self._error,
        )

    def start_background(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop())

    async def wait_until_ready(self, timeout: float | None = None) -> bool:
        effective = self._readiness_timeout if timeout is None else timeout
        try:
            await asyncio.wait_for(self._ready_event.wait(), timeout=effective)
            return self._ready
        except TimeoutError:
            return False

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self._task = None
        with contextlib.suppress(Exception):
            await self._provider.stop()
        self._ready = False
        self._status = "disabled" if self._provider_name == "none" else "stopped"
        self._emit("tunnel.stopped")

    async def _run_loop(self) -> None:
        if self._provider_name == "none":
            await self._provider.start()
            self._status = "disabled"
            self._ready = True
            self._startup_latency_ms = 0
            self._ready_event.set()
            self._emit("tunnel.ready", public_url=self._provider.public_url, startup_latency_ms=0)
            return

        attempt = 0
        while not self._stop_event.is_set():
            if attempt > 0:
                delay = min(self._base_backoff * (2 ** (attempt - 1)), self._max_backoff)
                self._restart_count += 1
                self._emit(
                    "tunnel.restarting",
                    attempt=attempt,
                    backoff_seconds=delay,
                    error=self._error,
                )
                await self._sleep(delay)
                if self._stop_event.is_set():
                    break

            self._status = "starting" if attempt == 0 else "degraded"
            self._ready = False
            self._ready_event.clear()
            started = time.monotonic()
            self._emit("tunnel.starting", attempt=attempt)

            try:
                await self._provider.start()
            except Exception as exc:
                self._status = "degraded"
                self._error = f"Tunnel start failed: {exc}"
                self._emit("tunnel.error", error=self._error)
                attempt += 1
                continue

            # Poll readiness up to readiness_timeout_seconds
            became_ready = False
            while not self._stop_event.is_set():
                if await self._provider.ready():
                    became_ready = True
                    break
                elapsed = time.monotonic() - started
                if elapsed >= self._readiness_timeout:
                    break
                await asyncio.sleep(self._poll_interval)

            if self._stop_event.is_set():
                break

            if not became_ready:
                self._status = "degraded"
                self._ready = False
                self._error = (
                    f"Tunnel readiness timed out after {self._readiness_timeout:.1f}s "
                    f"(provider={self._provider_name})."
                )
                self._emit("tunnel.timeout", error=self._error)
                with contextlib.suppress(Exception):
                    await self._provider.stop()
                attempt += 1
                continue

            # Ready!
            self._startup_latency_ms = int((time.monotonic() - started) * 1000)
            self._status = "ready"
            self._ready = True
            self._error = None
            self._ready_event.set()
            attempt = 0
            self._emit(
                "tunnel.ready",
                public_url=self._provider.public_url,
                startup_latency_ms=self._startup_latency_ms,
            )

            # Monitor for unexpected tunnel crash/disconnect
            while not self._stop_event.is_set():
                await asyncio.sleep(self._monitor_interval)
                if self._stop_event.is_set():
                    break
                try:
                    still_ready = await self._provider.ready()
                except Exception:
                    still_ready = False
                if not still_ready:
                    self._status = "degraded"
                    self._ready = False
                    self._ready_event.clear()
                    self._error = "Tunnel process exited or became unready; restarting."
                    self._emit("tunnel.crashed", error=self._error)
                    with contextlib.suppress(Exception):
                        await self._provider.stop()
                    attempt = 1
                    break
