"""Third-party MCP server discovery, gated install, persistence, and tool exposure.

Discovery uses the official MCP Registry behind an ``McpCatalog`` seam; install pins the
registry version, probes the server once for its tool list, and persists it in SQLite.
Secret values live only in SecretStore (ADR-0010). Tools are exposed to the model
namespaced ``mcp__<server>__<tool>`` under a hard cap.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol, cast, runtime_checkable

import httpx

from purrcy.db import Database
from purrcy.mcp_client import (
    McpClientManagerProtocol,
    McpServerConfig,
    McpToolCallResult,
    build_sanitized_mcp_env,
)

MCP_TOOL_CAP = 48
MCP_TOOL_PREFIX = "mcp__"
MCP_REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0.1/servers"
MCP_REQUEST_TIMEOUT_SECONDS = 30.0
BUILTIN_SERVER_NAMES = frozenset({"playwright", "playwright-web"})


class McpStatus(StrEnum):
    OK = "ok"
    NOT_FOUND = "not_found"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    POLICY_DENIED = "policy_denied"
    NAME_CONFLICT = "name_conflict"
    RUNTIME_MISSING = "runtime_missing"


def mcp_status_payload(status: McpStatus, *, retryable: bool, hint: str, **extra: Any) -> str:
    return json.dumps(
        {"status": status.value, "retryable": retryable, "hint": hint, **extra},
        sort_keys=True,
    )


class McpInstallError(Exception):
    """Terminal MCP discovery/install failure with a structured model-facing payload."""

    def __init__(self, status: McpStatus, hint: str, *, retryable: bool = False) -> None:
        self.status = status
        self.hint = hint
        self.retryable = retryable
        super().__init__(hint)

    def payload(self) -> str:
        return mcp_status_payload(self.status, retryable=self.retryable, hint=self.hint)


def namespaced_tool_name(server_name: str, tool_name: str) -> str:
    return f"{MCP_TOOL_PREFIX}{server_name}__{tool_name}"


def parse_namespaced_tool_name(name: str) -> tuple[str, str] | None:
    if not name.startswith(MCP_TOOL_PREFIX):
        return None
    remainder = name[len(MCP_TOOL_PREFIX) :]
    server, sep, tool = remainder.partition("__")
    if not sep or not server or not tool:
        return None
    return server, tool


def server_slug(registry_name: str) -> str:
    """Local server name derived from the registry's reverse-DNS name."""
    segment = registry_name.rsplit("/", 1)[-1].lower()
    slug = re.sub(r"[^a-z0-9_-]+", "-", segment).strip("-")
    slug = slug.replace("__", "-")
    return slug or "mcp-server"


@dataclass(frozen=True, slots=True)
class McpEnvVar:
    name: str
    description: str = ""
    required: bool = False
    secret: bool = False


def _empty_str_list() -> list[str]:
    return []


def _empty_env_vars() -> list[McpEnvVar]:
    return []


@dataclass(frozen=True, slots=True)
class McpPackage:
    registry_type: str
    identifier: str
    version: str
    runtime_arguments: list[str] = field(default_factory=_empty_str_list)
    environment_variables: list[McpEnvVar] = field(default_factory=_empty_env_vars)


@dataclass(frozen=True, slots=True)
class McpRemote:
    type: str
    url: str
    headers: list[McpEnvVar] = field(default_factory=_empty_env_vars)


def _empty_packages() -> list[McpPackage]:
    return []


def _empty_remotes() -> list[McpRemote]:
    return []


@dataclass(frozen=True, slots=True)
class McpRegistryEntry:
    name: str
    description: str
    version: str
    packages: list[McpPackage] = field(default_factory=_empty_packages)
    remotes: list[McpRemote] = field(default_factory=_empty_remotes)


@runtime_checkable
class McpCatalog(Protocol):
    """Injectable discovery seam; the official MCP Registry is the built-in source."""

    async def search(self, query: str, *, limit: int = 8) -> list[McpRegistryEntry]: ...

    async def get(self, registry_name: str) -> McpRegistryEntry | None: ...


