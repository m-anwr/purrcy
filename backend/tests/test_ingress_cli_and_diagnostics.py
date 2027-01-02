"""Tests for passive ingress discovery, diagnostics, interactive CLI pairing, and systemd."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import httpx
import pytest

from purrcy.config import HostConfig, ServerConfig
from purrcy.contracts import HostEndpoint, IngressDiagnostics
from purrcy.ingress import discover_ingress, is_loopback_url


class _FakeLLMRouter:
    async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
        return f"fake:{role}:{len(messages)}"

    async def stream_complete(
        self,
        role: str,
        messages: list[dict[str, Any]],
    ) -> AsyncIterator[str]:
        yield f"fake:{role}:{len(messages)}"


class _FakeEmbedder:
    model_name = "BAAI/bge-small-en-v1.5"
    dimension = 384
    ready = True

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.0] * 384 for _ in texts]


class _InMemorySecretStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)


class TestIngressDiscovery:
    async def test_local_only_when_tailscale_not_installed(self) -> None:
        cfg = HostConfig(server=ServerConfig(host="127.0.0.1", port=8787))
        ingress = await discover_ingress(cfg, which_fn=lambda _: None)

        assert ingress.tailscale_status == "not_installed"
        assert ingress.tailscale_dns_name is None
        assert len(ingress.endpoints) == 1
        assert ingress.endpoints[0].url == "http://127.0.0.1:8787"
        assert ingress.endpoints[0].scope == "local"

    async def test_detects_tailscale_funnel_and_serve_matching_configured_port(self) -> None:
        status_json = json.dumps(
            {
                "BackendState": "Running",
                "Self": {
                    "DNSName": "mybox.tail1234.ts.net.",
                    "TailscaleIPs": ["100.64.0.42", "fd7a:115c::42"],
                },
            }
        )
        serve_json = json.dumps(
            {
                "Web": {
                    "mybox.tail1234.ts.net:443": {
                        "Handlers": {"/": {"Proxy": "http://127.0.0.1:8787"}}
                    },
                    "mybox.tail1234.ts.net:8443": {
                        "Handlers": {"/": {"Proxy": "http://127.0.0.1:8787"}}
                    },
                    "mybox.tail1234.ts.net:10000": {
                        "Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}
                    },
                },
                "AllowFunnel": {
                    "mybox.tail1234.ts.net:443": True,
                },
            }
        )

        async def _fake_run(
            args: list[str],
            _env: Mapping[str, str],
            _timeout: float,
        ) -> tuple[int, str, str]:
            if args[1:] == ["status", "--json"]:
                return (0, status_json, "")
            if args[1:] == ["serve", "status", "--json"]:
                return (0, serve_json, "")
            return (1, "", "unexpected")

        cfg = HostConfig(
            server=ServerConfig(
                host="127.0.0.1",
                port=8787,
                public_url="https://purrcy.example.com/",
            )
        )
        ingress = await discover_ingress(
            cfg,
            which_fn=lambda name: "/usr/bin/tailscale" if name == "tailscale" else None,
            run_cmd=_fake_run,
        )

        assert ingress.tailscale_status == "funneling"
        assert ingress.tailscale_dns_name == "mybox.tail1234.ts.net"
        assert [ep.url for ep in ingress.endpoints] == [
            "https://purrcy.example.com",
            "https://mybox.tail1234.ts.net",
            "https://mybox.tail1234.ts.net:8443",
            "http://127.0.0.1:8787",
        ]
        assert [ep.source for ep in ingress.endpoints] == [
            "config",
            "tailscale_funnel",
            "tailscale_serve",
            "local",
        ]
        # Port 9999 on :10000 must NOT be included
        assert all(":10000" not in ep.url for ep in ingress.endpoints)

    async def test_detects_lan_and_direct_tailnet_http_only_when_non_loopback(self) -> None:
        status_json = json.dumps(
            {
                "BackendState": "Running",
                "Self": {
                    "DNSName": "laptop.tail.ts.net.",
                    "TailscaleIPs": ["100.77.1.5"],
                },
            }
        )

        async def _fake_run(
            args: list[str],
            _env: Mapping[str, str],
            _timeout: float,
        ) -> tuple[int, str, str]:
            if args[1:] == ["status", "--json"]:
                return (0, status_json, "")
            if args[1:] == ["serve", "status", "--json"]:
                return (0, "{}", "")
            return (1, "", "")

        # Loopback binding does NOT expose LAN or direct Tailscale HTTP
        cfg_loopback = HostConfig(server=ServerConfig(host="127.0.0.1", port=8787))
        ing_loopback = await discover_ingress(
            cfg_loopback,
            which_fn=lambda _: "/usr/bin/tailscale",
            run_cmd=_fake_run,
            detect_lan_ip=lambda: "192.168.1.42",
        )
        assert [ep.url for ep in ing_loopback.endpoints] == ["http://127.0.0.1:8787"]
        assert ing_loopback.tailscale_status == "running"

        # 0.0.0.0 binding exposes LAN IP and direct Tailscale HTTP
        cfg_lan = HostConfig(server=ServerConfig(host="0.0.0.0", port=8787))
        ing_lan = await discover_ingress(
            cfg_lan,
            which_fn=lambda _: "/usr/bin/tailscale",
            run_cmd=_fake_run,
            detect_lan_ip=lambda: "192.168.1.42",
        )
        assert [ep.url for ep in ing_lan.endpoints] == [
            "http://192.168.1.42:8787",
            "http://100.77.1.5:8787",
            "http://127.0.0.1:8787",
        ]
        assert [ep.source for ep in ing_lan.endpoints] == ["lan", "tailnet_http", "local"]

    def test_is_loopback_url(self) -> None:
        assert is_loopback_url("http://127.0.0.1:8787") is True
        assert is_loopback_url("http://localhost:8787") is True
        assert is_loopback_url("http://[::1]:8787") is True
        assert is_loopback_url("http://192.168.1.10:8787") is False
        assert is_loopback_url("https://mybox.tailnet.ts.net") is False


class TestDiagnosticsAndLogging:
    async def test_diagnostics_requires_auth_and_reports_informational_ingress(
        self,
        tmp_path: Path,
    ) -> None:
        from asgi_lifespan import LifespanManager

        from purrcy.admin_ipc import send_admin_request
        from purrcy.app import create_app
        from purrcy.deps import HostNodeDeps

        home = tmp_path / "home"

        async def _stub_ingress(_cfg: HostConfig) -> IngressDiagnostics:
            return IngressDiagnostics(
                bind_host="127.0.0.1",
                bind_port=8787,
                tailscale_status="funneling",
                tailscale_dns_name="diag-test.tailnet.ts.net",
                endpoints=[
                    HostEndpoint(
                        url="https://diag-test.tailnet.ts.net",
                        label="Tailscale Funnel (public)",
                        source="tailscale_funnel",
                        scope="public",
                    ),
                    HostEndpoint(
                        url="http://127.0.0.1:8787",
                        label="Localhost (this machine only)",
                        source="local",
                        scope="local",
                    ),
                ],
            )

        deps = HostNodeDeps(
            llm_router=_FakeLLMRouter(),
            embedder=_FakeEmbedder(),
            secret_store=_InMemorySecretStore(),
            ingress_probe=_stub_ingress,
            env={"PURRCY_HOME": str(home)},
        )
        app = create_app(deps=deps)

        async with LifespanManager(app):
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
                assert pair_ipc["host_url"] == "https://diag-test.tailnet.ts.net"
                assert len(pair_ipc["endpoints"]) == 2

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
                assert payload["ingress"]["tailscale_status"] == "funneling"
                assert (
                    payload["ingress"]["endpoints"][0]["url"] == "https://diag-test.tailnet.ts.net"
                )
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
                assert ipc_diag["diagnostics"]["ingress"]["tailscale_dns_name"] == (
                    "diag-test.tailnet.ts.net"
                )
                assert ipc_diag["diagnostics"]["sqlite"]["ready"] is True

    async def test_logging_to_file_toggle_controls_rotating_file_sink(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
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
        logger_with_file.emit("host.started", port=8787)
        logger_with_file.close()

        assert file_path.exists()
        file_records = [json.loads(line) for line in file_path.read_text().splitlines() if line]
        assert any(rec.get("event") == "host.started" for rec in file_records)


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
        assert "[server]" in text
        assert "public_url" in text
        assert "[tunnel]" not in text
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

        async def _stub_ingress(_cfg: HostConfig) -> IngressDiagnostics:
            return IngressDiagnostics(
                bind_host="127.0.0.1",
                bind_port=8787,
                tailscale_status="serving",
                tailscale_dns_name="status-cli.tailnet.ts.net",
                endpoints=[
                    HostEndpoint(
                        url="https://status-cli.tailnet.ts.net",
                        label="Tailscale Serve (tailnet)",
                        source="tailscale_serve",
                        scope="tailnet",
                    ),
                    HostEndpoint(
                        url="http://127.0.0.1:8787",
                        label="Localhost (this machine only)",
                        source="local",
                        scope="local",
                    ),
                ],
            )

        deps = HostNodeDeps(
            llm_router=_FakeLLMRouter(),
            embedder=_FakeEmbedder(),
            secret_store=_InMemorySecretStore(),
            ingress_probe=_stub_ingress,
            env={"PURRCY_HOME": str(home)},
        )
        app = create_app(deps=deps)

        async with LifespanManager(app):
            rc = await asyncio.to_thread(main, ["status"])
            assert rc == 0

        out = capsys.readouterr().out
        assert "status-cli.tailnet.ts.net" in out
        assert "Ingress:" in out
        assert "sqlite" in out.lower()
        assert "qdrant" in out.lower()

    async def test_cli_pair_skips_qr_for_localhost_only_and_prints_hint(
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

        async def _local_only(_cfg: HostConfig) -> IngressDiagnostics:
            return IngressDiagnostics(
                bind_host="127.0.0.1",
                bind_port=8787,
                tailscale_status="not_installed",
                endpoints=[
                    HostEndpoint(
                        url="http://127.0.0.1:8787",
                        label="Localhost (this machine only)",
                        source="local",
                        scope="local",
                    )
                ],
            )

        deps = HostNodeDeps(
            llm_router=_FakeLLMRouter(),
            embedder=_FakeEmbedder(),
            secret_store=_InMemorySecretStore(),
            ingress_probe=_local_only,
            env={"PURRCY_HOME": str(home)},
        )
        app = create_app(deps=deps)

        async with LifespanManager(app):
            rc = await asyncio.to_thread(main, ["pair"])
            assert rc == 0

        out = capsys.readouterr().out
        assert "no QR code for localhost" in out
        assert "tailscale serve --bg 8787" in out
        assert "http://127.0.0.1:8787" in out
        assert "▀" not in out  # segno compact QR uses block characters

    async def test_cli_pair_interactive_picker_selects_single_endpoint(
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

        async def _multi_ingress(_cfg: HostConfig) -> IngressDiagnostics:
            return IngressDiagnostics(
                bind_host="0.0.0.0",
                bind_port=8787,
                tailscale_status="funneling",
                endpoints=[
                    HostEndpoint(
                        url="https://box.tailnet.ts.net",
                        label="Tailscale Funnel (public)",
                        source="tailscale_funnel",
                        scope="public",
                    ),
                    HostEndpoint(
                        url="http://192.168.1.50:8787",
                        label="LAN (same Wi-Fi/router)",
                        source="lan",
                        scope="lan",
                    ),
                    HostEndpoint(
                        url="http://127.0.0.1:8787",
                        label="Localhost (this machine only)",
                        source="local",
                        scope="local",
                    ),
                ],
            )

        deps = HostNodeDeps(
            llm_router=_FakeLLMRouter(),
            embedder=_FakeEmbedder(),
            secret_store=_InMemorySecretStore(),
            ingress_probe=_multi_ingress,
            env={"PURRCY_HOME": str(home)},
        )
        app = create_app(deps=deps)

        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr("builtins.input", lambda _prompt="": "2")

        async with LifespanManager(app):
            rc = await asyncio.to_thread(main, ["pair"])
            assert rc == 0

        out = capsys.readouterr().out
        assert "[1] Tailscale Funnel (public)" in out
        assert "[2] LAN (same Wi-Fi/router)" in out
        assert "Host Node URL: http://192.168.1.50:8787" in out
        assert "Scan this QR code with your phone (LAN (same Wi-Fi/router))" in out

    def test_cli_doctor_reports_informational_ingress_without_failing(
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
            '[server]\nhost = "127.0.0.1"\nport = 8787\n\n[security]\nsecret_store = "vault"\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("PURRCY_HOME", str(home))
        monkeypatch.setenv("PURRCY_VAULT_KEY_FILE", str(key_file))
        monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))

        rc_ok = main(["doctor"])
        out_ok = capsys.readouterr().out
        assert rc_ok == 0
        assert "python" in out_ok.lower()
        assert "secret_store" in out_ok.lower()
        assert "ingress" in out_ok.lower()
        assert "config" in out_ok.lower()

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

    def test_launchd_service_install_and_uninstall_on_darwin(
        self,
        tmp_path: Path,
    ) -> None:
        import plistlib

        from purrcy.ops import LAUNCHD_LABEL, install_host_service, uninstall_host_service

        fake_home = tmp_path / "mac-home"
        env = {
            "HOME": str(fake_home),
            "PURRCY_HOME": str(tmp_path / "purrcy-home"),
            "PATH": str(tmp_path / "empty-bin"),
        }

        res = install_host_service(env=env, platform_name="darwin")
        assert res.manager == "launchd"
        expected_plist = fake_home / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        assert res.unit_path == expected_plist
        assert expected_plist.exists()

        parsed = plistlib.loads(expected_plist.read_bytes())
        assert parsed["Label"] == LAUNCHD_LABEL
        assert parsed["RunAtLoad"] is True
        assert parsed["KeepAlive"] == {"SuccessfulExit": False}
        assert parsed["EnvironmentVariables"] == {"PYTHONUNBUFFERED": "1"}
        assert "start" in parsed["ProgramArguments"]
        assert parsed["StandardOutPath"].endswith("launchd.log")

        manager, removed_path, _ok, _note = uninstall_host_service(env=env, platform_name="darwin")
        assert manager == "launchd"
        assert removed_path == expected_plist
        assert not expected_plist.exists()

    def test_doctor_warns_when_darwin_admin_socket_path_exceeds_limit(
        self,
        tmp_path: Path,
    ) -> None:
        from purrcy.ops import run_doctor

        deep_home = tmp_path / ("a" * 60) / ("b" * 60)
        deep_home.mkdir(parents=True, exist_ok=True)
        key_file = tmp_path / "vault.key"
        key_file.write_text("doctor-darwin-test-key", encoding="utf-8")
        (deep_home / "config.toml").write_text(
            '[security]\nsecret_store = "vault"\n',
            encoding="utf-8",
        )
        env = {
            "PURRCY_HOME": str(deep_home),
            "PURRCY_VAULT_KEY_FILE": str(key_file),
            "PATH": str(tmp_path / "empty-bin"),
        }

        checks = run_doctor(env=env, platform_name="darwin")
        sock_checks = [c for c in checks if c.name == "admin_socket"]
        assert len(sock_checks) == 1
        assert sock_checks[0].status == "warn"
        assert "PURRCY_RUNTIME_DIR" in sock_checks[0].detail
