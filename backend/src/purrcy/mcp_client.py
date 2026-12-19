"""Reusable stdio MCP client manager, Playwright MCP configuration, and exclusive browser lease."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from mcp import types as mcp_types
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from purrcy.browser_runtime import playwright_mcp_binary
from purrcy.config import BrowserConfig, HostConfig
from purrcy.paths import HostPaths

PLAYWRIGHT_SERVER_NAME = "playwright"
WEB_RENDERER_SERVER_NAME = "playwright-web"

WEB_RENDERER_TOOLS: frozenset[str] = frozenset(
    {"browser_navigate", "browser_evaluate", "browser_close"}
)

DEFAULT_DENY_TOOLS: frozenset[str] = frozenset({"browser_run_code_unsafe"})

DEFAULT_REDACTED_URL_PARAMS: tuple[str, ...] = (
    "access_token",
    "id_token",
    "refresh_token",
    "code",
    "token",
    "key",
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "pwd",
    "auth",
    "session",
    "sid",
    "state",
    "sig",
    "signature",
)

_SAFE_ENV_KEYS: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "USERPROFILE",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "TEMP",
        "TMP",
        "TERM",
        "SYSTEMROOT",
        "COMSPEC",
        "LOCALAPPDATA",
        "APPDATA",
    }
)


@dataclass(frozen=True, slots=True)
class McpToolDefinition:
    """Normalized MCP tool schema independent of SDK wire objects."""

    name: str
    description: str
    input_schema: dict[str, Any]
    read_only_hint: bool = False


@dataclass(frozen=True, slots=True)
class McpImagePayload:
    """Base64-encoded image returned by an MCP tool call."""

    data_base64: str
    mime_type: str = "image/jpeg"


@dataclass(frozen=True, slots=True)
class McpToolCallResult:
    """Normalized result returned by an MCP tool invocation."""

    text: str
    is_error: bool = False
    images: tuple[McpImagePayload, ...] = ()


def _empty_str_list() -> list[str]:
    return []


def _empty_str_dict() -> dict[str, str]:
    return {}


@dataclass(frozen=True, slots=True)
class McpServerConfig:
    """Configuration for a local stdio or remote streamable-http MCP server."""

    name: str
    command: str = ""
    args: list[str] = field(default_factory=_empty_str_list)
    env: dict[str, str] = field(default_factory=_empty_str_dict)
    cwd: Path | None = None
    allow_tools: frozenset[str] | None = None
    deny_tools: frozenset[str] = DEFAULT_DENY_TOOLS
    url: str = ""
    headers: dict[str, str] = field(default_factory=_empty_str_dict)

    @property
    def is_remote(self) -> bool:
        return bool(self.url)


def build_sanitized_mcp_env(
    env: Mapping[str, str] | None = None,
    *,
    playwright_browsers_dir: Path | None = None,
) -> dict[str, str]:
    """Build a minimal child environment containing only safe OS/runtime variables.

    Never forwards SecretStore keys, LLM provider API keys, PURRCY_* secrets,
    or arbitrary host environment variables.
    """
    source = os.environ if env is None else env
    sanitized: dict[str, str] = {}
    for key in _SAFE_ENV_KEYS:
        val = source.get(key)
        if val is not None and val != "":
            sanitized[key] = val
    if playwright_browsers_dir is not None:
        sanitized["PLAYWRIGHT_BROWSERS_PATH"] = str(playwright_browsers_dir)
    return sanitized


def resolve_browser_downloads_dir(paths: HostPaths, config: HostConfig) -> Path:
    """Resolve the configured browser downloads directory."""
    raw = config.browser.downloads_dir.strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return paths.browser_downloads_dir


def build_playwright_mcp_args(paths: HostPaths, config: HostConfig) -> list[str]:
    """Build @playwright/mcp CLI arguments in headless dedicated-profile mode."""
    # Note: @playwright/mcp@0.0.68 rejects --idle-timeout and --redact-url-params CLI flags,
    # so Purrcy enforces idle subprocess shutdown host-side via McpClientManager's asyncio
    # idle timer (driven by BrowserConfig.idle_timeout_minutes) and URL/secret redaction
    # host-side via purrcy.browser_policy.
    downloads_dir = resolve_browser_downloads_dir(paths, config)
    args = [
        "--headless",
        "--user-data-dir",
        str(paths.browser_profile_dir),
        "--output-dir",
        str(downloads_dir),
    ]
    if config.browser.channel in ("chromium", "chrome", "msedge"):
        args.extend(["--browser", config.browser.channel])
    return args


def build_playwright_server_config(
    paths: HostPaths,
    config: HostConfig,
    *,
    env: Mapping[str, str] | None = None,
) -> McpServerConfig | None:
    """Build McpServerConfig for the provisioned @playwright/mcp binary if installed."""
    binary = playwright_mcp_binary(paths.browser_runtime_dir)
    if binary is None:
        return None
    return McpServerConfig(
        name=PLAYWRIGHT_SERVER_NAME,
        command=str(binary),
        args=build_playwright_mcp_args(paths, config),
        env=build_sanitized_mcp_env(env, playwright_browsers_dir=paths.playwright_browsers_dir),
        cwd=paths.browser_runtime_dir,
        deny_tools=DEFAULT_DENY_TOOLS,
    )


def build_web_renderer_mcp_args(config: HostConfig) -> list[str]:
    """Build @playwright/mcp args for the anonymous, isolated Tier 3 web renderer."""
    args = [
        "--headless",
        "--isolated",
        "--block-service-workers",
        "--snapshot-mode",
        "none",
        "--timeout-navigation",
        "20000",
    ]
    blocked = [item.strip() for item in config.browser.blocked_origins if item.strip()]
    if blocked:
        args.extend(["--blocked-origins", ";".join(blocked)])
    if config.browser.channel in ("chromium", "chrome", "msedge"):
        args.extend(["--browser", config.browser.channel])
    return args


def build_web_renderer_server_config(
    paths: HostPaths,
    config: HostConfig,
    *,
    env: Mapping[str, str] | None = None,
) -> McpServerConfig | None:
    """Build McpServerConfig for the isolated Tier 3 renderer using the installed runtime."""
    binary = playwright_mcp_binary(paths.browser_runtime_dir)
    if binary is None:
        return None
    return McpServerConfig(
        name=WEB_RENDERER_SERVER_NAME,
        command=str(binary),
        args=build_web_renderer_mcp_args(config),
        env=build_sanitized_mcp_env(env, playwright_browsers_dir=paths.playwright_browsers_dir),
        cwd=paths.browser_runtime_dir,
        allow_tools=WEB_RENDERER_TOOLS,
        deny_tools=DEFAULT_DENY_TOOLS,
    )


def mcp_tool_to_litellm_schema(tool: McpToolDefinition) -> dict[str, Any]:
    """Translate an MCP tool definition into LiteLLM OpenAI-compatible function schema."""
    parameters: dict[str, Any] = (
        dict(tool.input_schema) if tool.input_schema else {"type": "object", "properties": {}}
    )
    if "type" not in parameters:
        parameters["type"] = "object"
    if "properties" not in parameters:
        parameters["properties"] = {}
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": parameters,
        },
    }


def _extract_mcp_result_text(result: Any) -> McpToolCallResult:
    """Convert an mcp.types.CallToolResult (or fallback) to McpToolCallResult."""
    is_error = bool(getattr(result, "is_error", False))
    content: Any = getattr(result, "content", None)
    if isinstance(content, list):
        parts: list[str] = []
        images: list[McpImagePayload] = []
        for raw_item in cast(list[Any], content):
            if isinstance(raw_item, mcp_types.TextContent):
                parts.append(raw_item.text)
            elif isinstance(raw_item, mcp_types.ImageContent):
                mime_attr: Any = getattr(raw_item, "mime_type", None) or getattr(
                    raw_item, "mimeType", None
                )
                images.append(
                    McpImagePayload(
                        data_base64=raw_item.data,
                        mime_type=str(mime_attr) if mime_attr else "image/jpeg",
                    )
                )
            elif getattr(raw_item, "type", None) == "text":
                text_val: Any = getattr(raw_item, "text", None)
                if isinstance(text_val, str):
                    parts.append(text_val)
            elif getattr(raw_item, "type", None) == "image":
                data_val: Any = getattr(raw_item, "data", None)
                mime_val: Any = getattr(raw_item, "mimeType", None) or getattr(
                    raw_item, "mime_type", None
                )
                if isinstance(data_val, str) and data_val:
                    images.append(
                        McpImagePayload(
                            data_base64=data_val,
                            mime_type=str(mime_val) if mime_val else "image/jpeg",
                        )
                    )
            elif isinstance(raw_item, dict):
                item_dict = cast(dict[str, Any], raw_item)
                if item_dict.get("type") == "text":
                    parts.append(str(item_dict.get("text", "")))
                elif item_dict.get("type") == "image":
                    data_str = item_dict.get("data")
                    if isinstance(data_str, str) and data_str:
                        mime_str = item_dict.get("mimeType") or item_dict.get("mime_type")
                        images.append(
                            McpImagePayload(
                                data_base64=data_str,
                                mime_type=str(mime_str) if mime_str else "image/jpeg",
                            )
                        )
        return McpToolCallResult(text="\n".join(parts), is_error=is_error, images=tuple(images))
    return McpToolCallResult(text=str(result), is_error=is_error)


@runtime_checkable
class _McpSessionHandle(Protocol):
    async def list_tools(self) -> list[McpToolDefinition]: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpToolCallResult: ...

    async def close(self) -> None: ...


class _StdioMcpSessionHandle:
    """Manages an MCP stdio_client + ClientSession inside a single dedicated asyncio Task.

    Running context entry and exit inside the same Task prevents anyio cancel-scope
    cross-task errors during shutdown, cancellation, or crash recovery.
    """

    def __init__(self, config: McpServerConfig) -> None:
        self._config = config
        self._ready = asyncio.Event()
        self._close_event = asyncio.Event()
        self._startup_error: BaseException | None = None
        self._session: ClientSession | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._lifecycle())
        await self._ready.wait()
        if self._startup_error is not None:
            err = self._startup_error
            await self.close()
            raise RuntimeError(f"Failed to start MCP server '{self._config.name}': {err}") from err

    async def _lifecycle(self) -> None:
        params = StdioServerParameters(
            command=self._config.command,
            args=list(self._config.args),
            env=dict(self._config.env),
            cwd=self._config.cwd,
        )
        try:
            async with (
                stdio_client(params) as (read_stream, write_stream),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                self._session = session
                self._ready.set()
                await self._close_event.wait()
        except BaseException as exc:
            if not self._ready.is_set():
                self._startup_error = exc
                self._ready.set()
        finally:
            self._session = None

    async def list_tools(self) -> list[McpToolDefinition]:
        if self._session is None:
            raise ConnectionError(f"MCP server '{self._config.name}' is not connected.")
        res = await self._session.list_tools()
        tools: list[McpToolDefinition] = []
        for item in res.tools:
            annotations = getattr(item, "annotations", None)
            read_only_hint = bool(getattr(annotations, "read_only_hint", False))
            tools.append(
                McpToolDefinition(
                    name=item.name,
                    description=item.description or "",
                    input_schema=dict(item.input_schema),
                    read_only_hint=read_only_hint,
                )
            )
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> McpToolCallResult:
        if self._session is None:
            raise ConnectionError(f"MCP server '{self._config.name}' is not connected.")
        raw = await self._session.call_tool(name, arguments=arguments, read_timeout_seconds=60.0)
        return _extract_mcp_result_text(raw)

    async def close(self) -> None:
        self._close_event.set()
        task = self._task
        self._task = None
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
            except TimeoutError:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            except BaseException:
                with contextlib.suppress(BaseException):
                    await task


class _StreamableHttpMcpSessionHandle(_StdioMcpSessionHandle):
    """Remote streamable-http MCP session sharing the stdio handle's lifecycle logic."""

    async def _lifecycle(self) -> None:
        import httpx2
        from mcp.client.streamable_http import streamable_http_client

        http_client = httpx2.AsyncClient(
            headers=dict(self._config.headers),
            timeout=httpx2.Timeout(60.0, connect=15.0),
            follow_redirects=True,
        )
        try:
            async with (
                streamable_http_client(self._config.url, http_client=http_client) as (
                    read_stream,
                    write_stream,
                ),
                ClientSession(read_stream, write_stream) as session,
            ):
                await session.initialize()
                self._session = session
                self._ready.set()
                await self._close_event.wait()
        except BaseException as exc:
            if not self._ready.is_set():
                self._startup_error = exc
                self._ready.set()
        finally:
            self._session = None
            await http_client.aclose()


