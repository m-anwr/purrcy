"""Host Node RPC dispatcher for Android Device Tools over `device_service` WebSockets."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from purrcy.contracts import DeviceToolCallEvent, DeviceToolResultEvent
from purrcy.db import Database

if TYPE_CHECKING:
    from purrcy.ws import ConnectionManager

DEVICE_TOOL_CAPABILITY = "device_tools"
DEVICE_TOOL_TIMEOUT_SECONDS = 15.0


@dataclass(frozen=True, slots=True)
class DeviceToolDispatchResult:
    """Outcome of dispatching one Device Tool call to a Paired Device."""

    ok: bool
    device_id: str | None = None
    device_name: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    error_code: str | None = None
    available_devices: list[dict[str, str]] | None = None

    def to_tool_output(self) -> str:
        """Render a compact JSON payload suitable for LLM tool output."""
        if self.ok:
            payload: dict[str, Any] = {
                "ok": True,
                "device_id": self.device_id,
                "device_name": self.device_name,
                "result": self.result if self.result is not None else {},
            }
            return json.dumps(payload, sort_keys=True)
        payload = {
            "ok": False,
            "error_code": self.error_code or "tool_error",
            "error": self.error or "Device tool execution failed.",
        }
        if self.device_id is not None:
            payload["device_id"] = self.device_id
        if self.device_name is not None:
            payload["device_name"] = self.device_name
        if self.available_devices is not None:
            payload["available_devices"] = self.available_devices
        return json.dumps(payload, sort_keys=True)


class _DeviceDisconnectedError(Exception):
    """Raised on pending futures when the target Android device disconnects mid-call."""


class DeviceToolDispatcher:
    """Routes synchronous Device Tool RPCs over connected `device_service` sockets."""

    def __init__(
        self,
        db: Database,
        ws_manager: ConnectionManager,
        *,
        timeout_seconds: float = DEVICE_TOOL_TIMEOUT_SECONDS,
    ) -> None:
        self._db = db
        self._ws_manager = ws_manager
        self._timeout_seconds = timeout_seconds
        self._pending: dict[str, tuple[str, asyncio.Future[DeviceToolResultEvent]]] = {}

    async def _list_paired_android_devices(self) -> list[dict[str, str]]:
        cursor = await self._db.connection.execute(
            """
            SELECT device_id, device_name
            FROM paired_devices
            WHERE platform = 'android' AND revoked_at IS NULL
            ORDER BY last_seen_at DESC, created_at DESC
            """
        )
        rows = list(await cursor.fetchall())
        await cursor.close()
        return [
            {"device_id": str(row["device_id"]), "device_name": str(row["device_name"])}
            for row in rows
        ]

    def _connected_capable_device_ids(self) -> list[str]:
        seen: set[str] = set()
        ordered: list[str] = []
        for conn in self._ws_manager.list_device_service_sockets(
            capability=DEVICE_TOOL_CAPABILITY
        ):
            if conn.device_id not in seen:
                seen.add(conn.device_id)
                ordered.append(conn.device_id)
        return ordered

    def handle_result(self, device_id: str, event: DeviceToolResultEvent) -> bool:
        """Resolve a pending call if it belongs to ``device_id``."""
        entry = self._pending.get(event.call_id)
        if entry is None:
            return False
        expected_device_id, future = entry
        if expected_device_id != device_id:
            return False
        self._pending.pop(event.call_id, None)
        if not future.done():
            future.set_result(event)
        return True

    def cancel_device_calls(
        self, device_id: str, reason: str = "Device disconnected during tool execution."
    ) -> None:
        """Fail all in-flight calls targeting ``device_id`` when its socket disconnects."""
        to_cancel = [
            call_id
            for call_id, (target_id, _) in self._pending.items()
            if target_id == device_id
        ]
        for call_id in to_cancel:
            entry = self._pending.pop(call_id, None)
            if entry is None:
                continue
            _, future = entry
            if not future.done():
                future.set_exception(_DeviceDisconnectedError(reason))

    async def dispatch(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        device_id: str | None = None,
        device_name: str | None = None,
    ) -> DeviceToolDispatchResult:
        """Route and execute a Device Tool call with a synchronous timeout."""
        paired = await self._list_paired_android_devices()
        paired_by_id = {d["device_id"]: d["device_name"] for d in paired}
        connected_ids = [
            dev_id for dev_id in self._connected_capable_device_ids() if dev_id in paired_by_id
        ]
        connected_set = set(connected_ids)
        connected_devices = [
            {"device_id": dev_id, "device_name": paired_by_id[dev_id]}
            for dev_id in connected_ids
        ]

        target_id, target_name, resolution_error = self._resolve_target(
            paired=paired,
            paired_by_id=paired_by_id,
            connected_devices=connected_devices,
            connected_set=connected_set,
            device_id=device_id,
            device_name=device_name,
        )
        if resolution_error is not None:
            return resolution_error
        assert target_id is not None

        call_id = f"dt_{uuid4().hex[:16]}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[DeviceToolResultEvent] = loop.create_future()
        self._pending[call_id] = (target_id, future)

        event = DeviceToolCallEvent(
            type="device_tool.call",
            call_id=call_id,
            tool_name=tool_name,
            arguments=arguments,
        )
        try:
            sent = await self._ws_manager.send_to_device_service(
                target_id,
                event.model_dump(mode="json"),
                capability=DEVICE_TOOL_CAPABILITY,
            )
            if not sent:
                return DeviceToolDispatchResult(
                    ok=False,
                    device_id=target_id,
                    device_name=target_name,
                    error_code="offline",
                    error=f"Android device '{target_name or target_id}' is offline.",
                )

            result_event = await asyncio.wait_for(future, timeout=self._timeout_seconds)
        except _DeviceDisconnectedError as exc:
            return DeviceToolDispatchResult(
                ok=False,
                device_id=target_id,
                device_name=target_name,
                error_code="offline",
                error=str(exc) or f"Android device '{target_name or target_id}' disconnected.",
            )
        except TimeoutError:
            timeout_label = (
                f"{int(self._timeout_seconds)}s"
                if self._timeout_seconds >= 1
                else f"{self._timeout_seconds:.2f}s"
            )
            return DeviceToolDispatchResult(
                ok=False,
                device_id=target_id,
                device_name=target_name,
                error_code="timeout",
                error=(
                    f"Device tool '{tool_name}' timed out after {timeout_label} "
                    f"on '{target_name or target_id}'."
                ),
            )
        finally:
            self._pending.pop(call_id, None)

        if result_event.ok:
            return DeviceToolDispatchResult(
                ok=True,
                device_id=target_id,
                device_name=target_name,
                result=result_event.result or {},
            )
        return DeviceToolDispatchResult(
            ok=False,
            device_id=target_id,
            device_name=target_name,
            error_code="tool_error",
            error=result_event.error or f"Device tool '{tool_name}' failed.",
        )

    def _resolve_target(
        self,
        *,
        paired: list[dict[str, str]],
        paired_by_id: dict[str, str],
        connected_devices: list[dict[str, str]],
        connected_set: set[str],
        device_id: str | None,
        device_name: str | None,
    ) -> tuple[str | None, str | None, DeviceToolDispatchResult | None]:
        req_id = (device_id or "").strip() or None
        req_name = (device_name or "").strip() or None

        if req_id is not None:
            if req_id in connected_set:
                return req_id, paired_by_id.get(req_id, req_id), None
            if req_id in paired_by_id:
                name = paired_by_id[req_id]
                return (
                    None,
                    None,
                    DeviceToolDispatchResult(
                        ok=False,
                        device_id=req_id,
                        device_name=name,
                        error_code="offline",
                        error=f"Android device '{name}' ({req_id}) is currently offline.",
                        available_devices=connected_devices,
                    ),
                )
            return (
                None,
                None,
                DeviceToolDispatchResult(
                    ok=False,
                    error_code="device_not_found",
                    error=f"No paired Android device found with device_id '{req_id}'.",
                    available_devices=connected_devices,
                ),
            )

        if req_name is not None:
            target_lower = req_name.lower()
            online_matches = [
                d for d in connected_devices if d["device_name"].lower() == target_lower
            ]
            if len(online_matches) == 1:
                return online_matches[0]["device_id"], online_matches[0]["device_name"], None
            if len(online_matches) > 1:
                return (
                    None,
                    None,
                    DeviceToolDispatchResult(
                        ok=False,
                        error_code="ambiguous_device",
                        error=(
                            f"Multiple online Android devices match '{req_name}'. "
                            "Specify device_id to disambiguate."
                        ),
                        available_devices=online_matches,
                    ),
                )
            paired_matches = [d for d in paired if d["device_name"].lower() == target_lower]
            if len(paired_matches) == 1:
                match = paired_matches[0]
                return (
                    None,
                    None,
                    DeviceToolDispatchResult(
                        ok=False,
                        device_id=match["device_id"],
                        device_name=match["device_name"],
                        error_code="offline",
                        error=f"Android device '{match['device_name']}' is currently offline.",
                        available_devices=connected_devices,
                    ),
                )
            if len(paired_matches) > 1:
                return (
                    None,
                    None,
                    DeviceToolDispatchResult(
                        ok=False,
                        error_code="offline",
                        error=(
                            f"Matched Android devices named '{req_name}' are currently offline."
                        ),
                        available_devices=connected_devices,
                    ),
                )
            return (
                None,
                None,
                DeviceToolDispatchResult(
                    ok=False,
                    error_code="device_not_found",
                    error=f"No paired Android device found named '{req_name}'.",
                    available_devices=connected_devices,
                ),
            )

        # Neither device_id nor device_name specified
        if len(connected_devices) == 1:
            only = connected_devices[0]
            return only["device_id"], only["device_name"], None
        if len(connected_devices) > 1:
            names = ", ".join(
                f"{d['device_name']} ({d['device_id']})" for d in connected_devices
            )
            return (
                None,
                None,
                DeviceToolDispatchResult(
                    ok=False,
                    error_code="ambiguous_device",
                    error=(
                        f"Multiple Android devices are connected ({names}). "
                        "Specify device_id or device_name."
                    ),
                    available_devices=connected_devices,
                ),
            )
        if paired:
            first = paired[0]
            return (
                None,
                None,
                DeviceToolDispatchResult(
                    ok=False,
                    device_id=first["device_id"] if len(paired) == 1 else None,
                    device_name=first["device_name"] if len(paired) == 1 else None,
                    error_code="offline",
                    error=(
                        f"Android device '{first['device_name']}' is currently offline."
                        if len(paired) == 1
                        else "All paired Android devices are currently offline."
                    ),
                    available_devices=[],
                ),
            )
        return (
            None,
            None,
            DeviceToolDispatchResult(
                ok=False,
                error_code="no_paired_device",
                error="No Android Paired Device is paired with this Host Node.",
                available_devices=[],
            ),
        )