def _parse_env_vars(raw: Any) -> list[McpEnvVar]:
    items: list[McpEnvVar] = []
    if isinstance(raw, list):
        for entry in cast(list[Any], raw):
            if not isinstance(entry, dict):
                continue
            item = cast(dict[str, Any], entry)
            name = str(item.get("name") or "")
            if not name:
                continue
            items.append(
                McpEnvVar(
                    name=name,
                    description=str(item.get("description") or ""),
                    required=bool(item.get("isRequired") or item.get("is_required")),
                    secret=bool(item.get("isSecret") or item.get("is_secret")),
                )
            )
    return items


def parse_registry_server(server: dict[str, Any]) -> McpRegistryEntry:
    packages: list[McpPackage] = []
    raw_packages = server.get("packages")
    if isinstance(raw_packages, list):
        for raw in cast(list[Any], raw_packages):
            if not isinstance(raw, dict):
                continue
            item = cast(dict[str, Any], raw)
            identifier = str(item.get("identifier") or "")
            if not identifier:
                continue
            runtime_args_value: Any = (
                item.get("runtimeArguments") or item.get("runtime_arguments") or []
            )
            runtime_args = (
                [str(arg) for arg in cast(list[Any], runtime_args_value)]
                if isinstance(runtime_args_value, list)
                else []
            )
            packages.append(
                McpPackage(
                    registry_type=str(item.get("registryType") or item.get("registry_type") or ""),
                    identifier=identifier,
                    version=str(item.get("version") or ""),
                    runtime_arguments=runtime_args,
                    environment_variables=_parse_env_vars(
                        item.get("environmentVariables") or item.get("environment_variables")
                    ),
                )
            )
    remotes: list[McpRemote] = []
    raw_remotes = server.get("remotes")
    if isinstance(raw_remotes, list):
        for raw in cast(list[Any], raw_remotes):
            if not isinstance(raw, dict):
                continue
            item = cast(dict[str, Any], raw)
            url = str(item.get("url") or "")
            if not url:
                continue
            remotes.append(
                McpRemote(
                    type=str(item.get("type") or ""),
                    url=url,
                    headers=_parse_env_vars(item.get("headers")),
                )
            )
    return McpRegistryEntry(
        name=str(server.get("name") or ""),
        description=str(server.get("description") or ""),
        version=str(server.get("version") or ""),
        packages=packages,
        remotes=remotes,
    )


class OfficialMcpRegistry:
    """Official MCP Registry REST API (vendor-neutral, unauthenticated)."""

    def __init__(self, *, base_url: str = MCP_REGISTRY_URL) -> None:
        self._base_url = base_url

    async def search(self, query: str, *, limit: int = 8) -> list[McpRegistryEntry]:
        try:
            async with httpx.AsyncClient(
                timeout=MCP_REQUEST_TIMEOUT_SECONDS, follow_redirects=True
            ) as client:
                response = await client.get(
                    self._base_url,
                    params={"search": query, "limit": max(1, min(limit, 20))},
                )
                response.raise_for_status()
                data = cast(dict[str, Any], response.json())
        except httpx.TimeoutException as exc:
            raise McpInstallError(
                McpStatus.TIMEOUT, "MCP Registry search timed out.", retryable=True
            ) from exc
        except httpx.HTTPError as exc:
            raise McpInstallError(
                McpStatus.UNREACHABLE, "MCP Registry is unreachable.", retryable=True
            ) from exc
        entries: list[McpRegistryEntry] = []
        raw_servers = data.get("servers")
        if isinstance(raw_servers, list):
            for raw in cast(list[Any], raw_servers):
                if not isinstance(raw, dict):
                    continue
                wrapper = cast(dict[str, Any], raw)
                server = wrapper.get("server")
                if isinstance(server, dict):
                    entry = parse_registry_server(cast(dict[str, Any], server))
                    if entry.name:
                        entries.append(entry)
        return entries

    async def get(self, registry_name: str) -> McpRegistryEntry | None:
        for entry in await self.search(registry_name, limit=20):
            if entry.name == registry_name:
                return entry
        return None


