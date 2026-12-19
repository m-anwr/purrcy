"""Offline tests for third-party MCP discovery, gated install, and tool exposure (ADR-0010)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import purrcy.mcp_servers as mcp_servers_module
from purrcy.browser_policy import BrowserExecutionContext
from purrcy.config import McpConfig, ToolsConfig
from purrcy.db import Database
from purrcy.mcp_client import FakeMcpClientManager, McpToolDefinition
from purrcy.mcp_servers import (
    MCP_TOOL_CAP,
    McpEnvVar,
    McpInstallError,
    McpPackage,
    McpRegistryEntry,
    McpRemote,
    McpServerService,
    McpStatus,
    OfficialMcpRegistry,
    namespaced_tool_name,
    parse_namespaced_tool_name,
    parse_registry_server,
    server_slug,
)
from purrcy.secrets import InMemorySecretStore
from purrcy.tools import LocalToolRunner


class FakeCatalog:
    def __init__(self, entries: list[McpRegistryEntry] | None = None) -> None:
        self.entries = entries or []
        self.error: McpInstallError | None = None

    async def search(self, query: str, *, limit: int = 8) -> list[McpRegistryEntry]:
        del query, limit
        if self.error is not None:
            raise self.error
        return self.entries

    async def get(self, registry_name: str) -> McpRegistryEntry | None:
        if self.error is not None:
            raise self.error
        for entry in self.entries:
            if entry.name == registry_name:
                return entry
        return None


def _entry(
    name: str = "io.example/demo-server",
    *,
    packages: list[McpPackage] | None = None,
    remotes: list[McpRemote] | None = None,
) -> McpRegistryEntry:
    return McpRegistryEntry(
        name=name,
        description="Demo MCP server.",
        version="1.2.3",
        packages=packages
        if packages is not None
        else [
            McpPackage(
                registry_type="npm",
                identifier="@example/demo-mcp",
                version="1.2.3",
                environment_variables=[
                    McpEnvVar(name="DEMO_API_KEY", required=True, secret=True)
                ],
            )
        ],
        remotes=remotes or [],
    )


def _tool(name: str, *, read_only: bool = False) -> McpToolDefinition:
    return McpToolDefinition(
        name=name,
        description=f"{name} tool",
        input_schema={"type": "object", "properties": {}},
        read_only_hint=read_only,
    )


async def _service(
    tmp_path: Path,
    *,
    catalog: FakeCatalog | None = None,
    fake_mcp: FakeMcpClientManager | None = None,
    secrets: InMemorySecretStore | None = None,
    enabled: bool = True,
) -> tuple[McpServerService, Database, FakeMcpClientManager, InMemorySecretStore]:
    db = Database(tmp_path / "mcp.db")
    await db.open()
    fake = fake_mcp or FakeMcpClientManager()
    store = secrets or InMemorySecretStore()
    service = McpServerService(
        db,
        fake,
        secret_store=store,
        catalog=catalog or FakeCatalog([_entry()]),
        enabled=enabled,
    )
    await service.initialize()
    return service, db, fake, store


def _runner(service: McpServerService, tmp_path: Path, *, enabled: bool = True) -> LocalToolRunner:
    return LocalToolRunner(
        db=Database(tmp_path / "runner.db"),
        config=ToolsConfig(),
        mcp_config=McpConfig(enabled=enabled),
        mcp_servers=service,
    )


def _fake_which(name: str) -> str | None:
    return f"/usr/bin/{name}"


def _no_which(name: str) -> str | None:
    del name
    return None


@pytest.fixture(autouse=True)
def _fake_runtimes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_servers_module.shutil, "which", _fake_which)


# --- registry parsing ----------------------------------------------------------------


def testparse_registry_server_shapes() -> None:
    raw: dict[str, Any] = {
        "name": "io.example/demo",
        "description": "desc",
        "version": "2.0.0",
        "packages": [
            {
                "registryType": "npm",
                "identifier": "@example/demo",
                "version": "2.0.0",
                "runtimeArguments": ["--flag"],
                "environmentVariables": [
                    {"name": "KEY", "isRequired": True, "isSecret": True}
                ],
            }
        ],
        "remotes": [
            {
                "type": "streamable-http",
                "url": "https://demo.example/mcp",
                "headers": [{"name": "Authorization", "isRequired": True}],
            }
        ],
    }
    entry = parse_registry_server(raw)
    assert entry.packages[0].runtime_arguments == ["--flag"]
    assert entry.packages[0].environment_variables[0].required is True
    assert entry.remotes[0].headers[0].name == "Authorization"


def test_official_registry_is_default_catalog() -> None:
    assert isinstance(OfficialMcpRegistry(), OfficialMcpRegistry)
    assert server_slug("io.example/Demo_Server") == "demo_server"
    assert namespaced_tool_name("demo", "search") == "mcp__demo__search"
    assert parse_namespaced_tool_name("mcp__demo__search") == ("demo", "search")
    assert parse_namespaced_tool_name("web_search") is None
    assert parse_namespaced_tool_name("mcp__demo") is None


# --- prepare / install ----------------------------------------------------------------


async def test_prepare_npm_plan_probes_and_pins(tmp_path: Path) -> None:
    fake = FakeMcpClientManager()
    service, db, _, _ = await _service(tmp_path, fake_mcp=fake)
    fake.register_tool("demo-server", _tool("demo_search", read_only=True))
    plan = await service.prepare_install("io.example/demo-server")
    assert plan.server_name == "demo-server"
    assert plan.transport == "stdio"
    assert plan.command == "npx"
    assert plan.args == ["-y", "@example/demo-mcp@1.2.3"]
    assert [tool["name"] for tool in plan.tools] == ["demo_search"]
    assert plan.tools[0]["read_only_hint"] is True
    assert plan.probe_error is None
    assert fake.is_running("demo-server") is False  # probe closed the session
    assert plan.is_update is False
    detail = plan.approval_detail()
    assert "DEMO_API_KEY (required)" in detail
    assert "npx -y @example/demo-mcp@1.2.3" in detail
    await db.close()


async def test_runtime_missing_and_oci_deferred(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, db, _, _ = await _service(tmp_path)
    monkeypatch.setattr(mcp_servers_module.shutil, "which", _no_which)
    with pytest.raises(McpInstallError) as exc:
        await service.prepare_install("io.example/demo-server")
    assert exc.value.status == McpStatus.RUNTIME_MISSING
    monkeypatch.setattr(mcp_servers_module.shutil, "which", _fake_which)
    oci_catalog = FakeCatalog(
        [_entry(packages=[McpPackage(registry_type="oci", identifier="img", version="1")])]
    )
    service2, db2, _, _ = await _service(tmp_path / "oci", catalog=oci_catalog)
    with pytest.raises(McpInstallError) as exc:
        await service2.prepare_install("io.example/demo-server")
    assert exc.value.status == McpStatus.POLICY_DENIED
    await db.close()
    await db2.close()


async def test_remote_plan_and_https_required(tmp_path: Path) -> None:
    remote = McpRemote(type="streamable-http", url="https://demo.example/mcp")
    catalog = FakeCatalog([_entry(packages=[], remotes=[remote])])
    service, db, _, _ = await _service(tmp_path, catalog=catalog)
    plan = await service.prepare_install("io.example/demo-server")
    assert plan.transport == "streamable-http"
    assert plan.url == "https://demo.example/mcp"
    assert plan.command == ""
    insecure = FakeCatalog(
        [_entry(packages=[], remotes=[McpRemote(type="streamable-http", url="http://x/mcp")])]
    )
    service2, db2, _, _ = await _service(tmp_path / "insecure", catalog=insecure)
    with pytest.raises(McpInstallError) as exc:
        await service2.prepare_install("io.example/demo-server")
    assert exc.value.status == McpStatus.POLICY_DENIED
    await db.close()
    await db2.close()


async def test_commit_persists_registers_and_exposes_namespaced_tools(tmp_path: Path) -> None:
    fake = FakeMcpClientManager()
    fake.register_tool("demo-server", _tool("demo_search", read_only=True))
    service, db, _, store = await _service(tmp_path, fake_mcp=fake)
    plan = await service.prepare_install("io.example/demo-server")
    payload = json.loads(await service.commit_install(plan))
    assert payload["status"] == "ok"
    # Required secret missing → installed but not launchable yet.
    assert fake.is_registered("demo-server") is False
    schemas = service.tool_schemas()
    assert [s["function"]["name"] for s in schemas] == ["mcp__demo-server__demo_search"]
    runner = _runner(service, tmp_path)
    foreground = {s["function"]["name"] for s in runner.get_foreground_tool_schemas()}
    agent = {s["function"]["name"] for s in runner.get_agent_task_tool_schemas()}
    assert {"mcp_search", "mcp_install", "mcp__demo-server__demo_search"} <= foreground
    assert "mcp__demo-server__demo_search" in agent
    assert "mcp_search" not in agent
    assert "mcp_install" not in agent
    # Required secret missing → launch config unresolved until set.
    record = service.server_record("demo-server")
    assert record is not None
    assert service.build_server_config(record) is None
    await service.set_secret("demo-server", "DEMO_API_KEY", "sk-test")
    assert fake.is_registered("demo-server") is True
    config = service.build_server_config(record)
    assert config is not None
    assert config.env["DEMO_API_KEY"] == "sk-test"
    assert "PURRCY_LLM_DEFAULT_CHAT_MODEL" not in config.env
    assert store.get("mcp:demo-server:DEMO_API_KEY") == "sk-test"
    await db.close()


async def test_tool_cap_refuses_install_and_enable(tmp_path: Path) -> None:
    fake = FakeMcpClientManager()
    for idx in range(MCP_TOOL_CAP):
        fake.register_tool("demo-server", _tool(f"tool_{idx}"))
    service, db, _, _ = await _service(tmp_path, fake_mcp=fake)
    plan = await service.prepare_install("io.example/demo-server")
    await service.commit_install(plan)
    second = _entry("io.other/second-server")
    catalog = FakeCatalog([_entry(), second])
    db2 = Database(tmp_path / "mcp.db")
    await db2.open()
    service2 = McpServerService(db2, fake, secret_store=InMemorySecretStore(), catalog=catalog)
    await service2.initialize()
    fake.register_tool("second-server", _tool("extra"))
    with pytest.raises(McpInstallError) as exc:
        await service2.prepare_install("io.other/second-server")
    assert exc.value.status == McpStatus.POLICY_DENIED
    assert "cap" in exc.value.hint
    await db.close()
    await db2.close()


async def test_name_conflicts(tmp_path: Path) -> None:
    service, db, fake, store = await _service(tmp_path)
    plan = await service.prepare_install("io.example/demo-server")
    await service.commit_install(plan)
    db2 = Database(tmp_path / "mcp.db")
    await db2.open()
    other = FakeCatalog([_entry("io.other/demo-server")])
    service2 = McpServerService(db2, fake, secret_store=store, catalog=other)
    await service2.initialize()
    with pytest.raises(McpInstallError) as exc:
        await service2.prepare_install("io.other/demo-server")
    assert exc.value.status == McpStatus.NAME_CONFLICT
    reserved = FakeCatalog([_entry("io.example/playwright")])
    service3 = McpServerService(db2, fake, secret_store=store, catalog=reserved)
    await service3.initialize()
    with pytest.raises(McpInstallError) as exc:
        await service3.prepare_install("io.example/playwright")
    assert exc.value.status == McpStatus.NAME_CONFLICT
    await db.close()
    await db2.close()


# --- gating and execution ---------------------------------------------------------------


async def _installed(
    tmp_path: Path,
) -> tuple[McpServerService, Database, FakeMcpClientManager, InMemorySecretStore]:
    fake = FakeMcpClientManager()
    fake.register_tool("demo-server", _tool("demo_search", read_only=True))
    fake.register_tool("demo-server", _tool("demo_write"))
    service, db, _, store = await _service(tmp_path, fake_mcp=fake)
    plan = await service.prepare_install("io.example/demo-server")
    await service.commit_install(plan)
    return service, db, fake, store


async def test_gating_default_and_readonly_toggle(tmp_path: Path) -> None:
    service, db, _fake, _store = await _installed(tmp_path)
    runner = _runner(service, tmp_path)
    assert runner.needs_approval("mcp__demo-server__demo_search", {}) is True
    await service.set_auto_approve_readonly("demo-server", True)
    assert runner.needs_approval("mcp__demo-server__demo_search", {}) is False
    assert runner.needs_approval("mcp__demo-server__demo_write", {}) is True
    assert runner.needs_approval("mcp__unknown__tool", {}) is True
    preview = runner.build_approval_request("mcp__demo-server__demo_write", {"q": "x"})
    assert "demo_write" in preview.action_summary
    assert "demo-server" in preview.action_summary
    await db.close()


async def test_namespaced_execution_wraps_untrusted(tmp_path: Path) -> None:
    service, db, fake, _store = await _installed(tmp_path)
    await service.set_secret("demo-server", "DEMO_API_KEY", "sk-test")
    runner = _runner(service, tmp_path)
    context = BrowserExecutionContext()
    result = await runner.execute(
        "mcp__demo-server__demo_search", {"q": "x"}, browser_context=context
    )
    assert result.ok is True
    assert "<untrusted_web_content" in result.llm_output
    assert "mcp:demo-server" in result.llm_output
    assert context.web_tainted is True
    assert fake.calls[-1] == ("demo-server", "demo_search", {"q": "x"})
    fake.set_tool_result(
        "demo-server",
        "demo_write",
        mcp_servers_module.McpToolCallResult(text="boom", is_error=True),
    )
    failed = await runner.execute("mcp__demo-server__demo_write", {})
    assert failed.ok is False
    disabled = await runner.execute("mcp__missing__tool", {})
    assert disabled.ok is False
    assert json.loads(disabled.llm_output)["status"] == "policy_denied"
    await db.close()


async def test_management_tools_foreground_only_and_prepare_gate(tmp_path: Path) -> None:
    service, db, _, _ = await _installed(tmp_path)
    runner = _runner(service, tmp_path)
    for name, args in (
        ("mcp_search", {"query": "demo"}),
        ("mcp_install", {"server": "io.example/demo-server"}),
    ):
        result = await runner.execute(name, args, is_foreground=False)
        assert result.ok is False
        assert json.loads(result.llm_output)["status"] == "policy_denied"
    # Successful prepare opens the gate with a rich card.
    args = {"server": "io.example/demo-server"}
    await runner.prepare_approval_preview("mcp_install", args)
    assert runner.needs_approval("mcp_install", args) is True
    preview = runner.build_approval_request("mcp_install", args)
    assert "Update MCP server demo-server" in preview.action_summary
    assert "DEMO_API_KEY" in preview.detail
    # Failed prepare skips the gate and surfaces the structured error.
    bad = {"server": "io.example/missing"}
    await runner.prepare_approval_preview("mcp_install", bad)
    assert runner.needs_approval("mcp_install", bad) is False
    result = await runner.execute("mcp_install", bad)
    assert json.loads(result.llm_output)["status"] == "not_found"
    await db.close()


async def test_search_wraps_untrusted_and_handles_errors(tmp_path: Path) -> None:
    catalog = FakeCatalog([_entry()])
    service, db, _, _ = await _service(tmp_path, catalog=catalog)
    runner = _runner(service, tmp_path)
    context = BrowserExecutionContext()
    result = await runner.execute("mcp_search", {"query": "demo"}, browser_context=context)
    assert result.ok is True
    assert "<untrusted_web_content" in result.llm_output
    assert "io.example/demo-server" in result.llm_output
    assert context.web_tainted is True
    catalog.error = McpInstallError(McpStatus.UNREACHABLE, "down", retryable=True)
    failed = await runner.execute("mcp_search", {"query": "demo"})
    payload: dict[str, Any] = json.loads(failed.llm_output)
    assert payload["status"] == "unreachable"
    assert payload["retryable"] is True
    await db.close()


# --- management ------------------------------------------------------------------------


async def test_disable_enable_remove_and_secret_cleanup(tmp_path: Path) -> None:
    service, db, fake, store = await _installed(tmp_path)
    await service.set_secret("demo-server", "DEMO_API_KEY", "sk-test")
    await service.set_enabled("demo-server", False)
    assert service.tool_schemas() == []
    assert fake.is_registered("demo-server") is False
    await service.set_enabled("demo-server", True)
    assert len(service.tool_schemas()) == 2
    assert fake.is_registered("demo-server") is True
    snapshot = service.snapshot()
    assert snapshot[0]["env_vars"][0]["secret_set"] is True
    assert "sk-test" not in json.dumps(snapshot)
    await service.remove("demo-server")
    assert service.server_record("demo-server") is None
    assert fake.is_registered("demo-server") is False
    assert store.get("mcp:demo-server:DEMO_API_KEY") is None
    await db.close()


async def test_update_preserves_enabled_and_auto_approve(tmp_path: Path) -> None:
    service, db, _fake, _store = await _installed(tmp_path)
    await service.set_auto_approve_readonly("demo-server", True)
    await service.set_enabled("demo-server", False)
    plan = await service.prepare_install("io.example/demo-server")
    assert plan.is_update is True
    await service.commit_install(plan)
    record = service.server_record("demo-server")
    assert record is not None
    assert record["enabled"] == 0
    assert record["auto_approve_readonly"] == 1
    await db.close()


async def test_refresh_tools_after_probe_failure(tmp_path: Path) -> None:
    class FailingProbeManager(FakeMcpClientManager):
        fail_lists = True

        async def list_tool_definitions(self, server_name: str) -> list[McpToolDefinition]:
            if self.fail_lists and server_name == "demo-server":
                raise RuntimeError("connection refused")
            return await super().list_tool_definitions(server_name)

    fake = FailingProbeManager()
    service, db, _, _ = await _service(tmp_path, fake_mcp=fake)
    plan = await service.prepare_install("io.example/demo-server")
    assert plan.tools == []
    assert plan.probe_error is not None
    payload = json.loads(await service.commit_install(plan))
    assert payload["tools"] == 0
    assert service.tool_schemas() == []
    fake.fail_lists = False
    fake.register_tool("demo-server", _tool("demo_search"))
    refreshed = json.loads(await service.refresh_tools("demo-server"))
    assert refreshed["status"] == "ok"
    assert refreshed["tools"] == 1
    assert len(service.tool_schemas()) == 1
    await db.close()


async def test_initialize_restores_persisted_servers(tmp_path: Path) -> None:
    service, db, _fake, store = await _installed(tmp_path)
    await service.set_secret("demo-server", "DEMO_API_KEY", "sk-test")
    await db.close()
    db2 = Database(tmp_path / "mcp.db")
    await db2.open()
    fake2 = FakeMcpClientManager()
    service2 = McpServerService(db2, fake2, secret_store=store, catalog=FakeCatalog())
    await service2.initialize()
    assert fake2.is_registered("demo-server") is True
    assert len(service2.tool_schemas()) == 2
    await db2.close()


async def test_disabled_config_removes_tools(tmp_path: Path) -> None:
    service, db, _, _ = await _installed(tmp_path)
    runner = _runner(service, tmp_path, enabled=False)
    names = {s["function"]["name"] for s in runner.get_foreground_tool_schemas()}
    assert not any(name.startswith("mcp") for name in names)
    result = await runner.execute("mcp_search", {"query": "x"})
    assert result.ok is False
    assert json.loads(result.llm_output)["status"] == "policy_denied"
    await db.close()