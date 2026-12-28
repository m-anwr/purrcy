"""Web Push delivery: VAPID lifecycle, Push Subscriptions, and Notification fan-out (ADR-0014).

Notifications are fire-and-forget wake-up hints pointing at Timeline/snapshot state;
there is no durable event log. Missed state is recovered via Timeline ``after_seq``
and ``session.snapshot``. Delivery skips Paired Devices with a visible WebSocket
(Presence), honors Quiet Hours and an hourly rate cap, and prunes subscriptions on
push-service 404/410 without touching the Paired Device record.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import ipaddress
import json
import logging
import socket
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import urlparse
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid  # pyright: ignore[reportMissingTypeStubs]
from pywebpush import (  # pyright: ignore[reportMissingTypeStubs]
    WebPushException,
    webpush_async,
)

from purrcy.config import PushConfig
from purrcy.contracts import (
    Notification,
    NotificationDeliverEvent,
    PendingApprovalSnapshot,
    PushSettingsResponse,
    PushSettingsUpdateRequest,
    PushVapidKeyResponse,
    ReminderAlertMode,
    ReminderRecord,
    TimelineMessageItem,
)
from purrcy.db import Database
from purrcy.timestamps import local_now

if TYPE_CHECKING:
    from purrcy.deps import SecretStore
    from purrcy.traces import StructuredTraceLogger
    from purrcy.ws import ConnectionManager

logger = logging.getLogger(__name__)

VAPID_SECRET_KEY = "push:vapid_private_key"
_HOST_ID_SETTINGS_KEY = "push_host_id"
_SETTINGS_KEY = "push_settings"

DEDUPE_WINDOW_SECONDS = 600.0
RATE_WINDOW_SECONDS = 3600.0
SEND_TIMEOUT_SECONDS = 10.0
MAX_BODY_CHARS = 140
PRIVATE_BODY = "Purrcy has something for you."
NATIVE_NOTIFICATIONS_CAPABILITY = "native_notifications"


class PushEndpointError(ValueError):
    """Raised when a client-supplied push endpoint fails the SSRF guard."""


class PushSubscriptionMissingError(RuntimeError):
    """Raised when a test push is requested for a device without a Push Subscription."""


@dataclass(frozen=True, slots=True)
class PushSendResult:
    status_code: int | None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status_code is not None and 200 <= self.status_code < 300


class NotificationTransport(Protocol):
    """Transport seam hiding the Web Push adapter from delivery policy."""

    async def send(
        self,
        *,
        endpoint: str,
        p256dh: str,
        auth: str,
        payload: str,
        ttl_seconds: int,
        urgency: str,
    ) -> PushSendResult: ...


class WebPushTransport:
    """Production adapter sending aes128gcm payloads via pywebpush's async path."""

    def __init__(self, vapid_private_pem: str, subject: str) -> None:
        # pywebpush's string path expects raw base64 DER, not PEM; pass a Vapid
        # instance instead (it accepts Vapid01 subclasses) and fail fast on bad keys.
        self._vapid: Any = cast(Any, Vapid).from_pem(vapid_private_pem.encode("ascii"))
        self._subject = subject

    async def send(
        self,
        *,
        endpoint: str,
        p256dh: str,
        auth: str,
        payload: str,
        ttl_seconds: int,
        urgency: str,
    ) -> PushSendResult:
        # Always high: FCM/Chrome defer Urgency: normal messages while the device
        # is locked or dozing (observed: a timer push arrived only at unlock).
        # Volume is already bounded by Quiet Hours and the hourly cap.
        headers: dict[str, Any] = {"Urgency": "high"}
        subscription_info: dict[str, Any] = {
            "endpoint": endpoint,
            "keys": {"p256dh": p256dh, "auth": auth},
        }
        for attempt in range(2):
            try:
                response = await webpush_async(
                    subscription_info=subscription_info,
                    data=payload,
                    vapid_private_key=self._vapid,
                    vapid_claims={"sub": self._subject},
                    ttl=ttl_seconds,
                    headers=headers,
                    timeout=SEND_TIMEOUT_SECONDS,
                )
                status = getattr(response, "status", None)
                return PushSendResult(status_code=int(status) if isinstance(status, int) else 201)
            except WebPushException as exc:
                response = cast(Any, exc).response
                code: int | None = int(response.status_code) if response is not None else None
                if code is not None and 500 <= code < 600 and attempt == 0:
                    continue
                return PushSendResult(status_code=code, error=str(exc))
            except Exception as exc:
                return PushSendResult(status_code=None, error=str(exc))
        return PushSendResult(status_code=None, error="Web Push send failed")