def _empty_tools() -> list[dict[str, Any]]:
    return []


@dataclass(frozen=True, slots=True)
class McpInstallPlan:
    """Staged, approval-ready install payload; nothing is persisted until commit."""

    server_name: str
    registry_name: str
    description: str
    version: str
    transport: str  # "stdio" | "streamable-http"
    command: str = ""
    args: list[str] = field(default_factory=_empty_str_list)
    url: str = ""
    env_vars: list[McpEnvVar] = field(default_factory=_empty_env_vars)
    tools: list[dict[str, Any]] = field(default_factory=_empty_tools)
    probe_error: str | None = None
    is_update: bool = False

    def approval_detail(self) -> str:
        lines = [
            f"server: {self.server_name}",
            f"registry: {self.registry_name}",
            f"version: {self.version}",
        ]
        if self.transport == "stdio":
            lines.append(f"command: {self.command} {' '.join(self.args)}".rstrip())
        else:
            lines.append(f"url: {self.url}")
        if self.env_vars:
            lines.append("env vars requested (values entered in Settings, never in chat):")
            for var in self.env_vars:
                suffix = " (required)" if var.required else ""
                lines.append(f"  {var.name}{suffix}")
        if self.tools:
            lines.append(f"tools ({len(self.tools)}):")
            lines.extend(f"  {tool['name']}" for tool in self.tools)
        if self.probe_error:
            lines.append(f"note: tool probe failed ({self.probe_error}); tools stay hidden")
            lines.append("until the connection succeeds and tools are refreshed in Settings.")
        if self.is_update:
            lines.append("this is an update of an installed server")
        return "\n".join(lines)


@runtime_checkable
class McpSecretStore(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str) -> None: ...

    def delete(self, key: str) -> None: ...


def _now() -> str:
    return datetime.now(UTC).isoformat()


