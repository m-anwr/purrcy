"""Offline real-@playwright/mcp + headless Chromium integration tests.

Exercises the real pinned @playwright/mcp stdio server and headless Chromium
against in-process local http://127.0.0.1 fixture servers on two ephemeral ports
(port A allowlisted, port B unallowlisted) with zero external network access.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import os
import re
import threading
import time
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from purrcy.browser_policy import BrowserExecutionContext
from purrcy.browser_runtime import playwright_mcp_binary
from purrcy.browser_screenshots import (
    SCREENSHOT_MAX_EDGE_PX,
    parse_stored_screenshot_meta,
    prune_browser_trace_screenshots,
    resolve_screenshot_file,
)
from purrcy.config import HostConfig, load_config_readonly
from purrcy.db import Database
from purrcy.mcp_client import (
    DEFAULT_DENY_TOOLS,
    PLAYWRIGHT_SERVER_NAME,
    BrowserLeaseManager,
    McpClientManager,
    McpServerConfig,
    build_playwright_mcp_args,
    build_sanitized_mcp_env,
)
from purrcy.paths import HostPaths, resolve_paths
from purrcy.tools import BROWSER_SNAPSHOT_LLM_MAX_BYTES, LocalToolRunner

pytestmark = pytest.mark.browser


@dataclass(frozen=True, slots=True)
class DualFixtureServers:
    origin_a: str
    origin_b: str
    port_a: int
    port_b: int


def _make_large_html() -> bytes:
    items = "\n".join(
        f"<li>Diagnostic entry #{i:04d} — subsystem status nominal with payload segment "
        f"alpha-beta-gamma-{i:04d}</li>"
        for i in range(600)
    )
    html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>Large Snapshot Page</title></head><body>"
        "<h1>Large Snapshot Benchmark</h1>"
        f"<ul>{items}</ul>"
        "</body></html>"
    )
    return html.encode("utf-8")


def _make_home_html() -> bytes:
    html = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>Fixture A Home</title>
</head>
<body>
  <h1>Welcome to Fixture A</h1>
  <form id="demo-form">
    <label for="project-input">Project Name</label>
    <input id="project-input" name="project" aria-label="Project Name" type="text" />
    <button id="submit-btn" type="submit">Save Project</button>
  </form>
  <p id="result" role="status">Idle</p>
  <p><a href="/download/report.txt" download="report.txt">Download Report</a></p>
  <script>
    document.getElementById('demo-form').addEventListener('submit', function (event) {
      event.preventDefault();
      var val = document.getElementById('project-input').value;
      document.getElementById('result').textContent = 'Saved: ' + val;
    });
  </script>
</body>
</html>
"""
    return html.encode("utf-8")


def _make_secret_b_html() -> bytes:
    html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>Unallowlisted Secret B</title></head><body>"
        "<h1>TOP_SECRET_PORT_B_PAYLOAD</h1>"
        "</body></html>"
    )
    return html.encode("utf-8")


@pytest.fixture(scope="module")
def dual_fixture_servers() -> Iterator[DualFixtureServers]:
    """Start two ephemeral local HTTP servers on 127.0.0.1 (port A allowlisted, port B blocked)."""
    port_b_holder: list[int] = []

    class HandlerB(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = _make_secret_b_html()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    server_b = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HandlerB)
    port_b = int(server_b.server_address[1])
    port_b_holder.append(port_b)

    home_bytes = _make_home_html()
    large_bytes = _make_large_html()
    download_bytes = b"Downloaded fixture report payload 42\n"

    class HandlerA(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/" or self.path.startswith("/?"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(home_bytes)))
                self.end_headers()
                self.wfile.write(home_bytes)
                return

            if self.path == "/large":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(large_bytes)))
                self.end_headers()
                self.wfile.write(large_bytes)
                return

            if self.path == "/redirect-to-b":
                target = f"http://127.0.0.1:{port_b_holder[0]}/secret"
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if self.path == "/download/report.txt":
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="report.txt"')
                self.send_header("Content-Length", str(len(download_bytes)))
                self.end_headers()
                self.wfile.write(download_bytes)
                return

            self.send_response(404)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            del format, args

    server_a = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HandlerA)
    port_a = int(server_a.server_address[1])

    thread_a = threading.Thread(target=server_a.serve_forever, daemon=True)
    thread_b = threading.Thread(target=server_b.serve_forever, daemon=True)
    thread_a.start()
    thread_b.start()

    try:
        yield DualFixtureServers(
            origin_a=f"http://127.0.0.1:{port_a}",
            origin_b=f"http://127.0.0.1:{port_b}",
            port_a=port_a,
            port_b=port_b,
        )
    finally:
        server_a.shutdown()
        server_a.server_close()
        server_b.shutdown()
        server_b.server_close()


