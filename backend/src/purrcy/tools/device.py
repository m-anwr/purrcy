"""DeviceToolsAdapter: Android Device Tools and Captured Notifications."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, cast

from purrcy.captured_notifications import (
    CAPTURED_NOTIFICATION_DEFAULT_LIMIT,
    CapturedNotificationRecord,
    CapturedNotificationStore,
    format_captured_notifications,
    wrap_untrusted_external_content,
)
from purrcy.device_tools import DeviceToolDispatcher
from purrcy.quarantined_reader import (
    QuarantinedInputItem,
    QuarantinedReadResult,
    format_quarantined_result,
)
from purrcy.tools.registry import ToolCallContext, package_tool_output, quarantine_routine_items
from purrcy.tools.schemas import (
    ANDROID_READ_CALENDAR_TOOL_NAME,
    ANDROID_READ_SMS_TOOL_NAME,
    ANDROID_REPLY_NOTIFICATION_MAX_CHARS,
    ANDROID_REPLY_NOTIFICATION_TOOL_NAME,
    CAPTURED_NOTIFICATION_TOOL_NAMES,
    DEVICE_TOOL_NAMES,
    WEB_FETCH_MAX_LLM_BYTES,
    ToolExecutionResult,
    truncate_head_tail,
)

_SMS_VERIFIED_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "message_id",
        "thread_id",
        "address",
        "sender",
        "contact_name",
        "date",
        "date_ms",
        "timestamp",
        "received_at",
        "type",
        "read",
        "direction",
    }
)


class DeviceToolsAdapter:
    """Deep tool-family module for Android Device Tools and Captured Notifications."""

    def __init__(
        self,
        *,
        captured_notifications: CapturedNotificationStore | None,
        device_tool_dispatcher: DeviceToolDispatcher | None,
        refresh_android_paired_status: Callable[[], Awaitable[bool]],
        is_captured_notifications_enabled: Callable[[], bool],
        is_device_tools_enabled: Callable[[], bool],
    ) -> None:
        self._captured_notifications = captured_notifications
        self._device_tool_dispatcher = device_tool_dispatcher
        self._refresh_android_paired_status = refresh_android_paired_status
        self._is_captured_notifications_enabled = is_captured_notifications_enabled
        self._is_device_tools_enabled = is_device_tools_enabled

    def can_handle(self, tool_name: str) -> bool:
        return tool_name in CAPTURED_NOTIFICATION_TOOL_NAMES or tool_name in DEVICE_TOOL_NAMES

    async def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        if tool_name in CAPTURED_NOTIFICATION_TOOL_NAMES:
            return await self._execute_captured_notification_tool(tool_name, args, ctx)
        return await self._execute_device_tool(tool_name, args, ctx)

    @staticmethod
    def notification_reply_key(args: dict[str, Any]) -> tuple[str, str]:
        raw_id = args.get("notification_id")
        raw_text = args.get("reply_text")
        notif_id = raw_id.strip() if isinstance(raw_id, str) else ""
        reply_text = raw_text.strip() if isinstance(raw_text, str) else ""
        return notif_id, reply_text

    async def resolve_reply_notification(
        self, args: dict[str, Any]
    ) -> tuple[CapturedNotificationRecord | None, str, str | None]:
        """Validate reply args and resolve the Host-owned Captured Notification row."""
        notif_id, reply_text = self.notification_reply_key(args)
        if not notif_id:
            return (
                None,
                "",
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "invalid_arguments",
                        "error": "Missing required 'notification_id' argument.",
                    },
                    sort_keys=True,
                ),
            )
        if not reply_text:
            return (
                None,
                "",
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "invalid_arguments",
                        "error": "Missing required 'reply_text' argument.",
                    },
                    sort_keys=True,
                ),
            )
        if len(reply_text) > ANDROID_REPLY_NOTIFICATION_MAX_CHARS:
            return (
                None,
                "",
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "invalid_arguments",
                        "error": (
                            f"reply_text must be at most {ANDROID_REPLY_NOTIFICATION_MAX_CHARS} "
                            "characters."
                        ),
                    },
                    sort_keys=True,
                ),
            )
        if self._captured_notifications is None:
            return (
                None,
                "",
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "store_unavailable",
                        "error": "Captured Notifications store is unavailable.",
                    },
                    sort_keys=True,
                ),
            )
        record = await self._captured_notifications.get_by_id(notif_id)
        if record is None:
            return (
                None,
                "",
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "notification_not_found",
                        "error": (
                            f"Captured Notification '{notif_id}' was not found or has expired."
                        ),
                    },
                    sort_keys=True,
                ),
            )
        if not record.can_reply:
            return (
                None,
                "",
                json.dumps(
                    {
                        "ok": False,
                        "error_code": "not_replyable",
                        "error": (
                            f"Captured Notification '{notif_id}' does not support "
                            "inline quick reply."
                        ),
                    },
                    sort_keys=True,
                ),
            )
        return record, reply_text, None

    async def _execute_captured_notification_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        await self._refresh_android_paired_status()
        if not self._is_captured_notifications_enabled() or self._captured_notifications is None:
            return package_tool_output(
                "Error: Captured notification tools require at least one paired Android device.",
                ok=False,
                exit_code=None,
                started=ctx.started,
            )

        app_filter = str(args.get("app") or "").strip() or None
        package_filter = str(args.get("package_name") or "").strip() or None
        device_filter = str(args.get("device_id") or "").strip() or None
        since = str(args.get("since") or "").strip() or None
        until = str(args.get("until") or "").strip() or None
        raw_limit = args.get("limit")
        if raw_limit is None:
            limit = CAPTURED_NOTIFICATION_DEFAULT_LIMIT
        else:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                limit = CAPTURED_NOTIFICATION_DEFAULT_LIMIT

        try:
            if tool_name == "captured_notifications_list":
                records = await self._captured_notifications.list_notifications(
                    app=app_filter,
                    package_name=package_filter,
                    device_id=device_filter,
                    since=since,
                    until=until,
                    limit=limit,
                )
            else:
                query = str(args.get("query") or "").strip()
                if not query:
                    return package_tool_output(
                        "Error: 'query' must be a non-empty string.",
                        ok=False,
                        exit_code=None,
                        started=ctx.started,
                    )
                records = await self._captured_notifications.search_notifications(
                    query=query,
                    app=app_filter,
                    package_name=package_filter,
                    device_id=device_filter,
                    since=since,
                    until=until,
                    limit=limit,
                )
        except ValueError as exc:
            return package_tool_output(
                f"Error: Invalid timestamp filter: {exc}",
                ok=False,
                exit_code=None,
                started=ctx.started,
            )

        if not records:
            return package_tool_output(
                "No captured notifications matched.",
                ok=True,
                exit_code=None,
                started=ctx.started,
            )

        formatted = format_captured_notifications(records)
        bounded_body, truncated = truncate_head_tail(formatted, WEB_FETCH_MAX_LLM_BYTES)
        wrapped = wrap_untrusted_external_content(
            bounded_body, source="android_captured_notifications"
        )
        if ctx.quarantined_reader is not None:
            q_items = [
                QuarantinedInputItem(
                    item_index=idx,
                    source=tool_name,
                    verified_metadata={
                        "notification_id": rec.id,
                        "app_label": rec.app_label,
                        "package_name": rec.package_name,
                        "title": rec.title,
                        "posted_at": rec.posted_at,
                        "can_reply": rec.can_reply,
                    },
                    raw_text=f"{rec.title}\n{rec.text}".strip() if rec.title else rec.text,
                )
                for idx, rec in enumerate(records)
            ]
            _, digest_text = await quarantine_routine_items(
                ctx.quarantined_reader,
                q_items,
                active_llm_role=ctx.active_llm_role,
                browser_context=ctx.browser_context,
            )
            duration_ms = int((time.monotonic() - ctx.started) * 1000)
            return ToolExecutionResult(
                ok=True,
                llm_output=digest_text,
                db_output=digest_text,
                truncated=False,
                exit_code=None,
                duration_ms=duration_ms,
            )
        if ctx.browser_context is not None:
            ctx.browser_context.mark_untrusted_content_tainted()
        duration_ms = int((time.monotonic() - ctx.started) * 1000)
        return ToolExecutionResult(
            ok=True,
            llm_output=wrapped,
            db_output=wrapped,
            truncated=truncated,
            exit_code=None,
            duration_ms=duration_ms,
        )

    async def _execute_reply_notification(
        self,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        if ctx.prepared is not None and ctx.prepared.prepare_error is not None:
            return package_tool_output(
                ctx.prepared.prepare_error,
                ok=False,
                exit_code=1,
                started=ctx.started,
            )

        if ctx.prepared is not None and ctx.prepared.notification_reply is not None:
            record, reply_text = ctx.prepared.notification_reply
        else:
            record, reply_text, err_payload = await self.resolve_reply_notification(args)
            if err_payload is not None or record is None:
                return package_tool_output(
                    err_payload or '{"error": "Unable to resolve notification.", "ok": false}',
                    ok=False,
                    exit_code=1,
                    started=ctx.started,
                )
        assert self._device_tool_dispatcher is not None
        outcome = await self._device_tool_dispatcher.dispatch(
            ANDROID_REPLY_NOTIFICATION_TOOL_NAME,
            {
                "notification_key": record.notification_key,
                "expected_package_name": record.package_name,
                "reply_text": reply_text,
            },
            device_id=record.device_id,
        )
        return package_tool_output(
            outcome.to_tool_output(),
            ok=outcome.ok,
            exit_code=0 if outcome.ok else 1,
            started=ctx.started,
            device_id=outcome.device_id or record.device_id,
        )

    async def _execute_device_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        ctx: ToolCallContext,
    ) -> ToolExecutionResult:
        await self._refresh_android_paired_status()
        if not self._is_device_tools_enabled() or self._device_tool_dispatcher is None:
            return package_tool_output(
                "Error: Android Device Tools require a paired Android device.",
                ok=False,
                exit_code=None,
                started=ctx.started,
            )

        if tool_name == ANDROID_REPLY_NOTIFICATION_TOOL_NAME:
            return await self._execute_reply_notification(args, ctx)

        raw_device_id = args.get("device_id")
        raw_device_name = args.get("device_name")
        target_device_id = (
            raw_device_id.strip()
            if isinstance(raw_device_id, str) and raw_device_id.strip()
            else None
        )
        target_device_name = (
            raw_device_name.strip()
            if isinstance(raw_device_name, str) and raw_device_name.strip()
            else None
        )
        tool_args = {k: v for k, v in args.items() if k not in ("device_id", "device_name")}

        outcome = await self._device_tool_dispatcher.dispatch(
            tool_name,
            tool_args,
            device_id=target_device_id,
            device_name=target_device_name,
        )
        rendered = outcome.to_tool_output()
        if outcome.ok and tool_name == ANDROID_READ_SMS_TOOL_NAME:
            if ctx.quarantined_reader is not None:
                raw_messages: Any = (outcome.result or {}).get("messages")
                if not isinstance(raw_messages, list) or not all(
                    isinstance(m, dict) for m in cast(list[Any], raw_messages)
                ):
                    if ctx.browser_context is not None:
                        ctx.browser_context.mark_untrusted_content_tainted()
                    rendered = format_quarantined_result(
                        QuarantinedReadResult(
                            items=[],
                            injection_suspected=False,
                            failed=True,
                            error="android_read_sms returned an unexpected payload shape.",
                        )
                    )
                elif len(cast(list[Any], raw_messages)) > 0:
                    sms_dicts = cast(list[dict[str, Any]], raw_messages)
                    q_items = [
                        QuarantinedInputItem(
                            item_index=idx,
                            source=ANDROID_READ_SMS_TOOL_NAME,
                            verified_metadata={
                                k: v for k, v in msg.items() if k in _SMS_VERIFIED_METADATA_KEYS
                            },
                            raw_text=str(msg.get("body") or msg.get("text") or ""),
                        )
                        for idx, msg in enumerate(sms_dicts)
                    ]
                    _, rendered = await quarantine_routine_items(
                        ctx.quarantined_reader,
                        q_items,
                        active_llm_role=ctx.active_llm_role,
                        browser_context=ctx.browser_context,
                    )
            else:
                if ctx.browser_context is not None:
                    ctx.browser_context.mark_web_tainted()
                rendered = wrap_untrusted_external_content(
                    rendered,
                    source="android_sms",
                )
        elif outcome.ok and tool_name == ANDROID_READ_CALENDAR_TOOL_NAME:
            free_busy_only = bool(tool_args.get("free_busy_only", False))
            raw_events: Any = (outcome.result or {}).get("events")
            event_dicts: list[dict[str, Any]] = (
                [
                    cast(dict[str, Any], ev)
                    for ev in cast(list[Any], raw_events)
                    if isinstance(ev, dict)
                ]
                if isinstance(raw_events, list)
                else []
            )
            has_external = not free_busy_only and any(
                bool(ev.get("is_external")) for ev in event_dicts
            )
            if has_external:
                if ctx.quarantined_reader is not None:
                    external_events: list[dict[str, Any]] = [
                        ev for ev in event_dicts if bool(ev.get("is_external"))
                    ]
                    self_events: list[dict[str, Any]] = [
                        ev for ev in event_dicts if not bool(ev.get("is_external"))
                    ]
                    q_items = [
                        QuarantinedInputItem(
                            item_index=idx,
                            source=ANDROID_READ_CALENDAR_TOOL_NAME,
                            verified_metadata={
                                k: ev[k]
                                for k in (
                                    "event_id",
                                    "id",
                                    "calendar_id",
                                    "start_ms",
                                    "end_ms",
                                    "start",
                                    "end",
                                    "all_day",
                                    "organizer",
                                    "is_external",
                                )
                                if k in ev
                            },
                            raw_text="\n".join(
                                str(ev[k])
                                for k in ("title", "location", "description")
                                if ev.get(k)
                            ),
                        )
                        for idx, ev in enumerate(external_events)
                    ]
                    q_result, digest_text = await quarantine_routine_items(
                        ctx.quarantined_reader,
                        q_items,
                        active_llm_role=ctx.active_llm_role,
                        browser_context=ctx.browser_context,
                    )
                    if not q_result.failed and self_events:
                        parsed_digest = json.loads(digest_text)
                        parsed_digest["self_organized_events"] = self_events
                        rendered = json.dumps(parsed_digest, indent=2, ensure_ascii=False)
                    else:
                        rendered = digest_text
                else:
                    if ctx.browser_context is not None:
                        ctx.browser_context.mark_web_tainted()
                    rendered = wrap_untrusted_external_content(
                        rendered,
                        source="android_calendar_external_invite",
                    )
        return package_tool_output(
            rendered,
            ok=outcome.ok,
            exit_code=0 if outcome.ok else 1,
            started=ctx.started,
            device_id=outcome.device_id,
        )