class WebSocketNotificationTransport:
    """Delivers Notification frames over connected device_service WebSockets."""

    def __init__(self, ws_manager: ConnectionManager) -> None:
        self._ws_manager = ws_manager

    def eligible_device_ids(self, *, only_device_id: str | None = None) -> list[str]:
        if only_device_id is not None:
            sockets = self._ws_manager.device_service_sockets_for_device(
                only_device_id, capability=NATIVE_NOTIFICATIONS_CAPABILITY
            )
            return [only_device_id] if sockets else []
        seen: set[str] = set()
        result: list[str] = []
        for conn in self._ws_manager.list_device_service_sockets(
            capability=NATIVE_NOTIFICATIONS_CAPABILITY
        ):
            if conn.device_id not in seen:
                seen.add(conn.device_id)
                result.append(conn.device_id)
        return result

    async def send_to_device(self, device_id: str, notification: Notification) -> bool:
        frame = NotificationDeliverEvent(
            type="notification.deliver",
            notification=notification,
        ).model_dump(mode="json")
        return await self._ws_manager.send_to_device_service(
            device_id,
            frame,
            capability=NATIVE_NOTIFICATIONS_CAPABILITY,
        )


async def validate_push_endpoint(endpoint: str) -> None:
    """SSRF guard: https only, and every resolved address must be public."""
    parsed = urlparse(endpoint)
    if parsed.scheme != "https" or not parsed.hostname:
        raise PushEndpointError("Push endpoint must be an https URL.")
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(
            parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP
        )
    except OSError as exc:
        raise PushEndpointError(f"Push endpoint host does not resolve: {exc}") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise PushEndpointError("Push endpoint resolves to a non-public address.")


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _clip_body(text: str) -> str:
    """Caption-safe one-line plain text: collapse whitespace, strip markdown noise, cap."""
    line = " ".join(text.split())
    for marker in ("```", "`", "**", "__", "#"):
        line = line.replace(marker, "")
    line = line.strip()
    if len(line) > MAX_BODY_CHARS:
        line = line[: MAX_BODY_CHARS - 1].rstrip() + "…"
    return line