SessionConnector = Callable[[McpServerConfig], Awaitable[_McpSessionHandle]]


async def _default_connector(config: McpServerConfig) -> _McpSessionHandle:
    handle: _McpSessionHandle = (
        _StreamableHttpMcpSessionHandle(config)
        if config.is_remote
        else _StdioMcpSessionHandle(config)
    )
    await handle.start()
    return handle


@runtime_checkable
class McpClientManagerProtocol(Protocol):
    """Injectable Host Node seam for stdio MCP server lifecycle and tool execution."""

    def register_server(self, config: McpServerConfig) -> None: ...

    def unregister_server(self, server_name: str) -> None: ...

    def is_registered(self, server_name: str) -> bool: ...

    def is_running(self, server_name: str) -> bool: ...

    async def list_tools(self, server_name: str) -> list[dict[str, Any]]: ...

    async def list_tool_definitions(self, server_name: str) -> list[McpToolDefinition]: ...

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> McpToolCallResult: ...

    async def close_server(self, server_name: str) -> None: ...

    async def shutdown(self) -> None: ...


DEFAULT_IDLE_TIMEOUT_SECONDS = 15.0 * 60.0


class McpClientManager:
    """Lazy-start stdio MCP client manager with tool filtering, idle shutdown, and recovery."""

    def __init__(
        self,
        *,
        session_connector: SessionConnector | None = None,
        browser_config: BrowserConfig | None = None,
        idle_timeout_seconds: float | None = None,
        browser_lease: BrowserLeaseManager | None = None,
    ) -> None:
        self._connector: SessionConnector = (
            _default_connector if session_connector is None else session_connector
        )
        self._configs: dict[str, McpServerConfig] = {}
        self._sessions: dict[str, _McpSessionHandle] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._in_flight: dict[str, int] = {}
        self._idle_tasks: dict[str, asyncio.Task[None]] = {}
        self._browser_lease = browser_lease
        if idle_timeout_seconds is not None:
            self._idle_timeout_seconds: float | None = (
                float(idle_timeout_seconds) if idle_timeout_seconds > 0 else None
            )
        elif browser_config is not None:
            self._idle_timeout_seconds = (
                float(browser_config.idle_timeout_minutes * 60)
                if browser_config.idle_timeout_minutes > 0
                else None
            )
        else:
            self._idle_timeout_seconds = DEFAULT_IDLE_TIMEOUT_SECONDS

        if self._browser_lease is not None:
            self._browser_lease.add_activity_listener(self._on_browser_lease_activity)

    def _on_browser_lease_activity(self) -> None:
        if PLAYWRIGHT_SERVER_NAME in self._sessions:
            self._reset_idle_timer(PLAYWRIGHT_SERVER_NAME)

    def _is_server_busy(self, server_name: str) -> bool:
        if self._in_flight.get(server_name, 0) > 0:
            return True
        return (
            server_name == PLAYWRIGHT_SERVER_NAME
            and self._browser_lease is not None
            and self._browser_lease.active_owner is not None
        )

    def _cancel_idle_timer(self, server_name: str) -> None:
        task = self._idle_tasks.pop(server_name, None)
        if task is not None and not task.done():
            current = None
            with contextlib.suppress(RuntimeError):
                current = asyncio.current_task()
            if task is not current:
                task.cancel()

    def _reset_idle_timer(self, server_name: str) -> None:
        self._cancel_idle_timer(server_name)
        timeout = self._idle_timeout_seconds
        if timeout is None or server_name not in self._sessions:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._idle_tasks[server_name] = loop.create_task(self._idle_watchdog(server_name, timeout))

    async def _idle_watchdog(self, server_name: str, timeout: float) -> None:
        try:
            while True:
                await asyncio.sleep(timeout)
                if server_name not in self._sessions:
                    return
                if self._is_server_busy(server_name):
                    continue
                await self._teardown_session(server_name)
                return
        except asyncio.CancelledError:
            return

    def register_server(self, config: McpServerConfig) -> None:
        self._configs[config.name] = config
        self._locks.setdefault(config.name, asyncio.Lock())

    def unregister_server(self, server_name: str) -> None:
        self._configs.pop(server_name, None)

    def is_registered(self, server_name: str) -> bool:
        return server_name in self._configs

    def is_running(self, server_name: str) -> bool:
        return server_name in self._sessions

    def _is_tool_allowed(self, config: McpServerConfig, tool_name: str) -> bool:
        if tool_name in DEFAULT_DENY_TOOLS or tool_name in config.deny_tools:
            return False
        return not (config.allow_tools is not None and tool_name not in config.allow_tools)

    async def _ensure_session(self, server_name: str) -> tuple[McpServerConfig, _McpSessionHandle]:
        config = self._configs.get(server_name)
        if config is None:
            raise RuntimeError(f"MCP server '{server_name}' is not registered or not installed.")
        lock = self._locks.setdefault(server_name, asyncio.Lock())
        async with lock:
            session = self._sessions.get(server_name)
            if session is None:
                session = await self._connector(config)
                self._sessions[server_name] = session
            self._reset_idle_timer(server_name)
            return config, session

    async def _teardown_session(self, server_name: str) -> None:
        self._cancel_idle_timer(server_name)
        lock = self._locks.setdefault(server_name, asyncio.Lock())
        async with lock:
            session = self._sessions.pop(server_name, None)
            if session is not None:
                with contextlib.suppress(Exception):
                    await session.close()

    async def list_tool_definitions(self, server_name: str) -> list[McpToolDefinition]:
        config, session = await self._ensure_session(server_name)
        self._in_flight[server_name] = self._in_flight.get(server_name, 0) + 1
        try:
            raw_tools = await session.list_tools()
        except asyncio.CancelledError:
            await self._teardown_session(server_name)
            raise
        except Exception as exc:
            await self._teardown_session(server_name)
            raise RuntimeError(
                f"MCP server '{server_name}' failed while listing tools: {exc}"
            ) from exc
        finally:
            remaining = self._in_flight.get(server_name, 1) - 1
            if remaining <= 0:
                self._in_flight.pop(server_name, None)
            else:
                self._in_flight[server_name] = remaining
            if server_name in self._sessions:
                self._reset_idle_timer(server_name)

        return [tool for tool in raw_tools if self._is_tool_allowed(config, tool.name)]

    async def list_tools(self, server_name: str) -> list[dict[str, Any]]:
        return [
            mcp_tool_to_litellm_schema(tool)
            for tool in await self.list_tool_definitions(server_name)
        ]

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> McpToolCallResult:
        config = self._configs.get(server_name)
        if config is None:
            raise RuntimeError(f"MCP server '{server_name}' is not registered or not installed.")
        if not self._is_tool_allowed(config, tool_name):
            return McpToolCallResult(
                text=f"Error: MCP tool '{tool_name}' is blocked by Host Node policy.",
                is_error=True,
            )

        _cfg, session = await self._ensure_session(server_name)
        self._in_flight[server_name] = self._in_flight.get(server_name, 0) + 1
        try:
            return await session.call_tool(tool_name, arguments)
        except asyncio.CancelledError:
            await self._teardown_session(server_name)
            raise
        except Exception as exc:
            await self._teardown_session(server_name)
            raise RuntimeError(
                f"MCP server '{server_name}' failed during '{tool_name}': {exc}"
            ) from exc
        finally:
            remaining = self._in_flight.get(server_name, 1) - 1
            if remaining <= 0:
                self._in_flight.pop(server_name, None)
            else:
                self._in_flight[server_name] = remaining
            if server_name in self._sessions:
                self._reset_idle_timer(server_name)

    async def close_server(self, server_name: str) -> None:
        await self._teardown_session(server_name)

    async def shutdown(self) -> None:
        for server_name in list(self._idle_tasks.keys()):
            self._cancel_idle_timer(server_name)
        for server_name in list(self._sessions.keys()):
            await self._teardown_session(server_name)