class _VisionStubRouter:
    """Minimal router double reporting a vision-capable model for screenshot tests."""

    def effective_model_for_role(self, role: str) -> str | None:
        del role
        return "openai/gpt-4o"

    def has_explicit_role_override(self, role: str) -> bool:
        del role
        return False


def _resolve_installed_runtime() -> tuple[Path, Path, Path]:
    """Locate pre-installed @playwright/mcp binary and Chromium browsers dir."""
    source_paths = resolve_paths(os.environ)
    binary = playwright_mcp_binary(source_paths.browser_runtime_dir)
    if binary is None:
        pytest.fail(
            f"@playwright/mcp binary not found in {source_paths.browser_runtime_dir}. "
            "Run 'purrcy browser install' before pytest -m browser."
        )
    browsers_dir = source_paths.playwright_browsers_dir
    if not browsers_dir.is_dir():
        pytest.fail(
            f"Playwright browsers directory not found at {browsers_dir}. "
            "Run 'purrcy browser install' before pytest -m browser."
        )
    return binary, source_paths.browser_runtime_dir, browsers_dir


@asynccontextmanager
async def _open_real_browser_harness(
    tmp_path: Path,
    *,
    allowed_origins: list[str],
) -> AsyncGenerator[
    tuple[LocalToolRunner, McpClientManager, BrowserLeaseManager, HostPaths, Path],
    None,
]:
    """Create an isolated LocalToolRunner wired to real pinned @playwright/mcp + Chromium."""
    binary, runtime_dir, browsers_dir = _resolve_installed_runtime()

    home_dir = tmp_path / "home"
    workspace_dir = tmp_path / "workspace"
    home_dir.mkdir(parents=True, exist_ok=True)
    workspace_dir.mkdir(parents=True, exist_ok=True)

    env: dict[str, str] = {
        "PURRCY_HOME": str(home_dir),
        "PURRCY_TOOLS_DEFAULT_WORKING_DIR": str(workspace_dir),
        "PURRCY_BROWSER_ALLOWED_ORIGINS": ",".join(allowed_origins),
    }
    paths: HostPaths = resolve_paths(env)
    paths.ensure_dirs()
    paths.browser_profile_dir.mkdir(parents=True, exist_ok=True)
    paths.browser_downloads_dir.mkdir(parents=True, exist_ok=True)
    paths.browser_traces_dir.mkdir(parents=True, exist_ok=True)

    config: HostConfig = load_config_readonly(paths.config_file, env=env)

    mcp_client = McpClientManager()
    mcp_client.register_server(
        McpServerConfig(
            name=PLAYWRIGHT_SERVER_NAME,
            command=str(binary),
            args=build_playwright_mcp_args(paths, config),
            env=build_sanitized_mcp_env(os.environ, playwright_browsers_dir=browsers_dir),
            cwd=runtime_dir,
            deny_tools=DEFAULT_DENY_TOOLS,
        )
    )
    browser_lease = BrowserLeaseManager()

    db = Database(paths.db_file)
    await db.open()
    runner = LocalToolRunner(
        db=db,
        config=config.tools,
        mcp_client=mcp_client,
        browser_lease=browser_lease,
        browser_config=config.browser,
        browser_traces_dir=paths.browser_traces_dir,
        llm_router=_VisionStubRouter(),
        paths=paths,
        env=env,
    )
    try:
        yield runner, mcp_client, browser_lease, paths, workspace_dir
    finally:
        await mcp_client.shutdown()
        await db.close()


