"""Tests for read-only browser tools, untrusted wrapping, snapshot caps, and stage labels."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from purrcy.config import BrowserConfig, ToolsConfig
from purrcy.db import Database
from purrcy.mcp_client import (
    PLAYWRIGHT_SERVER_NAME,
    BrowserLeaseManager,
    FakeMcpClientManager,
    McpToolCallResult,
)
from purrcy.tools import (
    BROWSER_SNAPSHOT_LLM_MAX_BYTES,
    DB_OUTPUT_MAX_BYTES,
    READ_ONLY_BROWSER_TOOLS,
    LocalToolRunner,
    prune_stale_browser_snapshots,
    redact_url,
    requires_approval,
    tool_stage_label,
)


async def _open_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "test.db")
    await db.open()
    return db


class TestUrlRedactionAndStageLabels:
    def test_redact_url_masks_sensitive_query_params_and_preserves_safe_ones(self) -> None:
        raw = (
            "https://github.com/org/repo?tab=readme&access_token=tok123&"
            "api_key=key456&page=2&session=sess789"
        )
        redacted = redact_url(raw)
        assert "tok123" not in redacted
        assert "key456" not in redacted
        assert "sess789" not in redacted
        assert "tab=readme" in redacted
        assert "page=2" in redacted
        assert "REDACTED" in redacted

    def test_stage_label_uses_redacted_verb_hostname_and_never_leaks_paths_or_queries(self) -> None:
        secret_url = "https://github.com/private/secret-repo?token=ghp_supersecret"
        label = tool_stage_label("browser_snapshot", active_url=secret_url)
        assert label == "Reading github.com…"
        assert "private" not in label
        assert "secret-repo" not in label
        assert "ghp_supersecret" not in label

        search_label = tool_stage_label(
            "browser_find",
            args={"text": "my-secret-password"},
            active_url=secret_url,
        )
        assert search_label == "Searching github.com…"
        assert "my-secret-password" not in search_label

        # Fallback when no active URL
        assert tool_stage_label("browser_snapshot") == "Browsing…"
        assert tool_stage_label("browser_close") == "Closing browser…"

    def test_read_only_browser_tools_are_auto_approved_except_tab_create(self) -> None:
        cfg = ToolsConfig()
        for name in READ_ONLY_BROWSER_TOOLS:
            if name == "browser_tabs":
                assert not requires_approval(name, {"action": "list"}, cfg)
                assert not requires_approval(name, {"action": "select", "index": 0}, cfg)
                assert not requires_approval(name, {"action": "close", "index": 0}, cfg)
                assert requires_approval(name, {"action": "create"}, cfg)
            else:
                assert not requires_approval(name, {}, cfg)


class TestReadOnlyBrowserToolExecution:
    async def test_snapshot_wraps_untrusted_content_caps_llm_at_24kb_and_keeps_64kb_db(
        self, tmp_path: Path
    ) -> None:
        db = await _open_db(tmp_path)
        try:
            fake_mcp = FakeMcpClientManager()
            lease = BrowserLeaseManager()
            big_body = "A" * (40 * 1024)  # 40 KB (> 24 KB LLM cap, < 64 KB DB cap)
            raw_snapshot = (
                "- Page URL: https://docs.example.com/guide?token=secret123&section=intro\n"
                "- Page Title: Example Guide\n"
                f"- Page Snapshot:\n{big_body}\nEND_MARKER"
            )
            fake_mcp.set_tool_result(
                PLAYWRIGHT_SERVER_NAME,
                "browser_snapshot",
                McpToolCallResult(text=raw_snapshot),
            )
            runner = LocalToolRunner(
                db=db,
                config=ToolsConfig(),
                mcp_client=fake_mcp,
                browser_lease=lease,
                browser_config=BrowserConfig(),
            )

            res = await runner.execute("browser_snapshot", {}, lease_owner="turn:t1")
            assert res.ok
            assert res.truncated is True
            assert lease.active_owner == "turn:t1"

            # LLM output wrapped in untrusted delimiters and capped near 24 KB + hint
            assert res.llm_output.startswith(
                '<untrusted_web_content origin="https://docs.example.com">'
            )
            assert res.llm_output.endswith("</untrusted_web_content>")
            assert "browser_find" in res.llm_output
            assert "END_MARKER" in res.llm_output
            # Inner content bounded by 24 KB + hint/wrapper overhead
            assert len(res.llm_output.encode("utf-8")) < BROWSER_SNAPSHOT_LLM_MAX_BYTES + 1024

            # DB output preserves full 40 KB (up to 64 KB)
            assert len(res.db_output.encode("utf-8")) > 35 * 1024
            assert len(res.db_output.encode("utf-8")) <= DB_OUTPUT_MAX_BYTES

            # Browser metadata extracted and redacted
            assert res.browser_meta is not None
            assert res.browser_meta.redacted_url is not None
            assert "secret123" not in res.browser_meta.redacted_url
            assert "docs.example.com/guide" in res.browser_meta.redacted_url
            assert res.browser_meta.page_title == "Example Guide"
            assert res.browser_meta.action_label == "Reading docs.example.com…"
        finally:
            await db.close()

    async def test_lease_contention_returns_structured_browser_busy_error(
        self, tmp_path: Path
    ) -> None:
        db = await _open_db(tmp_path)
        try:
            fake_mcp = FakeMcpClientManager()
            lease = BrowserLeaseManager()
            lease.acquire("task:bg_existing")

            runner = LocalToolRunner(
                db=db,
                config=ToolsConfig(),
                mcp_client=fake_mcp,
                browser_lease=lease,
                browser_config=BrowserConfig(),
            )

            res = await runner.execute("browser_snapshot", {}, lease_owner="turn:t2")
            assert not res.ok
            payload = json.loads(res.llm_output)
            assert payload["error"] == "browser_busy"
            assert payload["active_owner"] == "task:bg_existing"
            # MCP server was never even started because lease failed first
            assert fake_mcp.start_count(PLAYWRIGHT_SERVER_NAME) == 0
        finally:
            await db.close()


class TestInLoopSnapshotPruning:
    def test_prunes_older_snapshots_retaining_only_latest_two_verbatim(self) -> None:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "check pages"},
        ]
        for i in range(1, 5):
            call_id = f"call_{i}"
            messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": "browser_snapshot", "arguments": "{}"},
                        }
                    ],
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": (
                        f'<untrusted_web_content origin="https://site{i}.example.com">\n'
                        f"- Page URL: https://site{i}.example.com/page{i}\n"
                        + ("x" * 2048)
                        + "\n</untrusted_web_content>"
                    ),
                }
            )

        pruned = prune_stale_browser_snapshots(messages, keep_latest=2)
        assert pruned == 2

        tool_msgs = [m["content"] for m in messages if m["role"] == "tool"]
        assert len(tool_msgs) == 4
        # First two compacted to 1-line stubs
        assert tool_msgs[0].startswith(
            "[Earlier snapshot of https://site1.example.com/page1 omitted"
        )
        assert "\n" not in tool_msgs[0]
        assert tool_msgs[1].startswith(
            "[Earlier snapshot of https://site2.example.com/page2 omitted"
        )
        assert "\n" not in tool_msgs[1]
        # Latest two kept verbatim
        assert "site3.example.com/page3" in tool_msgs[2]
        assert "<untrusted_web_content" in tool_msgs[2]
        assert "site4.example.com/page4" in tool_msgs[3]
        assert "<untrusted_web_content" in tool_msgs[3]