class FakeMcpClientManager:
    """Deterministic offline test double for McpClientManagerProtocol."""

    def __init__(self) -> None:
        self._configs: dict[str, McpServerConfig] = {
            PLAYWRIGHT_SERVER_NAME: McpServerConfig(
                name=PLAYWRIGHT_SERVER_NAME,
                command="fake-playwright-mcp",
                args=["--headless"],
                deny_tools=DEFAULT_DENY_TOOLS,
            )
        }
        self._running: set[str] = set()
        self._start_counts: dict[str, int] = {}
        self._tools: dict[str, list[McpToolDefinition]] = {}
        self._results: dict[tuple[str, str], list[McpToolCallResult]] = {}
        self._default_results: dict[tuple[str, str], McpToolCallResult] = {}
        self._handlers: dict[
            tuple[str, str],
            Callable[[dict[str, Any]], Awaitable[McpToolCallResult] | McpToolCallResult],
        ] = {}
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def register_server(self, config: McpServerConfig) -> None:
        self._configs[config.name] = config

    def unregister_server(self, server_name: str) -> None:
        self._configs.pop(server_name, None)
        self._running.discard(server_name)

    def is_registered(self, server_name: str) -> bool:
        return server_name in self._configs

    def is_running(self, server_name: str) -> bool:
        return server_name in self._running

    def start_count(self, server_name: str) -> int:
        return self._start_counts.get(server_name, 0)

    def register_tool(self, server_name: str, tool: McpToolDefinition) -> None:
        self._tools.setdefault(server_name, []).append(tool)

    def set_tool_result(
        self,
        server_name: str,
        tool_name: str,
        result: McpToolCallResult,
    ) -> None:
        self._default_results[(server_name, tool_name)] = result

    def queue_tool_result(
        self,
        server_name: str,
        tool_name: str,
        result: McpToolCallResult,
    ) -> None:
        self._results.setdefault((server_name, tool_name), []).append(result)

    def set_tool_handler(
        self,
        server_name: str,
        tool_name: str,
        handler: Callable[[dict[str, Any]], Awaitable[McpToolCallResult] | McpToolCallResult],
    ) -> None:
        self._handlers[(server_name, tool_name)] = handler

    def simulate_crash(self, server_name: str) -> None:
        self._running.discard(server_name)

    def _ensure_started(self, server_name: str) -> McpServerConfig:
        config = self._configs.get(server_name)
        if config is None:
            raise RuntimeError(f"MCP server '{server_name}' is not registered.")
        if server_name not in self._running:
            self._running.add(server_name)
            self._start_counts[server_name] = self._start_counts.get(server_name, 0) + 1
        return config

    def _is_tool_allowed(self, config: McpServerConfig, tool_name: str) -> bool:
        if tool_name in DEFAULT_DENY_TOOLS or tool_name in config.deny_tools:
            return False
        return not (config.allow_tools is not None and tool_name not in config.allow_tools)

    async def list_tool_definitions(self, server_name: str) -> list[McpToolDefinition]:
        config = self._ensure_started(server_name)
        return [
            tool
            for tool in self._tools.get(server_name, [])
            if self._is_tool_allowed(config, tool.name)
        ]

    async def list_tools(self, server_name: str) -> list[dict[str, Any]]:
        return [
            mcp_tool_to_litellm_schema(tool)
            for tool in await self.list_tool_definitions(server_name)
        ]

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> McpToolCallResult:
        config = self._configs.get(server_name)
        if config is None:
            raise RuntimeError(f"MCP server '{server_name}' is not registered.")
        if not self._is_tool_allowed(config, tool_name):
            return McpToolCallResult(
                text=f"Error: MCP tool '{tool_name}' is blocked by Host Node policy.",
                is_error=True,
            )
        self._ensure_started(server_name)
        self.calls.append((server_name, tool_name, dict(arguments)))

        handler = self._handlers.get((server_name, tool_name))
        if handler is not None:
            outcome = handler(dict(arguments))
            if isinstance(outcome, McpToolCallResult):
                return outcome
            return await outcome

        queued = self._results.get((server_name, tool_name))
        if queued:
            return queued.pop(0)

        default = self._default_results.get((server_name, tool_name))
        if default is not None:
            return default

        return McpToolCallResult(text=f"OK: {tool_name}")

    async def close_server(self, server_name: str) -> None:
        self._running.discard(server_name)

    async def shutdown(self) -> None:
        self._running.clear()