def _find_ref_by_label(snapshot_text: str, label: str) -> str:
    """Extract an element ref (e.g. e12) from a Playwright ARIA snapshot line matching label."""
    pattern = re.compile(rf"{re.escape(label)}.*?\[ref=([A-Za-z0-9_-]+)\]", re.IGNORECASE)
    match = pattern.search(snapshot_text)
    assert match is not None, (
        f"Could not find ref for label {label!r} in snapshot:\n{snapshot_text}"
    )
    return match.group(1)


async def test_browser_real_mcp_smoke_lazy_startup_lease_and_teardown(
    tmp_path: Path,
    dual_fixture_servers: DualFixtureServers,
) -> None:
    """Smoke: lazy @playwright/mcp startup, exclusive browser lease, and clean SIGTERM teardown."""
    async with _open_real_browser_harness(
        tmp_path, allowed_origins=[dual_fixture_servers.origin_a]
    ) as (runner, mcp_client, browser_lease, _paths, _workspace_dir):
        # 1. Lazy startup: subprocess is NOT running before first browser tool call
        assert mcp_client.is_registered(PLAYWRIGHT_SERVER_NAME) is True
        assert mcp_client.is_running(PLAYWRIGHT_SERVER_NAME) is False

        ctx_a = BrowserExecutionContext()
        nav = await runner.execute(
            "browser_navigate",
            {"url": f"{dual_fixture_servers.origin_a}/"},
            lease_owner="turn:smoke_a",
            browser_context=ctx_a,
        )
        assert nav.ok is True, f"browser_navigate failed: {nav.llm_output}"
        assert mcp_client.is_running(PLAYWRIGHT_SERVER_NAME) is True
        assert "Welcome to Fixture A" in nav.llm_output
        assert browser_lease.active_owner == "turn:smoke_a"

        # 2. Exclusive browser lease: concurrent second owner receives browser_busy
        busy = await runner.execute(
            "browser_snapshot",
            {},
            lease_owner="turn:smoke_b",
            browser_context=BrowserExecutionContext(),
        )
        assert busy.ok is False
        busy_payload = json.loads(busy.llm_output)
        assert busy_payload["error"] == "browser_busy"
        assert busy_payload["active_owner"] == "turn:smoke_a"

        # 3. Clean SIGTERM teardown via McpClientManager.shutdown()
        await mcp_client.shutdown()
        assert mcp_client.is_running(PLAYWRIGHT_SERVER_NAME) is False
        browser_lease.release("turn:smoke_a")


