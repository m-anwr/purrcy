"""Opt-in live scorecard for the web fetch ladder and search provider.

Run manually with:
    uv run pytest -m live tests/test_web_live_corpus.py -s

Set WEB_CORPUS_JSON=1 to print machine-readable JSON for before/after comparison.
Live tests are skipped automatically in offline CI unless ``-m live`` is passed.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from purrcy.config import WebConfig, load_config_readonly
from purrcy.db import Database
from purrcy.mcp_client import (
    McpClientManager,
    build_web_renderer_server_config,
)
from purrcy.paths import resolve_paths
from purrcy.web_access import McpWebRenderer, WebAccess, WebStatus

CORPUS_PATH = Path(__file__).parent / "fixtures" / "web_corpus.json"
MIN_CONTENT_CHARS = 500
EXPECTED_BLOCKED_MAX_SECONDS = 15.0


def _load_corpus() -> dict[str, Any]:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


@pytest.mark.live
async def test_live_web_corpus_scorecard(tmp_path: Path) -> None:
    corpus = _load_corpus()
    paths = resolve_paths()
    cfg = load_config_readonly(paths.config_file)
    db = Database(tmp_path / "corpus.db")
    await db.open()
    rows: list[dict[str, Any]] = []
    bucket_results: dict[str, list[dict[str, Any]]] = {}
    mcp: McpClientManager | None = None
    renderer: McpWebRenderer | None = None
    if cfg.web.tier3_enabled:
        mcp = McpClientManager(browser_config=cfg.browser)
        renderer_cfg = build_web_renderer_server_config(paths, cfg, env=os.environ)
        if renderer_cfg is not None:
            mcp.register_server(renderer_cfg)
            renderer = McpWebRenderer(mcp)
    try:
        access = WebAccess(
            config=cfg.web if cfg.web.enabled else WebConfig(),
            browser_config=cfg.browser,
            db=db,
            renderer=renderer,
        )
        for bucket, urls in corpus["urls"].items():
            results: list[dict[str, Any]] = []
            for url in urls:
                started = time.monotonic()
                page = await access.fetch(url)
                elapsed = time.monotonic() - started
                row = {
                    "kind": "fetch",
                    "bucket": bucket,
                    "url": url,
                    "status": page.status.value,
                    "tier": page.tier,
                    "chars": len(page.text),
                    "seconds": round(elapsed, 2),
                    "needs_handoff": page.needs_handoff,
                }
                results.append(row)
                rows.append(row)
            bucket_results[bucket] = results

        for query in corpus["search_queries"]:
            started = time.monotonic()
            result, _sources = await access.search(query, 5)
            elapsed = time.monotonic() - started
            rows.append(
                {
                    "kind": "search",
                    "bucket": "search",
                    "url": query,
                    "status": result.status.value,
                    "tier": 0,
                    "chars": len(result.hits),
                    "seconds": round(elapsed, 2),
                    "needs_handoff": False,
                }
            )
    finally:
        if mcp is not None:
            await mcp.shutdown()
        await db.close()

    if os.environ.get("WEB_CORPUS_JSON") == "1":
        print(json.dumps({"rows": rows}, indent=2, sort_keys=True))
    else:
        print("\nkind   bucket            status             tier  chars  seconds")
        for row in rows:
            print(
                f"{row['kind']:6} {row['bucket']:17} {row['status']:18} "
                f"{row['tier']:>4}  {row['chars']:>5}  {row['seconds']:>6}"
            )

    # Pass bar (tuned against this corpus): easy/hard pages mostly yield real content.
    for bucket in ("easy", "hard"):
        results = bucket_results.get(bucket, [])
        if not results:
            continue
        ok = [
            r
            for r in results
            if r["status"] == WebStatus.OK.value and r["chars"] >= MIN_CONTENT_CHARS
        ]
        ratio = len(ok) / len(results)
        assert ratio >= 0.85, f"{bucket} pass rate {ratio:.0%} below 85%"

    blocked = bucket_results.get("expected_blocked", [])
    for row in blocked:
        assert row["seconds"] <= EXPECTED_BLOCKED_MAX_SECONDS, (
            f"expected-blocked URL took {row['seconds']}s: {row['url']}"
        )
        # Every attempt must end in an honest terminal status quickly—never timeout or busy.
        assert row["status"] not in (WebStatus.TIMEOUT.value, WebStatus.BUSY.value), (
            f"expected-blocked URL timed out or stayed busy: {row['url']}"
        )
        if "httpbin.org/status/" in row["url"]:
            assert row["status"] == WebStatus.BLOCKED.value, (
                f"HTTP error endpoint should map to blocked: {row['url']}"
            )
            if row["url"].endswith(("401", "403")):
                assert row["needs_handoff"] is True
        elif row["status"] == WebStatus.BLOCKED.value:
            assert row["needs_handoff"] is True

    search_rows = [r for r in rows if r["kind"] == "search"]
    if search_rows:
        ok_searches = [r for r in search_rows if r["status"] == WebStatus.OK.value]
        # Free `ddgs` metasearch is flaky against rapid sequential queries; record the rate
        # and require at least half to succeed.
        assert len(ok_searches) >= len(search_rows) // 2, (
            f"free search returned results for only {len(ok_searches)}/{len(search_rows)} queries"
        )