class BrowserLeaseManager:
    """Exclusive Host Node browser lease serializing Turns, Agent Tasks, and CLI login."""

    def __init__(self) -> None:
        self._owner: str | None = None
        self._activity_listeners: list[Callable[[], None]] = []

    def add_activity_listener(self, callback: Callable[[], None]) -> None:
        self._activity_listeners.append(callback)

    def _notify_activity(self) -> None:
        for callback in self._activity_listeners:
            with contextlib.suppress(Exception):
                callback()

    @property
    def active_owner(self) -> str | None:
        return self._owner

    def acquire(self, owner: str) -> bool:
        """Acquire exclusive lease for owner (re-entrant if already held by owner)."""
        if not owner.strip():
            return False
        if self._owner is None or self._owner == owner:
            self._owner = owner
            self._notify_activity()
            return True
        return False

    def release(self, owner: str) -> bool:
        """Release lease if currently held by owner."""
        if self._owner == owner:
            self._owner = None
            self._notify_activity()
            return True
        return False

    def transfer(self, from_owner: str, to_owner: str) -> bool:
        """Atomically transfer lease from from_owner to to_owner (e.g. Move to background)."""
        if not to_owner.strip():
            return False
        if self._owner == from_owner:
            self._owner = to_owner
            self._notify_activity()
            return True
        return False