def _parse_hh_mm(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


class PushService:
    """VAPID key lifecycle, subscription storage, and policy-gated Notification fan-out."""

    def __init__(
        self,
        *,
        db: Database,
        secret_store: SecretStore,
        ws_manager: ConnectionManager,
        config: PushConfig,
        transport: NotificationTransport | None = None,
        trace_logger: StructuredTraceLogger | None = None,
        validate_endpoint: Callable[[str], Awaitable[None]] = validate_push_endpoint,
        now_local: Callable[[], datetime] = local_now,
    ) -> None:
        self._db = db
        self._secret_store = secret_store
        self._ws_manager = ws_manager
        self._config = config
        self._transport = transport
        self._ws_transport = WebSocketNotificationTransport(ws_manager)
        self._trace_logger = trace_logger
        self._validate_endpoint = validate_endpoint
        self._now_local = now_local
        self._vapid_cache: PushVapidKeyResponse | None = None
        self._send_times: deque[float] = deque()
        self._dedupe: dict[str, float] = {}
        self._recent_failure_tasks: dict[str, float] = {}
        self._overflow_count = 0
        self._overflow_timer: asyncio.TimerHandle | None = None

    # --- VAPID key lifecycle ---

    async def ensure_vapid_keys(self) -> PushVapidKeyResponse:
        """Lazily generate and persist the VAPID keypair and stable host_id on first use."""
        if self._vapid_cache is not None:
            return self._vapid_cache
        pem = self._secret_store.get(VAPID_SECRET_KEY)
        vapid: Any
        if pem is None:
            vapid = Vapid()
            vapid.generate_keys()
            pem = str(vapid.private_pem().decode("ascii"))
            self._secret_store.set(VAPID_SECRET_KEY, pem)
        else:
            vapid = cast(Any, Vapid).from_pem(pem.encode("ascii"))
        public_raw = bytes(
            vapid.public_key.public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )
        public_key = base64.urlsafe_b64encode(public_raw).decode("ascii").rstrip("=")
        host_id = await self._get_or_create_host_id()
        self._vapid_cache = PushVapidKeyResponse(public_key=public_key, host_id=host_id)
        return self._vapid_cache

    async def _get_or_create_host_id(self) -> str:
        cursor = await self._db.connection.execute(
            "SELECT value_json FROM settings WHERE key = ?", (_HOST_ID_SETTINGS_KEY,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is not None:
            try:
                parsed = json.loads(str(row["value_json"]))
                if isinstance(parsed, str) and parsed:
                    return parsed
            except json.JSONDecodeError:
                pass
        host_id = f"host_{uuid4().hex[:16]}"
        await self._db.connection.execute(
            """
            INSERT INTO settings (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (_HOST_ID_SETTINGS_KEY, json.dumps(host_id), _utc_now_iso()),
        )
        await self._db.connection.commit()
        return host_id

    async def reset_keys(self) -> int:
        """Explicit destructive rotation: new keys invalidate every Push Subscription."""
        self._secret_store.delete(VAPID_SECRET_KEY)
        self._vapid_cache = None
        await self._db.connection.execute(
            "DELETE FROM settings WHERE key = ?", (_HOST_ID_SETTINGS_KEY,)
        )
        cursor = await self._db.connection.execute("DELETE FROM push_subscriptions")
        deleted = cursor.rowcount or 0
        await cursor.close()
        await self._db.connection.commit()
        return deleted

    # --- Subscriptions ---

    async def upsert_subscription(
        self,
        *,
        device_id: str,
        endpoint: str,
        p256dh: str,
        auth: str,
        user_agent: str,
    ) -> None:
        await self._validate_endpoint(endpoint)
        now = _utc_now_iso()
        # An endpoint belongs to one browser; re-pairing moves it to the new device.
        await self._db.connection.execute(
            "DELETE FROM push_subscriptions WHERE endpoint = ? AND device_id != ?",
            (endpoint, device_id),
        )
        await self._db.connection.execute(
            """
            INSERT INTO push_subscriptions (
                device_id, endpoint, p256dh, auth, user_agent, created_at, last_seen_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(device_id) DO UPDATE SET
                endpoint = excluded.endpoint,
                p256dh = excluded.p256dh,
                auth = excluded.auth,
                user_agent = excluded.user_agent,
                last_seen_at = excluded.last_seen_at
            """,
            (device_id, endpoint, p256dh, auth, user_agent, now, now),
        )
        await self._db.connection.commit()

    async def delete_subscription(self, device_id: str) -> bool:
        cursor = await self._db.connection.execute(
            "DELETE FROM push_subscriptions WHERE device_id = ?", (device_id,)
        )
        deleted = (cursor.rowcount or 0) > 0
        await cursor.close()
        await self._db.connection.commit()
        return deleted

    async def has_subscription(self, device_id: str) -> bool:
        cursor = await self._db.connection.execute(
            "SELECT 1 FROM push_subscriptions WHERE device_id = ?", (device_id,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        return row is not None

    # --- Host Settings ---

    async def get_settings(self) -> PushSettingsResponse:
        cursor = await self._db.connection.execute(
            "SELECT value_json, updated_at FROM settings WHERE key = ?", (_SETTINGS_KEY,)
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return PushSettingsResponse()
        try:
            parsed = json.loads(str(row["value_json"]))
            settings = PushSettingsResponse.model_validate(parsed)
        except (json.JSONDecodeError, ValueError):
            return PushSettingsResponse()
        return settings.model_copy(update={"updated_at": str(row["updated_at"])})

    async def update_settings(self, request: PushSettingsUpdateRequest) -> PushSettingsResponse:
        now = _utc_now_iso()
        payload = request.model_dump()
        await self._db.connection.execute(
            """
            INSERT INTO settings (key, value_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (_SETTINGS_KEY, json.dumps(payload, sort_keys=True), now),
        )
        await self._db.connection.commit()
        return PushSettingsResponse(**payload, updated_at=now)

    # --- Delivery policy ---

    def _in_quiet_hours(self, settings: PushSettingsResponse) -> bool:
        start = _parse_hh_mm(settings.quiet_hours_start)
        end = _parse_hh_mm(settings.quiet_hours_end)
        if start == end:
            return False
        now = self._now_local()
        minutes = now.hour * 60 + now.minute
        if start < end:
            return start <= minutes < end
        return minutes >= start or minutes < end

    def _prune_rate_window(self) -> None:
        cutoff = time.monotonic() - RATE_WINDOW_SECONDS
        while self._send_times and self._send_times[0] < cutoff:
            self._send_times.popleft()

    async def deliver(
        self,
        notification: Notification,
        *,
        only_device_id: str | None = None,
        bypass_limits: bool = False,
    ) -> int:
        """Fan out one Notification; returns the number of successful sends.

        ``only_device_id`` targets a single device and skips Presence suppression
        (used by the test button). ``bypass_limits`` skips Quiet Hours, dedupe, and
        the hourly cap. Delivery never raises: push failures must not break a Turn.
        """
        if not self._config.enabled:
            return 0
        try:
            return await self._deliver_inner(
                notification, only_device_id=only_device_id, bypass_limits=bypass_limits
            )
        except Exception:
            logger.exception("Web Push delivery failed for %s", notification.dedupe_key)
            return 0

    async def _filter_active_device_ids(self, device_ids: list[str]) -> list[str]:
        if not device_ids:
            return []
        placeholders = ",".join("?" for _ in device_ids)
        cursor = await self._db.connection.execute(
            "SELECT device_id FROM paired_devices "
            f"WHERE revoked_at IS NULL AND device_id IN ({placeholders})",
            tuple(device_ids),
        )
        active = {str(row["device_id"]) for row in await cursor.fetchall()}
        await cursor.close()
        return [device_id for device_id in device_ids if device_id in active]

    async def _deliver_inner(
        self,
        notification: Notification,
        *,
        only_device_id: str | None,
        bypass_limits: bool,
    ) -> int:
        sql = """
            SELECT s.device_id, s.endpoint, s.p256dh, s.auth
            FROM push_subscriptions s
            JOIN paired_devices d ON d.device_id = s.device_id
            WHERE d.revoked_at IS NULL
        """
        params: tuple[Any, ...] = ()
        if only_device_id is not None:
            sql += " AND s.device_id = ?"
            params = (only_device_id,)
        cursor = await self._db.connection.execute(sql, params)
        rows = list(await cursor.fetchall())
        await cursor.close()

        ws_candidates = self._ws_transport.eligible_device_ids(only_device_id=only_device_id)
        ws_device_ids = await self._filter_active_device_ids(ws_candidates)

        if not rows and not ws_device_ids:
            return 0

        if only_device_id is None:
            visible = self._ws_manager.visible_device_ids()
            rows = [row for row in rows if str(row["device_id"]) not in visible]
            # Alarm Reminders must still reach Android device_service sockets to ring
            # even if the user left the Purrcy WebView visible/open.
            if notification.alert_mode != "alarm":
                ws_device_ids = [
                    device_id for device_id in ws_device_ids if device_id not in visible
                ]
            if not rows and not ws_device_ids:
                return 0

        if not bypass_limits:
            now_mono = time.monotonic()
            last = self._dedupe.get(notification.dedupe_key)
            if last is not None and now_mono - last < DEDUPE_WINDOW_SECONDS:
                return 0
            settings = await self.get_settings()
            if notification.urgency != "urgent" and self._in_quiet_hours(settings):
                return 0
            self._prune_rate_window()
            bypass_rate_cap = notification.source == "reminder" and notification.urgency == "urgent"
            if not bypass_rate_cap and len(self._send_times) >= settings.rate_limit_per_hour:
                self._note_overflow()
                return 0
            self._dedupe[notification.dedupe_key] = now_mono
            if not bypass_rate_cap:
                self._send_times.append(now_mono)

        sent = 0
        ws_sent = 0
        delivered_device_ids: set[str] = set()
        statuses: list[int | None] = []

        for device_id in ws_device_ids:
            if await self._ws_transport.send_to_device(device_id, notification):
                sent += 1
                ws_sent += 1
                delivered_device_ids.add(device_id)

        web_push_rows = [
            row for row in rows if str(row["device_id"]) not in delivered_device_ids
        ]
        if web_push_rows:
            payload = notification.model_dump_json()
            transport = self._transport
            if transport is None:
                pem = self._secret_store.get(VAPID_SECRET_KEY)
                if pem is not None:
                    # Never cache: reset_keys() must take effect on the next delivery.
                    transport = WebPushTransport(pem, self._config.subject)
            if transport is not None:
                for row in web_push_rows:
                    result = await transport.send(
                        endpoint=str(row["endpoint"]),
                        p256dh=str(row["p256dh"]),
                        auth=str(row["auth"]),
                        payload=payload,
                        ttl_seconds=notification.ttl_seconds,
                        urgency=notification.urgency,
                    )
                    statuses.append(result.status_code)
                    if result.ok:
                        sent += 1
                        delivered_device_ids.add(str(row["device_id"]))
                        await self._db.connection.execute(
                            "UPDATE push_subscriptions SET last_seen_at = ? WHERE device_id = ?",
                            (_utc_now_iso(), str(row["device_id"])),
                        )
                    elif result.status_code in (404, 410):
                        # Expired/revoked at the push service: prune only the subscription.
                        await self._db.connection.execute(
                            "DELETE FROM push_subscriptions WHERE device_id = ?",
                            (str(row["device_id"]),),
                        )
                    else:
                        logger.warning(
                            "Web Push send failed (status=%s): %s",
                            result.status_code,
                            result.error,
                        )
                await self._db.connection.commit()

        target_device_ids = {str(row["device_id"]) for row in rows} | set(ws_device_ids)
        if self._trace_logger is not None:
            self._trace_logger.emit(
                "push.delivered",
                source=notification.source,
                dedupe_key=notification.dedupe_key,
                targets=len(target_device_ids),
                sent=sent,
                ws_sent=ws_sent,
                statuses=statuses,
            )
        return sent

    def _note_overflow(self) -> None:
        self._overflow_count += 1
        if self._overflow_timer is not None:
            return
        delay = 1.0
        if self._send_times:
            delay = max(1.0, RATE_WINDOW_SECONDS - (time.monotonic() - self._send_times[0]))
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._overflow_timer = loop.call_later(delay, self._spawn_overflow_flush)

    def _spawn_overflow_flush(self) -> None:
        self._overflow_timer = None
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self.flush_overflow())

    @property
    def overflow_count(self) -> int:
        """Notifications collapsed into the pending overflow summary."""
        return self._overflow_count

    async def flush_overflow(self) -> None:
        """Send one collapsed summary for notifications suppressed by the hourly cap."""
        count = self._overflow_count
        self._overflow_count = 0
        if count == 0:
            return
        settings = await self.get_settings()
        if self._in_quiet_hours(settings):
            return
        keys = await self.ensure_vapid_keys()
        notification = Notification(
            source="turn",
            title="Purrcy",
            body=f"{count} more updates waiting in your Timeline.",
            ref=None,
            host_id=keys.host_id,
            tag="overflow",
            urgency="normal",
            ttl_seconds=86400,
            dedupe_key=f"overflow:{uuid4().hex[:12]}",
            created_at=_utc_now_iso(),
        )
        await self.deliver(notification, bypass_limits=True)

    def shutdown(self) -> None:
        if self._overflow_timer is not None:
            self._overflow_timer.cancel()
            self._overflow_timer = None

    # --- Trigger helpers (never raise into Turn/Approval/Task code paths) ---

    async def _build(
        self,
        *,
        source: str,
        title: str,
        body: str,
        ref: str | None,
        tag: str,
        urgency: str,
        ttl_seconds: int,
        dedupe_key: str,
        alert_mode: ReminderAlertMode = "notification",
    ) -> Notification | None:
        try:
            keys = await self.ensure_vapid_keys()
            settings = await self.get_settings()
        except Exception:
            logger.exception("Web Push unavailable; skipping Notification")
            return None
        private_body = (
            "You have a reminder from Purrcy." if source == "reminder" else PRIVATE_BODY
        )
        effective_body = body if settings.detail == "full" else private_body
        return Notification.model_validate(
            {
                "source": source,
                "title": title,
                "body": _clip_body(effective_body) or PRIVATE_BODY,
                "ref": ref,
                "host_id": keys.host_id,
                "tag": tag,
                "urgency": urgency,
                "alert_mode": alert_mode,
                "ttl_seconds": ttl_seconds,
                "dedupe_key": dedupe_key,
                "created_at": _utc_now_iso(),
            }
        )

    async def notify_approval_opened(self, snapshot: PendingApprovalSnapshot) -> None:
        notification = await self._build(
            source="approval",
            title="Purrcy needs your approval",
            body=snapshot.action_summary,
            ref=snapshot.approval_id,
            tag=f"approval:{snapshot.approval_id}",
            urgency="urgent",
            ttl_seconds=300 if snapshot.source == "turn" else 86400,
            dedupe_key=f"approval:{snapshot.approval_id}",
        )
        if notification is not None:
            await self.deliver(notification)

    async def notify_turn_message(
        self,
        item: TimelineMessageItem,
        *,
        reactive_task_ids: Sequence[str] = (),
    ) -> None:
        if reactive_task_ids:
            now_mono = time.monotonic()
            if all(
                task_id in self._recent_failure_tasks
                and now_mono - self._recent_failure_tasks[task_id] < DEDUPE_WINDOW_SECONDS
                for task_id in reactive_task_ids
            ):
                # Every drained task already sent its own urgent failure push.
                return
        elif self._ws_manager.connected_ui_device_ids():
            # Interactive Turn: only push when no UI Paired Device is connected at all.
            return
        body = item.caption or item.content
        notification = await self._build(
            source="turn",
            title="Purrcy",
            body=body,
            ref=str(item.seq),
            tag=f"turn:{item.seq}",
            urgency="normal",
            ttl_seconds=86400,
            dedupe_key=f"turn:{item.seq}",
        )
        if notification is not None:
            await self.deliver(notification)

    async def notify_routine_report(self, item: TimelineMessageItem, urgent: bool) -> None:
        notification = await self._build(
            source="routine",
            title="Purrcy",
            body=item.caption or item.content,
            ref=str(item.seq),
            tag=f"routine:{item.seq}",
            urgency="urgent" if urgent else "normal",
            ttl_seconds=86400,
            dedupe_key=f"routine:{item.seq}",
        )
        if notification is not None:
            await self.deliver(notification)

    async def notify_routine_failure(self, routine_id: str, name: str) -> None:
        notification = await self._build(
            source="routine",
            title="Routine needs attention",
            body=f"{name} could not finish three checks in a row. Check Routines in Settings.",
            ref=None,
            tag=f"routine-failure:{routine_id}",
            urgency="urgent",
            ttl_seconds=86400,
            dedupe_key=f"routine-failure:{routine_id}",
        )
        if notification is not None:
            await self.deliver(notification)

    async def notify_task_failed(
        self,
        *,
        task_id: str,
        title: str,
        status: str,
        error_message: str | None,
    ) -> None:
        self._recent_failure_tasks[task_id] = time.monotonic()
        outcome = "timed out" if status == "timed_out" else "failed"
        body = f"{title} {outcome}"
        if error_message:
            body = f"{body}: {error_message}"
        notification = await self._build(
            source="task_failure",
            title="Background task needs attention",
            body=body,
            ref=task_id,
            tag=f"task:{task_id}",
            urgency="urgent",
            ttl_seconds=86400,
            dedupe_key=f"task:{task_id}",
        )
        if notification is not None:
            await self.deliver(notification)

    async def notify_reminder_due(self, reminder: ReminderRecord) -> None:
        is_alarm = reminder.alert_mode == "alarm"
        dedupe_suffix = (
            f":{reminder.escalation_count}" if is_alarm and reminder.escalation_count > 0 else ""
        )
        notification = await self._build(
            source="reminder",
            title="Alarm" if is_alarm else "Reminder",
            body=reminder.title,
            ref=reminder.id,
            tag=f"reminder:{reminder.id}",
            urgency="urgent" if is_alarm else reminder.priority,
            alert_mode=reminder.alert_mode,
            ttl_seconds=86400,
            dedupe_key=f"reminder:{reminder.id}:{reminder.effective_at or ''}{dedupe_suffix}",
        )
        if notification is not None:
            await self.deliver(notification)

    async def send_test(self, device_id: str) -> Notification:
        has_ws = bool(self._ws_transport.eligible_device_ids(only_device_id=device_id))
        if not has_ws and not await self.has_subscription(device_id):
            raise PushSubscriptionMissingError("This device has no Push Subscription.")
        notification = await self._build(
            source="test",
            title="Purrcy",
            body="Push notifications are working.",
            ref=None,
            tag="test",
            urgency="normal",
            ttl_seconds=60,
            dedupe_key=f"test:{uuid4().hex[:12]}",
        )
        if notification is None:
            raise PushSubscriptionMissingError("Web Push is unavailable on this Host Node.")
        await self.deliver(notification, only_device_id=device_id, bypass_limits=True)
        return notification