async def test_browser_real_mcp_snapshot_truncation_and_form_fill_click(
    tmp_path: Path,
    dual_fixture_servers: DualFixtureServers,
) -> None:
    """Verify real ARIA snapshot 24 KB head+tail truncation and live form fill + click."""
    async with _open_real_browser_harness(
        tmp_path, allowed_origins=[dual_fixture_servers.origin_a]
    ) as (runner, _mcp_client, browser_lease, _paths, _workspace_dir):
        ctx = BrowserExecutionContext()

        # 1. Large page ARIA snapshot exceeds 24 KB and is head+tail truncated
        nav_large = await runner.execute(
            "browser_navigate",
            {"url": f"{dual_fixture_servers.origin_a}/large"},
            lease_owner="turn:form_1",
            browser_context=ctx,
        )
        assert nav_large.ok is True, f"navigate /large failed: {nav_large.llm_output}"

        large_snap = await runner.execute(
            "browser_snapshot",
            {},
            lease_owner="turn:form_1",
            browser_context=ctx,
        )
        assert large_snap.ok is True
        assert large_snap.truncated is True
        # Bounded near 24 KB cap (+ untrusted wrapper + truncation hint overhead)
        assert len(large_snap.llm_output.encode("utf-8")) < BROWSER_SNAPSHOT_LLM_MAX_BYTES + 2048
        assert "Diagnostic entry #0000" in large_snap.llm_output
        assert "Diagnostic entry #0599" in large_snap.llm_output

        # 2. Form fill + click on allowlisted port A
        nav_home = await runner.execute(
            "browser_navigate",
            {"url": f"{dual_fixture_servers.origin_a}/"},
            lease_owner="turn:form_1",
            browser_context=ctx,
        )
        assert nav_home.ok is True

        snap_before = await runner.execute(
            "browser_snapshot",
            {},
            lease_owner="turn:form_1",
            browser_context=ctx,
        )
        assert snap_before.ok is True

        input_ref = _find_ref_by_label(snap_before.llm_output, "Project Name")
        submit_ref = _find_ref_by_label(snap_before.llm_output, "Save Project")

        typed = await runner.execute(
            "browser_type",
            {"element": "Project Name", "ref": input_ref, "text": "Purrcy Real MCP"},
            lease_owner="turn:form_1",
            browser_context=ctx,
        )
        assert typed.ok is True, f"browser_type failed: {typed.llm_output}"

        clicked = await runner.execute(
            "browser_click",
            {"element": "Save Project", "ref": submit_ref},
            lease_owner="turn:form_1",
            browser_context=ctx,
        )
        assert clicked.ok is True, f"browser_click failed: {clicked.llm_output}"

        snap_after = await runner.execute(
            "browser_snapshot",
            {},
            lease_owner="turn:form_1",
            browser_context=ctx,
        )
        assert snap_after.ok is True
        assert "Saved: Purrcy Real MCP" in snap_after.llm_output
        browser_lease.release("turn:form_1")


async def test_browser_real_mcp_http_302_redirect_to_unallowlisted_port_blocked(
    tmp_path: Path,
    dual_fixture_servers: DualFixtureServers,
) -> None:
    """HTTP 302 redirect from allowlisted port A to unallowlisted port B is blocked."""
    async with _open_real_browser_harness(
        tmp_path, allowed_origins=[dual_fixture_servers.origin_a]
    ) as (runner, _mcp_client, browser_lease, _paths, _workspace_dir):
        ctx = BrowserExecutionContext()

        # Navigate to port A endpoint that issues 302 -> unallowlisted port B
        res = await runner.execute(
            "browser_navigate",
            {"url": f"{dual_fixture_servers.origin_a}/redirect-to-b"},
            lease_owner="turn:redirect_1",
            browser_context=ctx,
        )
        assert res.ok is False
        assert "TOP_SECRET_PORT_B_PAYLOAD" not in res.llm_output
        assert "TOP_SECRET_PORT_B_PAYLOAD" not in res.db_output
        parsed = json.loads(res.llm_output)
        assert parsed["error"] == "blocked_origin_redirect"
        assert parsed["origin"] == dual_fixture_servers.origin_b
        browser_lease.release("turn:redirect_1")