class McpServerService:
    """Owns installed third-party MCP servers: persistence, secrets, registration, gating."""

    def __init__(
        self,
        db: Database,
        mcp_client: McpClientManagerProtocol,
        *,
        secret_store: McpSecretStore,
        catalog: McpCatalog | None = None,
        enabled: bool = True,
    ) -> None:
        self._db = db
        self._mcp_client = mcp_client
        self._secret_store = secret_store
        self._catalog = catalog if catalog is not None else OfficialMcpRegistry()
        self._enabled = enabled
        self._rows: dict[str, dict[str, Any]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    @staticmethod
    def secret_key(server_name: str, env_name: str) -> str:
        return f"mcp:{server_name}:{env_name}"

    async def initialize(self) -> None:
        """Load persisted servers and register enabled ones with resolved secrets."""
        cursor = await self._db.connection.execute("SELECT * FROM mcp_servers")
        rows = await cursor.fetchall()
        await cursor.close()
        for row in rows:
            record = dict(row)
            self._rows[str(record["name"])] = record
            if record["enabled"]:
                self._register_config(record)

    def _register_config(self, record: dict[str, Any]) -> bool:
        config = self.build_server_config(record)
        if config is None:
            return False
        self._mcp_client.register_server(config)
        return True

    def build_server_config(
        self, record: dict[str, Any], *, require_secrets: bool = True
    ) -> McpServerConfig | None:
        """Resolve secrets into a launch config; None when required secrets are missing."""
        name = str(record["name"])
        env_vars = cast(list[dict[str, Any]], json.loads(str(record["env_json"])))
        resolved: dict[str, str] = {}
        for var in env_vars:
            env_name = str(var.get("name") or "")
            if not env_name:
                continue
            value = self._secret_store.get(self.secret_key(name, env_name))
            if value is None or value == "":
                if var.get("required") and require_secrets:
                    return None
                continue
            resolved[env_name] = value
        if str(record["transport"]) == "streamable-http":
            return McpServerConfig(name=name, url=str(record["url"]), headers=resolved)
        return McpServerConfig(
            name=name,
            command=str(record["command"]),
            args=cast(list[str], json.loads(str(record["args_json"]))),
            env={**build_sanitized_mcp_env(), **resolved},
        )

    # --- discovery -----------------------------------------------------------------

    async def search(self, query: str, *, limit: int = 8) -> list[McpRegistryEntry]:
        return await self._catalog.search(query, limit=limit)

    async def prepare_install(
        self, registry_name: str, *, transport: str | None = None
    ) -> McpInstallPlan:
        registry_name = registry_name.strip()
        if not registry_name:
            raise McpInstallError(McpStatus.POLICY_DENIED, "'server' is required.")
        entry = await self._catalog.get(registry_name)
        if entry is None:
            raise McpInstallError(
                McpStatus.NOT_FOUND, f"No MCP server named '{registry_name}' in the registry."
            )
        slug = server_slug(entry.name)
        if slug in BUILTIN_SERVER_NAMES:
            raise McpInstallError(
                McpStatus.NAME_CONFLICT, f"'{slug}' is a reserved built-in server name."
            )
        existing = self._rows.get(slug)
        if existing is not None and str(existing["registry_name"]) != entry.name:
            raise McpInstallError(
                McpStatus.NAME_CONFLICT,
                f"Server name '{slug}' is already used by {existing['registry_name']}.",
            )

        prefer_remote = transport == "remote"
        package: McpPackage | None = None
        remote: McpRemote | None = None
        if not prefer_remote:
            for candidate in entry.packages:
                if candidate.registry_type in ("npm", "pypi"):
                    package = candidate
                    break
        if package is None:
            for candidate_remote in entry.remotes:
                if candidate_remote.type == "streamable-http":
                    remote = candidate_remote
                    break
        if package is None and remote is None:
            if any(pkg.registry_type == "oci" for pkg in entry.packages):
                raise McpInstallError(
                    McpStatus.POLICY_DENIED,
                    "Only npm/PyPI packages and streamable-http remotes are supported; "
                    "OCI/Docker packages are deferred.",
                )
            raise McpInstallError(
                McpStatus.NOT_FOUND,
                f"Server '{registry_name}' has no supported install candidate.",
            )

        if package is not None:
            runtime = "npx" if package.registry_type == "npm" else "uvx"
            if shutil.which(runtime) is None:
                raise McpInstallError(
                    McpStatus.RUNTIME_MISSING,
                    f"'{runtime}' is not installed on this host. Install it yourself "
                    "(Purrcy never installs runtimes), then retry.",
                )
            pinned = (
                f"{package.identifier}@{package.version}" if package.version else package.identifier
            )
            if package.registry_type == "npm":
                command, args = runtime, ["-y", pinned, *package.runtime_arguments]
            else:
                command, args = runtime, [pinned, *package.runtime_arguments]
            plan_transport, url, env_vars = "stdio", "", list(package.environment_variables)
        else:
            assert remote is not None
            if not remote.url.startswith("https://"):
                raise McpInstallError(McpStatus.POLICY_DENIED, "Remote MCP servers must use https.")
            command, args = "", _empty_str_list()
            plan_transport, url, env_vars = "streamable-http", remote.url, list(remote.headers)

        tools, probe_error = await self._probe_tools(
            slug,
            command=command,
            args=args,
            url=url,
            env_vars=env_vars,
        )
        if len(tools) + self._enabled_tool_count(exclude=slug) > MCP_TOOL_CAP:
            raise McpInstallError(
                McpStatus.POLICY_DENIED,
                f"Enabling this server would exceed the {MCP_TOOL_CAP}-tool cap for "
                "third-party MCP tools. Disable or remove another server first.",
            )
        return McpInstallPlan(
            server_name=slug,
            registry_name=entry.name,
            description=entry.description,
            version=entry.version,
            transport=plan_transport,
            command=command,
            args=args,
            url=url,
            env_vars=env_vars,
            tools=tools,
            probe_error=probe_error,
            is_update=existing is not None,
        )

    async def _probe_tools(
        self,
        server_name: str,
        *,
        command: str,
        args: list[str],
        url: str,
        env_vars: list[McpEnvVar],
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Best-effort one-shot connection to cache the tool list; never fatal."""
        record = {
            "name": server_name,
            "transport": "streamable-http" if url else "stdio",
            "command": command,
            "args_json": json.dumps(args),
            "url": url,
            "env_json": json.dumps(
                [{"name": v.name, "required": v.required, "secret": v.secret} for v in env_vars]
            ),
        }
        config = self.build_server_config(record, require_secrets=False)
        if config is None:
            return [], "required secrets are not set yet"
        was_registered = self._mcp_client.is_registered(server_name)
        self._mcp_client.register_server(config)
        try:
            definitions = await self._mcp_client.list_tool_definitions(server_name)
            tools = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                    "read_only_hint": tool.read_only_hint,
                }
                for tool in definitions
            ]
            return tools, None
        except Exception as exc:
            return [], str(exc) or type(exc).__name__
        finally:
            await self._mcp_client.close_server(server_name)
            if not was_registered:
                self._mcp_client.unregister_server(server_name)

    # --- persistence ---------------------------------------------------------------

    async def commit_install(self, plan: McpInstallPlan) -> str:
        now = _now()
        existing = self._rows.get(plan.server_name)
        enabled = int(existing["enabled"]) if existing is not None else 1
        auto_approve = int(existing["auto_approve_readonly"]) if existing is not None else 0
        created_at = str(existing["created_at"]) if existing is not None else now
        env_json = json.dumps(
            [
                {
                    "name": var.name,
                    "description": var.description,
                    "required": var.required,
                    "secret": var.secret,
                }
                for var in plan.env_vars
            ]
        )
        await self._db.connection.execute(
            """
            INSERT INTO mcp_servers (
                name, registry_name, description, version, transport, command,
                args_json, url, env_json, tools_json, enabled, auto_approve_readonly,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                registry_name = excluded.registry_name,
                description = excluded.description,
                version = excluded.version,
                transport = excluded.transport,
                command = excluded.command,
                args_json = excluded.args_json,
                url = excluded.url,
                env_json = excluded.env_json,
                tools_json = excluded.tools_json,
                updated_at = excluded.updated_at
            """,
            (
                plan.server_name,
                plan.registry_name,
                plan.description,
                plan.version,
                plan.transport,
                plan.command,
                json.dumps(plan.args),
                plan.url,
                env_json,
                json.dumps(plan.tools),
                enabled,
                auto_approve,
                created_at,
                now,
            ),
        )
        await self._db.connection.commit()
        record = {
            "name": plan.server_name,
            "registry_name": plan.registry_name,
            "description": plan.description,
            "version": plan.version,
            "transport": plan.transport,
            "command": plan.command,
            "args_json": json.dumps(plan.args),
            "url": plan.url,
            "env_json": env_json,
            "tools_json": json.dumps(plan.tools),
            "enabled": enabled,
            "auto_approve_readonly": auto_approve,
            "created_at": created_at,
            "updated_at": now,
        }
        self._rows[plan.server_name] = record
        if enabled:
            self._register_config(record)
        return mcp_status_payload(
            McpStatus.OK,
            retryable=False,
            hint=(
                f"Installed MCP server '{plan.server_name}' ({len(plan.tools)} tools)."
                if not plan.probe_error
                else f"Installed MCP server '{plan.server_name}'; tools stay hidden until "
                "the connection succeeds (set required secrets in Settings → Extensions, "
                "then refresh tools)."
            ),
            server=plan.server_name,
            version=plan.version,
            tools=len(plan.tools),
            update=plan.is_update,
        )

    async def refresh_tools(self, server_name: str) -> str:
        record = self._rows.get(server_name)
        if record is None:
            return mcp_status_payload(
                McpStatus.NOT_FOUND,
                retryable=False,
                hint=f"Server '{server_name}' is not installed.",
            )
        env_vars = [
            McpEnvVar(
                name=str(var.get("name") or ""),
                required=bool(var.get("required")),
                secret=bool(var.get("secret")),
            )
            for var in cast(list[dict[str, Any]], json.loads(str(record["env_json"])))
        ]
        tools, probe_error = await self._probe_tools(
            server_name,
            command=str(record["command"]),
            args=cast(list[str], json.loads(str(record["args_json"]))),
            url=str(record["url"]),
            env_vars=env_vars,
        )
        if probe_error is None:
            if len(tools) + self._enabled_tool_count(exclude=server_name) > MCP_TOOL_CAP:
                return mcp_status_payload(
                    McpStatus.POLICY_DENIED,
                    retryable=False,
                    hint=f"Refresh would exceed the {MCP_TOOL_CAP}-tool cap.",
                )
            record["tools_json"] = json.dumps(tools)
            record["updated_at"] = _now()
            await self._db.connection.execute(
                "UPDATE mcp_servers SET tools_json = ?, updated_at = ? WHERE name = ?",
                (record["tools_json"], record["updated_at"], server_name),
            )
            await self._db.connection.commit()
            if record["enabled"]:
                self._register_config(record)
        return mcp_status_payload(
            McpStatus.OK if probe_error is None else McpStatus.UNREACHABLE,
            retryable=probe_error is not None,
            hint=probe_error or f"Refreshed {len(tools)} tools.",
            server=server_name,
            tools=len(tools),
        )

    async def remove(self, server_name: str) -> None:
        record = self._rows.pop(server_name, None)
        await self._mcp_client.close_server(server_name)
        self._mcp_client.unregister_server(server_name)
        await self._db.connection.execute("DELETE FROM mcp_servers WHERE name = ?", (server_name,))
        await self._db.connection.commit()
        if record is not None:
            for var in cast(list[dict[str, Any]], json.loads(str(record["env_json"]))):
                env_name = str(var.get("name") or "")
                if env_name:
                    self._secret_store.delete(self.secret_key(server_name, env_name))

    async def set_enabled(self, server_name: str, enabled: bool) -> str:
        record = self._rows.get(server_name)
        if record is None:
            return mcp_status_payload(
                McpStatus.NOT_FOUND,
                retryable=False,
                hint=f"Server '{server_name}' is not installed.",
            )
        if enabled:
            tools = cast(list[dict[str, Any]], json.loads(str(record["tools_json"])))
            if len(tools) + self._enabled_tool_count(exclude=server_name) > MCP_TOOL_CAP:
                return mcp_status_payload(
                    McpStatus.POLICY_DENIED,
                    retryable=False,
                    hint=f"Enabling would exceed the {MCP_TOOL_CAP}-tool cap.",
                )
        record["enabled"] = 1 if enabled else 0
        record["updated_at"] = _now()
        await self._db.connection.execute(
            "UPDATE mcp_servers SET enabled = ?, updated_at = ? WHERE name = ?",
            (record["enabled"], record["updated_at"], server_name),
        )
        await self._db.connection.commit()
        if enabled:
            self._register_config(record)
        else:
            await self._mcp_client.close_server(server_name)
            self._mcp_client.unregister_server(server_name)
        return mcp_status_payload(
            McpStatus.OK, retryable=False, hint="Updated.", server=server_name
        )

    async def set_auto_approve_readonly(self, server_name: str, value: bool) -> None:
        record = self._rows.get(server_name)
        if record is None:
            return
        record["auto_approve_readonly"] = 1 if value else 0
        record["updated_at"] = _now()
        await self._db.connection.execute(
            "UPDATE mcp_servers SET auto_approve_readonly = ?, updated_at = ? WHERE name = ?",
            (record["auto_approve_readonly"], record["updated_at"], server_name),
        )
        await self._db.connection.commit()

    async def set_secret(self, server_name: str, env_name: str, value: str) -> None:
        record = self._rows.get(server_name)
        if record is None:
            return
        self._secret_store.set(self.secret_key(server_name, env_name), value)
        await self._mcp_client.close_server(server_name)
        if record["enabled"]:
            self._register_config(record)

    # --- model-facing exposure -------------------------------------------------------

    def _enabled_tool_count(self, *, exclude: str | None = None) -> int:
        total = 0
        for name, record in self._rows.items():
            if name == exclude or not record["enabled"]:
                continue
            total += len(cast(list[Any], json.loads(str(record["tools_json"]))))
        return total

    def tool_schemas(self) -> list[dict[str, Any]]:
        if not self._enabled:
            return []
        schemas: list[dict[str, Any]] = []
        for name, record in sorted(self._rows.items()):
            if not record["enabled"]:
                continue
            for tool in cast(list[dict[str, Any]], json.loads(str(record["tools_json"]))):
                parameters = cast(
                    dict[str, Any],
                    tool.get("input_schema") or {"type": "object", "properties": {}},
                )
                schemas.append(
                    {
                        "type": "function",
                        "function": {
                            "name": namespaced_tool_name(name, str(tool["name"])),
                            "description": f"[{name}] {tool.get('description') or ''}".strip(),
                            "parameters": parameters,
                        },
                    }
                )
        return schemas

    def readonly_tool_schemas(self, server_names: Iterable[str]) -> list[dict[str, Any]]:
        if not self._enabled:
            return []
        allowed = set(server_names)
        if not allowed:
            return []
        schemas: list[dict[str, Any]] = []
        for name, record in sorted(self._rows.items()):
            if name not in allowed or not record["enabled"]:
                continue
            for tool in cast(list[dict[str, Any]], json.loads(str(record["tools_json"]))):
                if not bool(tool.get("read_only_hint")):
                    continue
                parameters = cast(
                    dict[str, Any],
                    tool.get("input_schema") or {"type": "object", "properties": {}},
                )
                schemas.append(
                    {
                        "type": "function",
                        "function": {
                            "name": namespaced_tool_name(name, str(tool["name"])),
                            "description": f"[{name}] {tool.get('description') or ''}".strip(),
                            "parameters": parameters,
                        },
                    }
                )
        return schemas

    def is_readonly_tool(self, server_name: str, tool_name: str) -> bool:
        if not self._enabled:
            return False
        record = self._rows.get(server_name)
        if record is None or not record["enabled"]:
            return False
        for tool in cast(list[dict[str, Any]], json.loads(str(record["tools_json"]))):
            if str(tool["name"]) == tool_name:
                return bool(tool.get("read_only_hint"))
        return False

    def server_record(self, server_name: str) -> dict[str, Any] | None:
        return self._rows.get(server_name)

    def needs_approval(self, server_name: str, tool_name: str) -> bool:
        record = self._rows.get(server_name)
        if record is None or not record["enabled"]:
            return True
        if not record["auto_approve_readonly"]:
            return True
        for tool in cast(list[dict[str, Any]], json.loads(str(record["tools_json"]))):
            if str(tool["name"]) == tool_name:
                return not bool(tool.get("read_only_hint"))
        return True

    async def call_tool(
        self, server_name: str, tool_name: str, arguments: dict[str, Any]
    ) -> McpToolCallResult:
        return await self._mcp_client.call_tool(server_name, tool_name, arguments)

    def snapshot(self) -> list[dict[str, Any]]:
        """Manage-only listing for the Extensions tab (no secret values)."""
        items: list[dict[str, Any]] = []
        for name, record in sorted(self._rows.items()):
            env_vars = cast(list[dict[str, Any]], json.loads(str(record["env_json"])))
            tools = cast(list[dict[str, Any]], json.loads(str(record["tools_json"])))
            items.append(
                {
                    "name": name,
                    "registry_name": str(record["registry_name"]),
                    "description": str(record["description"]),
                    "version": str(record["version"]),
                    "transport": str(record["transport"]),
                    "command": str(record["command"]),
                    "args": cast(list[str], json.loads(str(record["args_json"]))),
                    "url": str(record["url"]),
                    "enabled": bool(record["enabled"]),
                    "auto_approve_readonly": bool(record["auto_approve_readonly"]),
                    "tool_count": len(tools),
                    "env_vars": [
                        {
                            "name": str(var.get("name") or ""),
                            "description": str(var.get("description") or ""),
                            "required": bool(var.get("required")),
                            "secret_set": self._secret_store.get(
                                self.secret_key(name, str(var.get("name") or ""))
                            )
                            not in (None, ""),
                        }
                        for var in env_vars
                    ],
                }
            )
        return items
