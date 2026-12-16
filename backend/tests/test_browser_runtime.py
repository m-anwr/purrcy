"""Tests for browser automation config, runtime provisioning CLI, and diagnostics."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from purrcy.config import HostConfig, load_config_readonly, load_or_create_config
from purrcy.paths import resolve_paths


class TestBrowserConfigAndPaths:
    def test_default_browser_config_values_and_toml_template(self, tmp_path: Path) -> None:
        config_file = tmp_path / "config.toml"
        cfg = load_or_create_config(config_file, env={})

        raw = config_file.read_text(encoding="utf-8")
        assert "[browser]" in raw
        assert isinstance(cfg, HostConfig)
        assert cfg.browser.enabled is True
        assert cfg.browser.channel == "chromium"
        assert cfg.browser.idle_timeout_minutes == 15
        assert cfg.browser.downloads_dir == ""
        assert cfg.browser.allowed_origins == []
        assert cfg.browser.blocked_origins == []
        assert cfg.browser.trace_screenshot_retention_days == 7
        assert cfg.browser.trace_screenshot_max_mb == 250

    def test_browser_config_parses_toml_and_env_overrides(self, tmp_path: Path) -> None:
        config_file = tmp_path / "config.toml"
        config_file.write_text(
            "[browser]\n"
            "enabled = true\n"
            'channel = "chrome"\n'
            "idle_timeout_minutes = 30\n"
            'downloads_dir = "/tmp/custom-downloads"\n'
            'allowed_origins = ["https://docs.python.org"]\n'
            'blocked_origins = ["https://evil.example"]\n'
            "trace_screenshot_retention_days = 14\n"
            "trace_screenshot_max_mb = 500\n",
            encoding="utf-8",
        )

        cfg = load_config_readonly(
            config_file,
            env={
                "PURRCY_BROWSER_CHANNEL": "msedge",
                "PURRCY_BROWSER_ALLOWED_ORIGINS": "https://a.example, https://b.example",
                "PURRCY_BROWSER_IDLE_TIMEOUT_MINUTES": "20",
            },
        )
        assert cfg.browser.channel == "msedge"
        assert cfg.browser.idle_timeout_minutes == 20
        assert cfg.browser.downloads_dir == "/tmp/custom-downloads"
        assert cfg.browser.allowed_origins == ["https://a.example", "https://b.example"]
        assert cfg.browser.blocked_origins == ["https://evil.example"]
        assert cfg.browser.trace_screenshot_retention_days == 14
        assert cfg.browser.trace_screenshot_max_mb == 500

    def test_browser_config_rejects_invalid_channel(self, tmp_path: Path) -> None:
        config_file = tmp_path / "config.toml"
        config_file.write_text('[browser]\nchannel = "firefox"\n', encoding="utf-8")

        with pytest.raises(ValidationError):
            load_config_readonly(config_file, env={})

    def test_host_paths_expose_browser_directories(self, tmp_path: Path) -> None:
        home = tmp_path / "purrcy-home"
        paths = resolve_paths({"PURRCY_HOME": str(home)})

        assert paths.browser_runtime_dir == home / "browser-runtime"
        assert paths.playwright_browsers_dir == home / "browser-runtime" / "browsers"
        assert paths.browser_profile_dir == home / "browser-profile"
        assert paths.browser_downloads_dir == home / "browser-downloads"
        assert paths.browser_traces_dir == home / "browser-traces"


class TestBrowserRuntimeProvisioning:
    def test_install_succeeds_with_node_20_plus_and_pinned_package(self, tmp_path: Path) -> None:
        import json

        from purrcy.browser_runtime import (
            PINNED_PLAYWRIGHT_MCP_VERSION,
            CommandResult,
            install_browser_runtime,
        )

        home = tmp_path / "home"
        paths = resolve_paths({"PURRCY_HOME": str(home)})
        cfg = load_config_readonly(paths.config_file, env={})

        invoked: list[tuple[list[str], Path | None, dict[str, str]]] = []

        def fake_which(cmd: str) -> str | None:
            return f"/usr/bin/{cmd}" if cmd in {"node", "npm"} else None

        def fake_run(
            argv: list[str],
            cwd: Path | None,
            env: dict[str, str] | None,
        ) -> CommandResult:
            invoked.append((list(argv), cwd, dict(env or {})))
            if argv[:2] == ["/usr/bin/node", "--version"]:
                return CommandResult(0, "v22.14.0\n", "")
            if argv[0] == "/usr/bin/npm":
                pkg_dir = paths.browser_runtime_dir / "node_modules" / "@playwright" / "mcp"
                pkg_dir.mkdir(parents=True, exist_ok=True)
                pkg_payload = {
                    "name": "@playwright/mcp",
                    "version": PINNED_PLAYWRIGHT_MCP_VERSION,
                }
                (pkg_dir / "package.json").write_text(
                    json.dumps(pkg_payload),
                    encoding="utf-8",
                )
                bin_dir = paths.browser_runtime_dir / "node_modules" / ".bin"
                bin_dir.mkdir(parents=True, exist_ok=True)
                (bin_dir / "playwright-mcp").write_text("#!/bin/sh\n", encoding="utf-8")
                (bin_dir / "playwright").write_text("#!/bin/sh\n", encoding="utf-8")
                return CommandResult(0, "added 12 packages\n", "")
            if "playwright" in argv[0] and argv[1:] == ["install", "chromium"]:
                (paths.playwright_browsers_dir / "chromium-1169").mkdir(parents=True, exist_ok=True)
                return CommandResult(0, "Chromium downloaded\n", "")
            return CommandResult(1, "", f"unexpected command: {argv}")

        res = install_browser_runtime(
            paths,
            cfg,
            which=fake_which,
            run_cmd=fake_run,
            env={"PATH": "/usr/bin"},
            platform_name="linux",
        )

        assert res.ok is True
        assert res.node_version == "22.14.0"
        assert res.playwright_mcp_version == PINNED_PLAYWRIGHT_MCP_VERSION
        # Never uses npx
        assert all("npx" not in cmd[0] for cmd, _, _ in invoked)
        # Uses pinned version in npm install
        npm_calls = [cmd for cmd, _, _ in invoked if cmd[0] == "/usr/bin/npm"]
        assert len(npm_calls) == 1
        assert f"@playwright/mcp@{PINNED_PLAYWRIGHT_MCP_VERSION}" in npm_calls[0]
        # Passes PLAYWRIGHT_BROWSERS_PATH under Purrcy runtime dir
        pw_calls = [(cmd, call_env) for cmd, _, call_env in invoked if "playwright" in cmd[0]]
        assert len(pw_calls) == 1
        assert pw_calls[0][1]["PLAYWRIGHT_BROWSERS_PATH"] == str(paths.playwright_browsers_dir)

    def test_install_fails_with_hint_when_node_missing_or_old(self, tmp_path: Path) -> None:
        from purrcy.browser_runtime import CommandResult, install_browser_runtime

        paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "home")})
        cfg = load_config_readonly(paths.config_file, env={})

        # Missing node
        res_missing = install_browser_runtime(
            paths,
            cfg,
            which=lambda _cmd: None,
            run_cmd=lambda _a, _c, _e: CommandResult(0, "", ""),
        )
        assert res_missing.ok is False
        assert res_missing.hint is not None
        assert "Node.js 20+" in res_missing.hint

        # Too old node (v18.19.0)
        res_old = install_browser_runtime(
            paths,
            cfg,
            which=lambda cmd: f"/usr/bin/{cmd}" if cmd in {"node", "npm"} else None,
            run_cmd=lambda _a, _c, _e: CommandResult(0, "v18.19.0\n", ""),
        )
        assert res_old.ok is False
        assert res_old.node_version == "18.19.0"
        assert res_old.hint is not None
        assert "20+" in res_old.hint

    def test_install_surfaces_linux_system_deps_guidance_on_chromium_failure(
        self, tmp_path: Path
    ) -> None:
        from purrcy.browser_runtime import CommandResult, install_browser_runtime

        paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "home")})
        cfg = load_config_readonly(paths.config_file, env={})

        def fake_run(
            argv: list[str],
            _cwd: Path | None,
            _env: dict[str, str] | None,
        ) -> CommandResult:
            if argv[:2] == ["/usr/bin/node", "--version"]:
                return CommandResult(0, "v20.18.0\n", "")
            if argv[0] == "/usr/bin/npm":
                bin_dir = paths.browser_runtime_dir / "node_modules" / ".bin"
                bin_dir.mkdir(parents=True, exist_ok=True)
                (bin_dir / "playwright").write_text("#!/bin/sh\n", encoding="utf-8")
                return CommandResult(0, "", "")
            return CommandResult(1, "", "Host system is missing dependencies to run browsers")

        res = install_browser_runtime(
            paths,
            cfg,
            which=lambda cmd: f"/usr/bin/{cmd}" if cmd in {"node", "npm"} else None,
            run_cmd=fake_run,
            platform_name="linux",
        )
        assert res.ok is False
        assert res.hint is not None
        assert "install-deps chromium" in res.hint

    def test_status_reports_not_installed_ready_disabled_and_profile_size(
        self, tmp_path: Path
    ) -> None:
        import json

        from purrcy.browser_runtime import (
            PINNED_PLAYWRIGHT_MCP_VERSION,
            CommandResult,
            inspect_browser_runtime,
        )

        paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "home")})
        cfg = load_config_readonly(paths.config_file, env={})

        # Not installed initially
        st_missing = inspect_browser_runtime(
            paths,
            cfg,
            which=lambda cmd: f"/usr/bin/{cmd}" if cmd == "node" else None,
            run_cmd=lambda _a, _c, _e: CommandResult(0, "v22.1.0\n", ""),
        )
        assert st_missing.status == "not_installed"
        assert st_missing.node_version == "22.1.0"
        assert st_missing.playwright_mcp_version == PINNED_PLAYWRIGHT_MCP_VERSION
        assert st_missing.install_hint is not None
        assert "purrcy browser install" in st_missing.install_hint
        assert st_missing.profile_size_bytes == 0

        # Populate runtime + chromium + profile data
        pkg_dir = paths.browser_runtime_dir / "node_modules" / "@playwright" / "mcp"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "package.json").write_text(
            json.dumps({"name": "@playwright/mcp", "version": PINNED_PLAYWRIGHT_MCP_VERSION}),
            encoding="utf-8",
        )
        bin_dir = paths.browser_runtime_dir / "node_modules" / ".bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        (bin_dir / "playwright-mcp").write_text("#!/bin/sh\n", encoding="utf-8")
        (paths.playwright_browsers_dir / "chromium-1169").mkdir(parents=True, exist_ok=True)
        paths.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        (paths.browser_profile_dir / "Cookies").write_bytes(b"1234567890")

        st_ready = inspect_browser_runtime(
            paths,
            cfg,
            which=lambda cmd: f"/usr/bin/{cmd}" if cmd == "node" else None,
            run_cmd=lambda _a, _c, _e: CommandResult(0, "v22.1.0\n", ""),
        )
        assert st_ready.status == "ready"
        assert st_ready.installed_playwright_mcp_version == PINNED_PLAYWRIGHT_MCP_VERSION
        assert st_ready.profile_size_bytes == 10
        assert st_ready.install_hint is None

        # Live running / handed_off with lease owner
        st_running = inspect_browser_runtime(
            paths,
            cfg,
            which=lambda cmd: f"/usr/bin/{cmd}" if cmd == "node" else None,
            run_cmd=lambda _a, _c, _e: CommandResult(0, "v22.1.0\n", ""),
            active_lease_owner="task:abc",
            live_status="running",
        )
        assert st_running.status == "running"
        assert st_running.active_lease_owner == "task:abc"

        # Disabled in config
        cfg_disabled = load_config_readonly(
            paths.config_file,
            env={"PURRCY_BROWSER_ENABLED": "false"},
        )
        st_disabled = inspect_browser_runtime(
            paths,
            cfg_disabled,
            which=lambda _cmd: None,
            run_cmd=lambda _a, _c, _e: CommandResult(1, "", ""),
        )
        assert st_disabled.status == "disabled"
        assert st_disabled.install_hint is None

    def test_reset_profile_wipes_recreates_0700_and_respects_active_lease(
        self, tmp_path: Path
    ) -> None:
        import stat

        from purrcy.browser_runtime import reset_browser_profile

        paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "home")})
        paths.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        cookie_file = paths.browser_profile_dir / "Cookies"
        cookie_file.write_text("secret-cookie", encoding="utf-8")

        # Refuses when lease is held without --force
        refused = reset_browser_profile(paths, force=False, active_lease_owner="turn:t1")
        assert refused.ok is False
        assert "turn:t1" in refused.message
        assert cookie_file.exists()

        # Succeeds when --force is passed
        forced = reset_browser_profile(paths, force=True, active_lease_owner="turn:t1")
        assert forced.ok is True
        assert paths.browser_profile_dir.exists()
        assert not cookie_file.exists()
        mode = stat.S_IMODE(paths.browser_profile_dir.stat().st_mode)
        assert mode == 0o700


class TestBrowserCLIAndDiagnostics:
    def test_cli_browser_status_json_and_human_output(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        import json

        from purrcy.cli import main

        home = tmp_path / "home"
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text(
            '[browser]\nenabled = true\nchannel = "chromium"\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("PURRCY_HOME", str(home))
        monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))

        rc_json = main(["browser", "status", "--json"])
        assert rc_json == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["status"] == "not_installed"
        assert payload["channel"] == "chromium"
        assert payload["profile_dir"] == str(home / "browser-profile")
        assert payload["install_hint"] is not None

        rc_text = main(["browser", "status"])
        assert rc_text == 0
        out = capsys.readouterr().out
        assert "not_installed" in out
        assert "chromium" in out

    def test_cli_browser_install_reports_failure_hint_and_success(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from purrcy.browser_runtime import BrowserInstallResult
        from purrcy.cli import main
        from purrcy.paths import HostPaths

        home = tmp_path / "home"
        monkeypatch.setenv("PURRCY_HOME", str(home))

        def fake_install_fail(paths: HostPaths, _cfg: HostConfig) -> BrowserInstallResult:
            return BrowserInstallResult(
                ok=False,
                node_version=None,
                playwright_mcp_version="0.0.68",
                runtime_dir=paths.browser_runtime_dir,
                browsers_dir=paths.playwright_browsers_dir,
                message="Node.js 20+ missing",
                hint="Install Node.js 20+",
            )

        monkeypatch.setattr("purrcy.cli.install_browser_runtime", fake_install_fail)
        rc_fail = main(["browser", "install"])
        assert rc_fail == 1
        err = capsys.readouterr().err
        assert "Node.js 20+ missing" in err
        assert "Install Node.js 20+" in err

        def fake_install_ok(paths: HostPaths, _cfg: HostConfig) -> BrowserInstallResult:
            return BrowserInstallResult(
                ok=True,
                node_version="22.14.0",
                playwright_mcp_version="0.0.68",
                runtime_dir=paths.browser_runtime_dir,
                browsers_dir=paths.playwright_browsers_dir,
                message="Installed @playwright/mcp@0.0.68",
                hint=None,
            )

        monkeypatch.setattr("purrcy.cli.install_browser_runtime", fake_install_ok)
        rc_ok = main(["browser", "install"])
        assert rc_ok == 0
        assert "Installed @playwright/mcp@0.0.68" in capsys.readouterr().out

    def test_cli_browser_reset_profile_and_force_with_active_lease(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from purrcy.cli import main

        home = tmp_path / "home"
        profile_dir = home / "browser-profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        (profile_dir / "Cookies").write_text("data", encoding="utf-8")
        monkeypatch.setenv("PURRCY_HOME", str(home))

        # Simulate active lease reported by running Host Node
        def fake_live_query(_sock: Path) -> tuple[str | None, str | None]:
            return ("running", "task:live-1")

        monkeypatch.setattr("purrcy.cli._query_live_browser_diagnostics", fake_live_query)

        rc_refused = main(["browser", "reset-profile"])
        assert rc_refused == 1
        err = capsys.readouterr().err
        assert "task:live-1" in err
        assert (profile_dir / "Cookies").exists()

        rc_forced = main(["browser", "reset-profile", "--force"])
        assert rc_forced == 0
        assert not (profile_dir / "Cookies").exists()
        assert profile_dir.exists()

    async def test_diagnostics_endpoint_exposes_browser_status_and_origins(
        self,
        tmp_path: Path,
    ) -> None:
        from collections.abc import AsyncIterator
        from typing import Any

        import httpx
        from asgi_lifespan import LifespanManager

        from purrcy.app import create_app
        from purrcy.deps import HostNodeDeps
        from purrcy.tunnels import NoneTunnelProvider

        class _FakeLLMRouter:
            async def complete(self, role: str, messages: list[dict[str, Any]]) -> str:
                return "ok"

            async def stream_complete(
                self, role: str, messages: list[dict[str, Any]]
            ) -> AsyncIterator[str]:
                yield "ok"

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

        home = tmp_path / "home"
        home.mkdir(parents=True, exist_ok=True)
        (home / "config.toml").write_text(
            "[browser]\n"
            "enabled = true\n"
            'channel = "chrome"\n'
            'allowed_origins = ["https://docs.python.org"]\n'
            'blocked_origins = ["https://blocked.example"]\n',
            encoding="utf-8",
        )
        deps = HostNodeDeps(
            llm_router=_FakeLLMRouter(),
            embedder=_FakeEmbedder(),
            secret_store=_InMemorySecretStore(),
            tunnel_provider=NoneTunnelProvider(),
            env={"PURRCY_HOME": str(home), "PATH": str(tmp_path / "empty-bin")},
        )
        app = create_app(deps=deps)
        async with LifespanManager(app):
            pair = app.state.auth.create_pairing_code()
            tokens = await app.state.auth.pair_device(code=pair.code, device_name="Test")
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://127.0.0.1:8787",
                headers={"Authorization": f"Bearer {tokens.access_token}"},
            ) as client:
                resp = await client.get("/api/diagnostics")
                assert resp.status_code == 200
                data = resp.json()
                assert data["status"] == "ok"
                assert data["browser"]["status"] == "not_installed"
                assert data["browser"]["channel"] == "chrome"
                assert data["browser"]["install_hint"] is not None
                assert data["browser"]["active_lease_owner"] is None
                assert data["browser"]["allowed_origins"] == ["https://docs.python.org"]
                assert data["browser"]["blocked_origins"] == ["https://blocked.example"]