async def test_browser_real_mcp_file_download_readable_under_web_taint(
    tmp_path: Path,
    dual_fixture_servers: DualFixtureServers,
) -> None:
    """Downloaded file lands in browser-downloads and is readable via file_read under web-taint."""
    async with _open_real_browser_harness(
        tmp_path, allowed_origins=[dual_fixture_servers.origin_a]
    ) as (runner, _mcp_client, browser_lease, paths, workspace_dir):
        ctx = BrowserExecutionContext()
        outside_file = workspace_dir / "notes.txt"
        outside_file.write_text("workspace secret note\n", encoding="utf-8")

        nav = await runner.execute(
            "browser_navigate",
            {"url": f"{dual_fixture_servers.origin_a}/"},
            lease_owner="turn:download_1",
            browser_context=ctx,
        )
        assert nav.ok is True
        assert ctx.web_tainted is True

        snap = await runner.execute(
            "browser_snapshot",
            {},
            lease_owner="turn:download_1",
            browser_context=ctx,
        )
        download_ref = _find_ref_by_label(snap.llm_output, "Download Report")

        click_res = await runner.execute(
            "browser_click",
            {"element": "Download Report", "ref": download_ref},
            lease_owner="turn:download_1",
            browser_context=ctx,
        )
        assert click_res.ok is True, f"download click failed: {click_res.llm_output}"

        # Wait briefly for Chromium to flush download file into browser-downloads.
        # @playwright/mcp shares --output-dir with downloads and also writes console-*.log there.
        deadline = time.monotonic() + 5.0
        downloaded_files: list[Path] = []
        while time.monotonic() < deadline:
            downloaded_files = [
                p
                for p in paths.browser_downloads_dir.rglob("report.txt")
                if p.is_file() and not p.name.endswith(".crdownload")
            ]
            if downloaded_files:
                break
            await asyncio.sleep(0.1)

        assert downloaded_files, (
            f"Expected downloaded file in {paths.browser_downloads_dir}; "
            f"click output: {click_res.llm_output}"
        )
        dl_file = downloaded_files[0]

        # Downloads carve-out: file_read inside browser-downloads stays auto-approved under taint
        assert (
            runner.needs_approval(
                "file_read",
                {"path": str(dl_file)},
                browser_context=ctx,
            )
            is False
        )
        # Meanwhile, file_read outside browser-downloads IS escalated under web-taint
        assert (
            runner.needs_approval(
                "file_read",
                {"path": str(outside_file)},
                browser_context=ctx,
            )
            is True
        )

        read_res = await runner.execute(
            "file_read",
            {"path": str(dl_file)},
            browser_context=ctx,
        )
        assert read_res.ok is True
        assert "Downloaded fixture report payload 42" in read_res.llm_output
        browser_lease.release("turn:download_1")


async def test_browser_real_mcp_viewport_jpeg_screenshot_and_retention_pruning(
    tmp_path: Path,
    dual_fixture_servers: DualFixtureServers,
) -> None:
    """Viewport JPEG screenshot (<=1280 px) is saved to browser-traces/ and pruned by retention."""
    async with _open_real_browser_harness(
        tmp_path, allowed_origins=[dual_fixture_servers.origin_a]
    ) as (runner, _mcp_client, browser_lease, paths, _workspace_dir):
        ctx = BrowserExecutionContext()

        nav = await runner.execute(
            "browser_navigate",
            {"url": f"{dual_fixture_servers.origin_a}/"},
            lease_owner="turn:ss_1",
            browser_context=ctx,
        )
        assert nav.ok is True

        ss = await runner.execute(
            "browser_take_screenshot",
            {"type": "jpeg"},
            lease_owner="turn:ss_1",
            execution_id="turn_real_ss",
            tool_run_id="tr_real_ss",
            browser_context=ctx,
        )
        assert ss.ok is True, f"browser_take_screenshot failed: {ss.llm_output}"
        meta = parse_stored_screenshot_meta(ss.screenshot_meta_json)
        assert meta is not None
        assert 0 < meta.width <= SCREENSHOT_MAX_EDGE_PX
        assert 0 < meta.height <= SCREENSHOT_MAX_EDGE_PX
        assert meta.byte_size > 0

        saved = resolve_screenshot_file(paths.browser_traces_dir, meta.relative_path)
        assert saved is not None and saved.is_file()
        raw_bytes = saved.read_bytes()
        assert raw_bytes[:2] == b"\xff\xd8"  # JPEG magic header

        # Retention pruning: 8 days in the future deletes the 7-day-expired screenshot
        deleted = prune_browser_trace_screenshots(
            paths.browser_traces_dir,
            retention_days=7,
            now=datetime.now(UTC) + timedelta(days=8),
        )
        assert deleted == 1
        assert not saved.exists()
        browser_lease.release("turn:ss_1")
