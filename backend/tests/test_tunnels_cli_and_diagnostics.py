"""Tests for TunnelProvider adapters, TunnelSupervisor, diagnostics, CLI, and systemd."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from purrcy.tunnels import (
    CloudflaredNamedTunnelProvider,
    CloudflaredQuickTunnelProvider,
    NoneTunnelProvider,
    TailscaleFunnelTunnelProvider,
    TunnelSupervisor,
)


class _FakeProcess:
    """Minimal asyncio.subprocess.Process double for testing tunnel adapters."""

    def __init__(
        self,
        *,
        stdout_lines: list[bytes] | None = None,
        stderr_lines: list[bytes] | None = None,
        exit_code: int | None = None,
    ) -> None:
        self.returncode: int | None = exit_code
        self.terminated = False
        self.killed = False
        self._wait_event = asyncio.Event()
        if exit_code is not None:
            self._wait_event.set()
        self.stdout = _FakeStreamReader(stdout_lines or [])
        self.stderr = _FakeStreamReader(stderr_lines or [])

    def terminate(self) -> None:
        self.terminated = True
        if self.returncode is None:
            self.returncode = 0
        self._wait_event.set()

    def kill(self) -> None:
        self.killed = True
        if self.returncode is None:
            self.returncode = -9
        self._wait_event.set()

    async def wait(self) -> int:
        await self._wait_event.wait()
        return self.returncode if self.returncode is not None else 0

    async def communicate(self) -> tuple[bytes, bytes]:
        out = b"".join(self.stdout.remaining())
        err = b"".join(self.stderr.remaining())
        if self.returncode is None:
            self.returncode = 0
        self._wait_event.set()
        return out, err


class _FakeStreamReader:
    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    def remaining(self) -> list[bytes]:
        rest = list(self._lines)
        self._lines.clear()
        return rest

    async def readline(self) -> bytes:
        if not self._lines:
            await asyncio.sleep(0.01)
            return b""
        return self._lines.pop(0)


class _ScriptedTunnelProvider:
    """FakeTunnelProvider supporting delayed readiness, timeouts, and simulated crashes."""

    def __init__(
        self,
        *,
        ready_after_checks: int = 0,
        crash_after_ready_checks: int | None = None,
        public_url: str | None = "https://fake.trycloudflare.com",
        fail_start_times: int = 0,
    ) -> None:
        self.public_url: str | None = None
        self._target_url = public_url
        self._ready_after_checks = ready_after_checks
        self._crash_after_ready_checks = crash_after_ready_checks
        self._fail_start_times = fail_start_times
        self.start_calls = 0
        self.stop_calls = 0
        self._ready_checks = 0
        self._running = False

    async def start(self) -> None:
        self.start_calls += 1
        if self.start_calls <= self._fail_start_times:
            raise RuntimeError("simulated tunnel start failure")
        self._running = True
        self._ready_checks = 0
        self.public_url = self._target_url

    async def stop(self) -> None:
        self.stop_calls += 1
        self._running = False
        self.public_url = None

    async def ready(self) -> bool:
        if not self._running:
            return False
        self._ready_checks += 1
        if self._ready_checks <= self._ready_after_checks:
            return False
        if (
            self._crash_after_ready_checks is not None
            and self.start_calls == 1
            and self._ready_checks > self._crash_after_ready_checks
        ):
            self._running = False
            self.public_url = None
            return False
        return True


class TestTunnelProviders:
    async def test_none_tunnel_provider_boots_cleanly_local_only(self) -> None:
        provider = NoneTunnelProvider()
        await provider.start()
        assert provider.public_url is None
        assert await provider.ready() is True
        await provider.stop()
        assert provider.public_url is None

    async def test_cloudflared_named_passes_token_strictly_via_env_and_polls_ready(self) -> None:
        spawned: list[tuple[tuple[str, ...], dict[str, str]]] = []
        fake_proc = _FakeProcess()

        async def fake_spawn(
            *args: str,
            env: dict[str, str] | None = None,
            **_kwargs: Any,
        ) -> _FakeProcess:
            spawned.append((args, dict(env or {})))
            return fake_proc

        probe_calls = 0

        async def fake_probe(url: str) -> bool:
            nonlocal probe_calls
            probe_calls += 1
            assert url.endswith("/ready")
            return probe_calls >= 2

        provider = CloudflaredNamedTunnelProvider(
            tunnel_token="cf-secret-token-xyz",
            public_url="https://purrcy.example.com",
            metrics_port=20241,
            spawn_process=fake_spawn,
            probe_ready=fake_probe,
        )
        await provider.start()

        assert len(spawned) == 1
        argv, proc_env = spawned[0]
        assert "cf-secret-token-xyz" not in " ".join(argv)
        assert proc_env["TUNNEL_TOKEN"] == "cf-secret-token-xyz"
        assert "--metrics" in argv
        assert "127.0.0.1:20241" in argv

        assert await provider.ready() is False
        assert await provider.ready() is True
        assert provider.public_url == "https://purrcy.example.com"

        await provider.stop()
        assert fake_proc.terminated is True

    async def test_cloudflared_quick_extracts_trycloudflare_url(self) -> None:
        spawned_argv: list[tuple[str, ...]] = []
        fake_proc = _FakeProcess(
            stderr_lines=[
                b"INF Requesting new quick Tunnel on trycloudflare.com...\n",
                b"INF |  https://purple-cat-1234.trycloudflare.com  |\n",
            ]
        )

        async def fake_spawn(*args: str, **_kwargs: Any) -> _FakeProcess:
            spawned_argv.append(args)
            return fake_proc

        provider = CloudflaredQuickTunnelProvider(
            target_url="http://127.0.0.1:8787",
            metrics_port=20242,
            spawn_process=fake_spawn,
            probe_ready=lambda _url: asyncio.sleep(0, result=True),
        )
        await provider.start()

        for _ in range(20):
            if await provider.ready():
                break
            await asyncio.sleep(0.01)

        assert provider.public_url == "https://purple-cat-1234.trycloudflare.com"
        assert await provider.ready() is True
        assert "--url" in spawned_argv[0]
        assert "http://127.0.0.1:8787" in spawned_argv[0]

        await provider.stop()
        assert fake_proc.terminated is True

    async def test_tailscale_funnel_resolves_ts_net_url(self) -> None:
        funnel_proc = _FakeProcess()
        status_json = b'{"Self": {"DNSName": "workstation.tail1234.ts.net."}}'

        async def fake_spawn(*args: str, **_kwargs: Any) -> _FakeProcess:
            if "status" in args:
                return _FakeProcess(stdout_lines=[status_json], exit_code=0)
            return funnel_proc

        provider = TailscaleFunnelTunnelProvider(
            local_port=8787,
            spawn_process=fake_spawn,
        )
        await provider.start()
        assert await provider.ready() is True
        assert provider.public_url == "https://workstation.tail1234.ts.net"

        await provider.stop()
        assert funnel_proc.terminated is True


class TestTunnelSupervisor:
    async def test_supervisor_reaches_ready_within_timeout(self) -> None:
        provider = _ScriptedTunnelProvider(ready_after_checks=1)
        supervisor = TunnelSupervisor(
            provider=provider,
            provider_name="cloudflared_quick",
            readiness_timeout_seconds=1.0,
            poll_interval_seconds=0.01,
            monitor_interval_seconds=0.02,
        )
        supervisor.start_background()
        try:
            ready = await supervisor.wait_until_ready(timeout=1.0)
            assert ready is True
            snap = supervisor.snapshot()
            assert snap.status == "ready"
            assert snap.ready is True
            assert snap.public_url == "https://fake.trycloudflare.com"
            assert snap.startup_latency_ms is not None
            assert snap.startup_latency_ms < 10_000
        finally:
            await supervisor.stop()

    async def test_supervisor_marks_degraded_on_readiness_timeout(self) -> None:
        provider = _ScriptedTunnelProvider(ready_after_checks=999)
        supervisor = TunnelSupervisor(
            provider=provider,
            provider_name="cloudflared_named",
            readiness_timeout_seconds=0.08,
            poll_interval_seconds=0.01,
            monitor_interval_seconds=0.05,
            base_backoff_seconds=0.05,
        )
        supervisor.start_background()
        try:
            ready = await supervisor.wait_until_ready(timeout=0.15)
            assert ready is False
            snap = supervisor.snapshot()
            assert snap.status == "degraded"
            assert snap.ready is False
            assert snap.error is not None
            assert "timed out" in snap.error.lower()
        finally:
            await supervisor.stop()

    async def test_supervisor_restarts_crashed_tunnel_with_exponential_backoff(self) -> None:
        provider = _ScriptedTunnelProvider(
            ready_after_checks=0,
            crash_after_ready_checks=1,
            fail_start_times=0,
        )
        backoff_sleeps: list[float] = []

        async def record_sleep(delay: float) -> None:
            backoff_sleeps.append(delay)
            await asyncio.sleep(0.005)

        supervisor = TunnelSupervisor(
            provider=provider,
            provider_name="cloudflared_quick",
            readiness_timeout_seconds=1.0,
            poll_interval_seconds=0.005,
            monitor_interval_seconds=0.01,
            base_backoff_seconds=1.0,
            max_backoff_seconds=15.0,
            sleep_fn=record_sleep,
        )
        supervisor.start_background()
        try:
            # Wait for initial ready, crash detection, and restart back to ready
            for _ in range(100):
                if provider.start_calls >= 2 and supervisor.snapshot().ready:
                    break
                await asyncio.sleep(0.01)

            assert provider.start_calls >= 2
            assert supervisor.snapshot().ready is True
            assert supervisor.snapshot().restart_count >= 1
            assert any(d >= 1.0 for d in backoff_sleeps)
        finally:
            await supervisor.stop()
            assert provider.stop_calls >= 1


class _FakeLLMRouter:
    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return f"fake:{role}:{len(messages)}"

    async def stream_complete(
        self, role: str, messages: list[dict[str, Any]]
    ) -> AsyncIterator[str]:
        yield f"fake:{role}:{len(messages)}"


class _FakeEmbedder:
    model_name = "BAAI/bge-small-en-v1.5"
    dimension = 384
    ready = True

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1, 0.2, 0.3] for _ in texts]


class _InMemorySecretStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)


class TestDiagnosticsAndLogging:
    async def test_diagnostics_requires_auth_and_reports_subsystems_and_admin_ipc(
        self,
        tmp_path: Path,
    ) -> None:
        from asgi_lifespan import LifespanManager

        from purrcy.admin_ipc import send_admin_request
        from purrcy.app import create_app
        from purrcy.deps import HostNodeDeps

        home = tmp_path / "home"
        tunnel = _ScriptedTunnelProvider(
            ready_after_checks=0,
            public_url="https://diag-test.trycloudflare.com",
        )
        deps = HostNodeDeps(
            llm_router=_FakeLLMRouter(),
            embedder=_FakeEmbedder(),
            secret_store=_InMemorySecretStore(),
            tunnel_provider=tunnel,
            env={
                "PURRCY_HOME": str(home),
                "PURRCY_TUNNEL_PROVIDER": "cloudflared_quick",
            },
        )
        app = create_app(deps=deps)

        async with LifespanManager(app):
            # Wait briefly for concurrent tunnel supervisor to reach ready
            await app.state.tunnel_supervisor.wait_until_ready(timeout=2.0)

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                unauth = await client.get("/api/diagnostics")
                assert unauth.status_code == 401

                # Pair a device via admin.sock
                pair_ipc = await asyncio.to_thread(
                    send_admin_request,
                    app.state.paths.admin_sock,
                    {"action": "pair.create"},
                )
                assert pair_ipc["ok"] is True
                assert pair_ipc["host_url"] == "https://diag-test.trycloudflare.com"

                pair_resp = await client.post(
                    "/api/auth/pair",
                    json={"code": pair_ipc["code"], "device_name": "Diag Browser"},
                )
                assert pair_resp.status_code == 200
                token = pair_resp.json()["access_token"]

                diag_resp = await client.get(
                    "/api/diagnostics",
                    headers={"Authorization": f"Bearer {token}"},
                )
                assert diag_resp.status_code == 200
                payload = diag_resp.json()

                assert payload["status"] == "ok"
                assert payload["tunnel"]["provider"] == "cloudflared_quick"
                assert payload["tunnel"]["ready"] is True
                assert payload["tunnel"]["public_url"] == "https://diag-test.trycloudflare.com"
                assert payload["tunnel"]["startup_latency_ms"] is not None
                assert payload["sqlite"]["ready"] is True
                assert payload["sqlite"]["schema_version"] >= 2
                assert payload["qdrant"]["ready"] is True
                assert payload["embedder"]["ready"] is True
                assert payload["embedder"]["model_name"] == "BAAI/bge-small-en-v1.5"
                assert payload["secret_store"]["ready"] is True
                assert payload["memory_queue"]["extraction_queue_depth"] == 0
                assert "active_model" in payload["model"]

                # Also accessible over admin.sock without Bearer JWT
                ipc_diag = await asyncio.to_thread(
                    send_admin_request,
                    app.state.paths.admin_sock,
                    {"action": "diagnostics"},
                )
                assert ipc_diag["ok"] is True
                assert ipc_diag["diagnostics"]["tunnel"]["public_url"] == (
                    "https://diag-test.trycloudflare.com"
                )
                assert ipc_diag["diagnostics"]["sqlite"]["ready"] is True

    async def test_logging_to_file_toggle_controls_rotating_file_sink(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        import json

        from purrcy.traces import StructuredTraceLogger

        no_file_path = tmp_path / "disabled.jsonl"
        logger_stdout_only = StructuredTraceLogger(log_file=no_file_path, to_file=False)
        logger_stdout_only.emit("host.started", port=8787)
        logger_stdout_only.close()

        assert not no_file_path.exists()
        captured = capsys.readouterr()
        lines = [line for line in captured.out.splitlines() if line.strip()]
        assert any(json.loads(line).get("event") == "host.started" for line in lines)

        file_path = tmp_path / "enabled.jsonl"
        logger_with_file = StructuredTraceLogger(log_file=file_path, to_file=True)
        logger_with_file.emit("tunnel.ready", public_url="https://example.trycloudflare.com")
        logger_with_file.close()

        assert file_path.exists()
        file_records = [json.loads(line) for line in file_path.read_text().splitlines() if line]
        assert any(rec.get("event") == "tunnel.ready" for rec in file_records)


class TestCLIOperations:
    def test_cli_init_generates_commented_config(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from purrcy.cli import main

        home = tmp_path / "home"
        monkeypatch.setenv("PURRCY_HOME", str(home))
        rc = main(["init"])
        assert rc == 0
        cfg_file = home / "config.toml"
        assert cfg_file.exists()
        text = cfg_file.read_text(encoding="utf-8")
        assert "[tunnel]" in text
        assert "[logging]" in text
        assert "Initialized config" in capsys.readouterr().out

    async def test_cli_status_queries_diagnostics_over_admin_sock(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from asgi_lifespan import LifespanManager

        from purrcy.app import create_app
        from purrcy.cli import main
        from purrcy.deps import HostNodeDeps

        home = tmp_path / "home"
        monkeypatch.setenv("PURRCY_HOME", str(home))
        tunnel = _ScriptedTunnelProvider(
            ready_after_checks=0,
            public_url="https://status-cli.trycloudflare.com",
        )
        deps = HostNodeDeps(
            llm_router=_FakeLLMRouter(),
            embedder=_FakeEmbedder(),
            secret_store=_InMemorySecretStore(),
            tunnel_provider=tunnel,
            env={
                "PURRCY_HOME": str(home),
                "PURRCY_TUNNEL_PROVIDER": "cloudflared_quick",
            },
        )
        app = create_app(deps=deps)

        async with LifespanManager(app):
            await app.state.tunnel_supervisor.wait_until_ready(timeout=2.0)
            rc = await asyncio.to_thread(main, ["status"])
            assert rc == 0

        out = capsys.readouterr().out
        assert "status-cli.trycloudflare.com" in out
        assert "cloudflared_quick" in out
        assert "sqlite" in out.lower()
        assert "qdrant" in out.lower()

    def test_cli_doctor_reports_checks_and_detects_missing_tunnel_binary(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from purrcy.cli import main

        home = tmp_path / "home"
        home.mkdir(parents=True, exist_ok=True)
        key_file = tmp_path / "vault.key"
        key_file.write_text("doctor-test-vault-passphrase", encoding="utf-8")
        (home / "config.toml").write_text(
            '[tunnel]\nprovider = "none"\n\n[security]\nsecret_store = "vault"\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("PURRCY_HOME", str(home))
        monkeypatch.setenv("PURRCY_VAULT_KEY_FILE", str(key_file))

        rc_ok = main(["doctor"])
        out_ok = capsys.readouterr().out
        assert rc_ok == 0
        assert "python" in out_ok.lower()
        assert "secret_store" in out_ok.lower() or "secret store" in out_ok.lower()
        assert "config" in out_ok.lower()

        # Now require cloudflared but simulate missing binary via PATH
        (home / "config.toml").write_text(
            '[tunnel]\nprovider = "cloudflared_quick"\n\n[security]\nsecret_store = "vault"\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
        rc_fail = main(["doctor"])
        out_fail = capsys.readouterr().out
        assert rc_fail == 1
        assert "cloudflared" in out_fail.lower()

    def test_cli_service_install_and_uninstall_writes_systemd_user_unit(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from purrcy.cli import main

        xdg_config = tmp_path / "xdg-config"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_config))
        monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))

        rc_install = main(["service", "install"])
        out_install = capsys.readouterr().out
        assert rc_install == 0
        unit_path = xdg_config / "systemd" / "user" / "purrcy.service"
        assert unit_path.exists()
        unit_text = unit_path.read_text(encoding="utf-8")
        assert "Restart=on-failure" in unit_text
        assert "start" in unit_text
        assert "loginctl enable-linger" in out_install

        rc_uninstall = main(["service", "uninstall"])
        assert rc_uninstall == 0
        assert not unit_path.exists()
