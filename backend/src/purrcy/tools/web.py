"""WebTools: anonymous Web Search and Web Fetch with Quarantined Reader support."""

from __future__ import annotations

import json
import time
from typing import Any

from purrcy.quarantined_reader import QuarantinedInputItem
from purrcy.tools.registry import ToolCallContext, package_tool_output, quarantine_routine_items
from purrcy.tools.schemas import (
    DB_OUTPUT_MAX_BYTES,
    LLM_OUTPUT_MAX_BYTES,
    WEB_FETCH_MAX_LLM_BYTES,
    WEB_TOOL_NAMES,
    ToolExecutionResult,
    extract_url_origin,
    truncate_head_tail,
)
from purrcy.traces import sanitize_text
from purrcy.web_access import (
    WebAccess,
    WebStatus,
    sanitize_page_text,
    wrap_untrusted_content,
)


class WebTools:
    """Deep tool-family module for anonymous web_search and web_fetch."""

    def __init__(self, *, web_access: WebAccess | None) -> None:
        self._web_access = web_access

    @property
    def web_access(self) -> WebAccess | None:
        return self._web_access

    def can_handle(self, tool_name: str) -> bool:
        return tool_name in WEB_TOOL_NAMES

    async def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        if self._web_access is None:
            payload = json.dumps(
                {
                    "status": WebStatus.POLICY_DENIED.value,
                    "retryable": False,
                    "hint": "Web tools are disabled in config.toml.",
                },
                sort_keys=True,
            )
            return package_tool_output(payload, ok=False, exit_code=None, started=ctx.started)
        if tool_name == "web_search":
            return await self._web_search(args, ctx)
        return await self._web_fetch(args, ctx)

    async def _web_search(
        self,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        assert self._web_access is not None
        query = str(args.get("query", "")).strip()
        if not query:
            payload = json.dumps(
                {
                    "status": WebStatus.POLICY_DENIED.value,
                    "retryable": False,
                    "hint": "'query' is required.",
                },
                sort_keys=True,
            )
            return package_tool_output(payload, ok=False, exit_code=1, started=ctx.started)
        raw_max = args.get("max_results", 5)
        try:
            max_results = int(raw_max) if raw_max is not None else 5
        except (TypeError, ValueError):
            max_results = 5
        result, sources = await self._web_access.search(
            query, max_results, context=ctx.browser_context
        )
        duration_ms = int((time.monotonic() - ctx.started) * 1000)
        if result.status != WebStatus.OK:
            payload = json.dumps(
                {
                    "status": result.status.value,
                    "provider": result.provider,
                    "retryable": False,
                    "hint": result.hint,
                },
                sort_keys=True,
            )
            return package_tool_output(payload, ok=False, exit_code=1, started=ctx.started)
        if ctx.browser_context is not None:
            ctx.browser_context.register_web_sources(sources)
            ctx.browser_context.mark_web_tainted()
        lines: list[str] = []
        for idx, hit in enumerate(result.hits, start=1):
            title = sanitize_page_text(hit.title)
            snippet = sanitize_page_text(hit.snippet)
            lines.append(f"{idx}. {title}\n   {hit.url}\n   {snippet}")
        body = "\n".join(lines)
        llm_body, llm_truncated = truncate_head_tail(body, LLM_OUTPUT_MAX_BYTES)
        header = f"web_search provider={result.provider} status=ok"
        wrapped = wrap_untrusted_content(llm_body, origin="web_search", kind="web_search")
        db_body, db_truncated = truncate_head_tail(sanitize_text(body), DB_OUTPUT_MAX_BYTES)
        return ToolExecutionResult(
            ok=True,
            llm_output=f"{header}\n{wrapped}",
            db_output=f"{header}\n{db_body}",
            truncated=db_truncated or llm_truncated,
            exit_code=0,
            duration_ms=duration_ms,
        )

    async def _web_fetch(
        self,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        assert self._web_access is not None
        raw_url = str(args.get("url", "")).strip()
        if not raw_url:
            payload = json.dumps(
                {
                    "status": WebStatus.POLICY_DENIED.value,
                    "retryable": False,
                    "hint": "'url' is required.",
                },
                sort_keys=True,
            )
            return package_tool_output(payload, ok=False, exit_code=1, started=ctx.started)
        page = await self._web_access.fetch(
            raw_url, context=ctx.browser_context, on_stage=ctx.progress_callback
        )
        duration_ms = int((time.monotonic() - ctx.started) * 1000)
        if page.status != WebStatus.OK:
            payload = json.dumps(page.to_payload(), sort_keys=True)
            return ToolExecutionResult(
                ok=False,
                llm_output=payload,
                db_output=payload,
                truncated=False,
                exit_code=1,
                duration_ms=duration_ms,
            )
        cleaned_text = sanitize_text(sanitize_page_text(page.text))
        title = sanitize_page_text(page.title or "")
        body = f"{title}\n\n{cleaned_text}" if title else cleaned_text
        llm_body, llm_truncated = truncate_head_tail(body, WEB_FETCH_MAX_LLM_BYTES)
        safe_url = sanitize_page_text(page.final_url).replace("\n", "").replace("\r", "")
        origin = extract_url_origin(page.final_url)
        header = (
            f"web_fetch status=ok tier={page.tier} "
            f"cached={'true' if page.cached else 'false'} url={safe_url}"
        )
        wrapped = wrap_untrusted_content(llm_body, origin=origin, kind="web_fetch")
        truncation_hint = (
            "\n[Content truncated at 24 KB; fetch a more specific page for the missing detail.]"
            if llm_truncated
            else ""
        )
        db_output, db_truncated = truncate_head_tail(f"{header}\n{body}", DB_OUTPUT_MAX_BYTES)
        if ctx.quarantined_reader is not None:
            _, digest_text = await quarantine_routine_items(
                ctx.quarantined_reader,
                [
                    QuarantinedInputItem(
                        item_index=0,
                        source="web_fetch",
                        verified_metadata={
                            "url": safe_url,
                            "domain": origin,
                            "tier": page.tier,
                            "cached": page.cached,
                        },
                        raw_text=llm_body,
                    )
                ],
                active_llm_role=ctx.active_llm_role,
                browser_context=ctx.browser_context,
            )
            duration_ms = int((time.monotonic() - ctx.started) * 1000)
            return ToolExecutionResult(
                ok=True,
                llm_output=digest_text,
                db_output=digest_text,
                truncated=llm_truncated,
                exit_code=0,
                duration_ms=duration_ms,
            )
        if ctx.browser_context is not None:
            ctx.browser_context.mark_web_tainted()
        return ToolExecutionResult(
            ok=True,
            llm_output=f"{header}\n{wrapped}{truncation_hint}",
            db_output=db_output,
            truncated=db_truncated or llm_truncated,
            exit_code=0,
            duration_ms=duration_ms,
        )
