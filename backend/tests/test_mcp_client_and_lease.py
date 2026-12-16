"""Tests for reusable stdio MCP client manager, Playwright MCP config, and browser lease."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from purrcy.config import HostConfig
from purrcy.mcp_client import (
    DEFAULT_REDACTED_URL_PARAMS,
    BrowserLeaseManager,
    FakeMcpClientManager,
    McpClientManager,
    McpServerConfig,
    McpToolCallResult,
    McpToolDefinition,
    build_playwright_mcp_args,
    build_sanitized_mcp_env,
    mcp_tool_to_litellm_schema,
)
from purrcy.paths import HostPaths


def _make_paths(tmp_path: Path) -> HostPaths:
    return HostPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
        cache_dir=tmp_path / "cache",
        runtime_dir=tmp_path / "runtime",
    )


class TestSanitizedMcpEnvAndPlaywrightArgs:
    def test_sanitized_env_strips_secrets_and_preserves_runtime_vars(self, tmp_path: Path) -> None:
        host_env = {
            "PATH": "/usr/local/bin:/usr/bin",
            "HOME": "/home/tester",
            "XDG_CONFIG_HOME": "/home/tester/.config",
            "LANG": "en_US.UTF-8",
            "TMPDIR": "/tmp",
            "OPENAI_API_KEY": "sk-secret-openai",
            "ANTHROPIC_API_KEY": "sk-ant-secret",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "PURRCY_VAULT_PASSPHRASE": "super-secret-passphrase",
            "GITHUB_TOKEN": "ghp_secret",
            "CUSTOM_UNRELATED_VAR": "should-not-leak",
        }
        browsers_dir = tmp_path / "browsers"

        sanitized = build_sanitized_mcp_env(host_env, playwright_browsers_dir=browsers_dir)

        assert sanitized["PATH"] == "/usr/local/bin:/usr/bin"
        assert sanitized["HOME"] == "/home/tester"
        assert sanitized["XDG_CONFIG_HOME"] == "/home/tester/.config"
        assert sanitized["LANG"] == "en_US.UTF-8"
        assert sanitized["TMPDIR"] == "/tmp"
        assert sanitized["PLAYWRIGHT_BROWSERS_PATH"] == str(browsers_dir)

        for forbidden in (
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "AWS_SECRET_ACCESS_KEY",
            "PURRCY_VAULT_PASSPHRASE",
            "GITHUB_TOKEN",
            "CUSTOM_UNRELATED_VAR",
        ):
            assert forbidden not in sanitized

    def test_playwright_mcp_args_use_headless_dedicated_profile_and_redaction(
        self, tmp_path: Path
    ) -> None:
        paths = _make_paths(tmp_path)
        config = HostConfig()

        args = build_playwright_mcp_args(paths, config)

        assert "--headless" in args
        assert "--user-data-dir" in args
        assert args[args.index("--user-data-dir") + 1] == str(paths.browser_profile_dir)
        assert "--output-dir" in args
        assert args[args.index("--output-dir") + 1] == str(paths.browser_downloads_dir)
        assert "--browser" in args
        assert args[args.index("--browser") + 1] == "chromium"
        for param in ("access_token", "api_key", "password", "session", "token"):
            assert param in DEFAULT_REDACTED_URL_PARAMS
        assert "--allow-unrestricted-file-access" not in args
        assert "--extension" not in args

    def test_playwright_mcp_args_respect_channel_and_custom_downloads_dir(
        self, tmp_path: Path
    ) -> None:
        paths = _make_paths(tmp_path)
        config = HostConfig()
        config.browser.channel = "chrome"
        custom_dl = tmp_path / "custom-dl"
        config.browser.downloads_dir = str(custom_dl)

        args = build_playwright_mcp_args(paths, config)

        assert "--browser" in args
        assert args[args.index("--browser") + 1] == "chrome"
        assert args[args.index("--output-dir") + 1] == str(custom_dl.resolve())


class TestToolSchemaTranslationAndStripping:
    def test_translates_mcp_tool_to_litellm_openai_schema(self) -> None:
        tool = McpToolDefinition(
            name="browser_snapshot",
            description="Capture accessibility snapshot of the current page.",
            input_schema={
                "type": "object",
                "properties": {"random_string": {"type": "string"}},
                "required": [],
            },
        )
        schema = mcp_tool_to_litellm_schema(tool)
        assert schema == {
            "type": "function",
            "function": {
                "name": "browser_snapshot",
                "description": "Capture accessibility snapshot of the current page.",
                "parameters": {
                    "type": "object",
                    "properties": {"random_string": {"type": "string"}},
                    "required": [],
                },
            },
        }

    async def test_fake_manager_lazy_start_strips_unsafe_tool_and_recovers_crash(self) -> None:
        fake = FakeMcpClientManager()
        fake.register_tool(
            "playwright",
            McpToolDefinition(
                name="browser_snapshot",
                description="Snapshot page",
                input_schema={"type": "object", "properties": {}},
            ),
        )
        fake.register_tool(
            "playwright",
            McpToolDefinition(
                name="browser_run_code_unsafe",
                description="Arbitrary code execution",
                input_schema={"type": "object", "properties": {}},
            ),
        )

        # Lazy: not running on init
        assert not fake.is_running("playwright")
        assert fake.start_count("playwright") == 0

        schemas = await fake.list_tools("playwright")
        names = [s["function"]["name"] for s in schemas]
        assert "browser_snapshot" in names
        assert "browser_run_code_unsafe" not in names
        assert fake.is_running("playwright")
        assert fake.start_count("playwright") == 1

        # Calling stripped tool is rejected
        blocked = await fake.call_tool("playwright", "browser_run_code_unsafe", {})
        assert blocked.is_error
        assert "blocked" in blocked.text.lower() or "not allowed" in blocked.text.lower()

        # Simulate unexpected crash and recovery on next call
        fake.simulate_crash("playwright")
        assert not fake.is_running("playwright")
        fake.set_tool_result(
            "playwright",
            "browser_snapshot",
            McpToolCallResult(text="- Page URL: https://example.com/\n- Page Title: Example"),
        )
        res = await fake.call_tool("playwright", "browser_snapshot", {})
        assert not res.is_error
        assert "Example" in res.text
        assert fake.is_running("playwright")
        assert fake.start_count("playwright") == 2

        await fake.shutdown()
        assert not fake.is_running("playwright")

    async def test_real_manager_lazy_start_crash_recovery_and_shutdown_with_connector(
        self,
    ) -> None:
        """Exercise McpClientManager lifecycle via an injectable in-memory session connector."""
        starts = 0
        closes = 0
        fail_next_call = False

        class _StubSession:
            def __init__(self) -> None:
                self.closed = False

            async def list_tools(self) -> list[McpToolDefinition]:
                return [
                    McpToolDefinition(
                        name="browser_snapshot",
                        description="Snapshot",
                        input_schema={"type": "object", "properties": {}},
                    ),
                    McpToolDefinition(
                        name="browser_run_code_unsafe",
                        description="Unsafe",
                        input_schema={"type": "object", "properties": {}},
                    ),
                ]

            async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpToolCallResult:
                nonlocal fail_next_call
                if fail_next_call:
                    fail_next_call = False
                    raise ConnectionError("subprocess exited unexpectedly")
                return McpToolCallResult(text=f"ok:{name}:{arguments.get('q', '')}")

            async def close(self) -> None:
                nonlocal closes
                if not self.closed:
                    self.closed = True
                    closes += 1

        async def _connector(cfg: McpServerConfig) -> Any:
            nonlocal starts
            starts += 1
            return _StubSession()

        mgr = McpClientManager(session_connector=_connector)
        mgr.register_server(
            McpServerConfig(
                name="playwright",
                command="playwright-mcp",
                args=["--headless"],
                deny_tools=frozenset({"browser_run_code_unsafe"}),
            )
        )

        # Zero overhead on registration/boot
        assert not mgr.is_running("playwright")
        assert starts == 0

        # Lazy launch on first list_tools
        schemas = await mgr.list_tools("playwright")
        assert [s["function"]["name"] for s in schemas] == ["browser_snapshot"]
        assert starts == 1
        assert mgr.is_running("playwright")

        # Simulated subprocess crash tears down handle cleanly
        fail_next_call = True
        with pytest.raises(RuntimeError, match="subprocess exited"):
            await mgr.call_tool("playwright", "browser_snapshot", {})
        assert not mgr.is_running("playwright")
        assert closes == 1

        # Next call recovers cleanly by restarting
        res = await mgr.call_tool("playwright", "browser_snapshot", {"q": "hello"})
        assert res.text == "ok:browser_snapshot:hello"
        assert starts == 2
        assert mgr.is_running("playwright")

        await mgr.shutdown()
        assert not mgr.is_running("playwright")
        assert closes == 2

    async def test_real_manager_idle_timeout_shuts_down_and_defers_while_lease_active(
        self,
    ) -> None:
        """Host-side idle timer shuts down idle MCP subprocess and defers while lease is held."""
        import asyncio

        starts = 0
        closes = 0

        class _StubSession:
            def __init__(self) -> None:
                self.closed = False

            async def list_tools(self) -> list[McpToolDefinition]:
                return [
                    McpToolDefinition(
                        name="browser_snapshot",
                        description="Snapshot",
                        input_schema={"type": "object", "properties": {}},
                    )
                ]

            async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpToolCallResult:
                return McpToolCallResult(text=f"ok:{name}")

            async def close(self) -> None:
                nonlocal closes
                if not self.closed:
                    self.closed = True
                    closes += 1

        async def _connector(cfg: McpServerConfig) -> Any:
            nonlocal starts
            starts += 1
            return _StubSession()

        lease = BrowserLeaseManager()
        mgr = McpClientManager(
            session_connector=_connector,
            idle_timeout_seconds=0.05,
            browser_lease=lease,
        )
        mgr.register_server(
            McpServerConfig(
                name="playwright",
                command="playwright-mcp",
                args=["--headless"],
            )
        )

        # Acquire lease before starting session -> idle timeout must defer while lease is active
        assert lease.acquire("turn:active") is True
        res = await mgr.call_tool("playwright", "browser_snapshot", {})
        assert res.text == "ok:browser_snapshot"
        assert mgr.is_running("playwright")
        assert starts == 1

        # Wait longer than idle timeout while lease is still held -> must stay running
        await asyncio.sleep(0.09)
        assert mgr.is_running("playwright")
        assert closes == 0

        # Release lease -> resets timer, then shuts down after idle timeout elapses
        assert lease.release("turn:active") is True
        await asyncio.sleep(0.09)
        assert not mgr.is_running("playwright")
        assert closes == 1

        # Calling again restarts lazily
        res2 = await mgr.call_tool("playwright", "browser_snapshot", {})
        assert res2.text == "ok:browser_snapshot"
        assert mgr.is_running("playwright")
        assert starts == 2

        await mgr.shutdown()
        assert not mgr.is_running("playwright")
        assert closes == 2

    async def test_real_manager_idle_timeout_disabled_when_non_positive(self) -> None:
        """Non-positive idle_timeout_seconds disables host-side idle shutdown."""
        import asyncio

        closes = 0

        class _StubSession:
            async def list_tools(self) -> list[McpToolDefinition]:
                return []

            async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpToolCallResult:
                return McpToolCallResult(text="ok")

            async def close(self) -> None:
                nonlocal closes
                closes += 1

        async def _connector(cfg: McpServerConfig) -> Any:
            return _StubSession()

        mgr = McpClientManager(session_connector=_connector, idle_timeout_seconds=0)
        mgr.register_server(McpServerConfig(name="playwright", command="pw", args=["--headless"]))
        await mgr.call_tool("playwright", "browser_snapshot", {})
        await asyncio.sleep(0.05)
        assert mgr.is_running("playwright")
        assert closes == 0
        await mgr.shutdown()
        assert closes == 1


class TestBrowserLeaseManager:
    def test_exclusive_acquire_reentrant_contention_transfer_and_release(self) -> None:
        lease = BrowserLeaseManager()
        assert lease.active_owner is None

        # Acquire by foreground turn
        assert lease.acquire("turn:t1") is True
        assert lease.active_owner == "turn:t1"

        # Re-entrant for same owner
        assert lease.acquire("turn:t1") is True

        # Contention by another owner fails
        assert lease.acquire("task:bg1") is False
        assert lease.active_owner == "turn:t1"

        # Non-owner cannot release
        assert lease.release("task:bg1") is False
        assert lease.active_owner == "turn:t1"

        # Seamless transfer on Move to background
        assert lease.transfer("turn:t1", "task:bg_promoted") is True
        assert lease.active_owner == "task:bg_promoted"

        # Old owner no longer holds lease
        assert lease.acquire("turn:t1") is False
        assert lease.release("turn:t1") is False

        # New owner can release cleanly
        assert lease.release("task:bg_promoted") is True
        assert lease.active_owner is None

        # Now another caller can acquire
        assert lease.acquire("task:bg2") is True
        assert lease.active_owner == "task:bg2"
