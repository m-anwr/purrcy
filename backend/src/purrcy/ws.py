"""WebSocket /ws/agent endpoint, first-frame auth.hello, and active connection registry."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError

from purrcy.auth import AuthService, is_origin_allowed
from purrcy.background_tasks import BackgroundTaskManager
from purrcy.config import HostConfig
from purrcy.contracts import (
    ApprovalRespondEvent,
    AuthHelloEvent,
    BackgroundCancelEvent,
    ClientEvent,
    ClientPresenceEvent,
    ClientRole,
    DeviceToolResultEvent,
    HandoffActionEvent,
    PingEvent,
    PongEvent,
    PromptSendEvent,
    TurnBackgroundEvent,
    TurnCancelEvent,
)
from purrcy.turns import TurnOrchestrator

WS_AUTH_TIMEOUT_SECONDS = 5.0
WS_CLOSE_UNAUTHORIZED = 4401

_CLIENT_EVENT_ADAPTER: TypeAdapter[Any] = TypeAdapter(ClientEvent)

_DEVICE_SERVICE_SKIPPED_EVENTS = frozenset(
    {
        "session.snapshot",
        "token.delta",
        "status.update",
        "timeline.message",
    }
)


@dataclass(frozen=True, slots=True)
class SocketConnection:
    """Metadata tracked for one authenticated /ws/agent WebSocket."""

    device_id: str
    websocket: WebSocket
    client_role: ClientRole = "ui"
    capabilities: frozenset[str] = frozenset()


class ConnectionManager:
    """Tracks authenticated /ws/agent WebSockets per Paired Device."""

    def __init__(self) -> None:
        # Insertion-ordered per device_id so reconnect races prefer the newest socket.
        self._connections: dict[str, dict[WebSocket, None]] = {}
        self._socket_info: dict[WebSocket, SocketConnection] = {}
        self._visible: dict[str, set[WebSocket]] = {}

    def register(
        self,
        device_id: str,
        websocket: WebSocket,
        *,
        client_role: ClientRole = "ui",
        capabilities: Sequence[str] = (),
    ) -> None:
        self._connections.setdefault(device_id, {})[websocket] = None
        self._socket_info[websocket] = SocketConnection(
            device_id=device_id,
            websocket=websocket,
            client_role=client_role,
            capabilities=frozenset(capabilities),
        )

    def unregister(self, device_id: str, websocket: WebSocket) -> None:
        self._socket_info.pop(websocket, None)
        visible = self._visible.get(device_id)
        if visible is not None:
            visible.discard(websocket)
            if not visible:
                self._visible.pop(device_id, None)
        sockets = self._connections.get(device_id)
        if not sockets:
            return
        sockets.pop(websocket, None)
        if not sockets:
            self._connections.pop(device_id, None)

    def set_presence(self, device_id: str, websocket: WebSocket, state: str) -> None:
        """Track client.presence so Notifications skip devices actively watching the app.

        device_service sockets never mark a device as visible in Presence tracking.
        """
        info = self._socket_info.get(websocket)
        if info is not None and info.client_role == "device_service":
            return
        visible = self._visible.setdefault(device_id, set())
        if state == "visible":
            visible.add(websocket)
        else:
            visible.discard(websocket)
            if not visible:
                self._visible.pop(device_id, None)

    def visible_device_ids(self) -> set[str]:
        return {device_id for device_id, sockets in self._visible.items() if sockets}

    def connected_device_ids(self) -> set[str]:
        return set(self._connections)

    def connected_ui_device_ids(self) -> set[str]:
        """Paired Devices with at least one connected UI (non-device_service) socket."""
        return {
            info.device_id
            for info in self._socket_info.values()
            if info.client_role != "device_service"
        }

    @staticmethod
    def _matches_device_service(
        info: SocketConnection | None, *, capability: str | None = None
    ) -> bool:
        return (
            info is not None
            and info.client_role == "device_service"
            and (capability is None or capability in info.capabilities)
        )

    def list_device_service_sockets(
        self, *, capability: str | None = None
    ) -> list[SocketConnection]:
        """List all connected device_service sockets (newest first), optionally filtered."""
        return [
            info
            for info in reversed(list(self._socket_info.values()))
            if self._matches_device_service(info, capability=capability)
        ]

    def device_service_sockets_for_device(
        self, device_id: str, *, capability: str | None = None
    ) -> list[SocketConnection]:
        """List connected device_service sockets for one Paired Device (newest first)."""
        sockets = self._connections.get(device_id)
        if not sockets:
            return []
        result: list[SocketConnection] = []
        for ws in reversed(list(sockets)):
            info = self._socket_info.get(ws)
            if info is not None and self._matches_device_service(info, capability=capability):
                result.append(info)
        return result

    async def send_to_device_service(
        self,
        device_id: str,
        payload: dict[str, Any],
        *,
        capability: str | None = None,
    ) -> bool:
        """Send one JSON frame to the newest capable device_service socket for device_id."""
        for conn in self.device_service_sockets_for_device(device_id, capability=capability):
            try:
                await conn.websocket.send_json(payload)
                return True
            except Exception:
                continue
        return False

    async def disconnect_device(self, device_id: str) -> None:
        """Immediately close all active WebSockets for a revoked Paired Device."""
        self._visible.pop(device_id, None)
        sockets = list(self._connections.pop(device_id, {}))
        for ws in sockets:
            self._socket_info.pop(ws, None)
            with contextlib.suppress(Exception):
                await ws.close(code=WS_CLOSE_UNAUTHORIZED, reason="Paired Device revoked")

    async def broadcast_json(self, payload: dict[str, Any]) -> None:
        """Broadcast a JSON event to connected Paired Devices, respecting socket roles."""
        event_type = payload.get("type")
        skip_device_service = (
            isinstance(event_type, str) and event_type in _DEVICE_SERVICE_SKIPPED_EVENTS
        )
        all_sockets = [ws for sockets in list(self._connections.values()) for ws in list(sockets)]
        for ws in all_sockets:
            if skip_device_service:
                info = self._socket_info.get(ws)
                if info is not None and info.client_role == "device_service":
                    continue
            with contextlib.suppress(Exception):
                await ws.send_json(payload)

    async def close_all(self) -> None:
        """Gracefully close all connected WebSockets on Host Node shutdown."""
        all_sockets = [ws for sockets in list(self._connections.values()) for ws in list(sockets)]
        self._connections.clear()
        self._socket_info.clear()
        self._visible.clear()
        for ws in all_sockets:
            with contextlib.suppress(Exception):
                await ws.close(code=1001, reason="Host Node shutting down")


async def handle_agent_websocket(websocket: WebSocket) -> None:
    """Handle /ws/agent with Origin validation and first-frame auth.hello enforcement."""
    config: HostConfig = websocket.app.state.config
    origin = websocket.headers.get("origin")
    if not is_origin_allowed(origin, config.security.allowed_origins):
        await websocket.close(code=1008, reason="Origin not allowed")
        return

    await websocket.accept()

    # Never accept auth tokens in WebSocket URL query strings
    if "token" in websocket.query_params or "access_token" in websocket.query_params:
        await websocket.close(
            code=WS_CLOSE_UNAUTHORIZED,
            reason="Tokens are not accepted in WebSocket query strings",
        )
        return

    auth: AuthService = websocket.app.state.auth
    ws_manager: ConnectionManager = websocket.app.state.ws_manager
    turns: TurnOrchestrator = websocket.app.state.turns
    background_tasks: BackgroundTaskManager = websocket.app.state.background_tasks
    timeout: float = float(getattr(websocket.app.state, "ws_auth_timeout", WS_AUTH_TIMEOUT_SECONDS))

    try:
        raw_first = await asyncio.wait_for(websocket.receive_json(), timeout=timeout)
    except (TimeoutError, WebSocketDisconnect, ValueError, RuntimeError):
        with contextlib.suppress(Exception):
            await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="auth.hello required")
        return

    try:
        first_event = _CLIENT_EVENT_ADAPTER.validate_python(raw_first)
    except ValidationError:
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Invalid first frame")
        return

    if not isinstance(first_event, AuthHelloEvent):
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="First frame must be auth.hello")
        return

    try:
        device_id = await auth.verify_access_token(first_event.token)
    except HTTPException:
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED, reason="Unauthorized")
        return

    ws_manager.register(
        device_id,
        websocket,
        client_role=first_event.client_role,
        capabilities=first_event.capabilities,
    )
    if first_event.client_role == "device_service" and await auth.mark_device_platform(
        device_id, "android"
    ):
        tool_runner = getattr(websocket.app.state, "tool_runner", None)
        if tool_runner is not None:
            await tool_runner.refresh_android_paired_status()
    try:
        if first_event.client_role != "device_service":
            snapshot = await turns.build_snapshot()
            await websocket.send_json(snapshot.model_dump(mode="json"))
        elif "alarm_sync" in first_event.capabilities:
            reminders = getattr(websocket.app.state, "reminders", None)
            if reminders is not None:
                await websocket.send_json(await reminders.build_alarm_sync_payload())

        while True:
            raw_msg = await websocket.receive_json()
            try:
                event = _CLIENT_EVENT_ADAPTER.validate_python(raw_msg)
            except ValidationError:
                continue
            if isinstance(event, PingEvent):
                pong = PongEvent(type="pong", ts=event.ts)
                await websocket.send_json(pong.model_dump(mode="json"))
            elif isinstance(event, ClientPresenceEvent):
                ws_manager.set_presence(device_id, websocket, event.state)
            elif isinstance(event, PromptSendEvent):
                await turns.submit_prompt(
                    client_msg_id=event.client_msg_id,
                    text=event.text,
                    sender=websocket,
                    attachment_ids=event.attachment_ids,
                )
            elif isinstance(event, TurnCancelEvent):
                await turns.cancel_turn(event.turn_id)
            elif isinstance(event, TurnBackgroundEvent):
                await turns.background_turn(event.turn_id)
            elif isinstance(event, ApprovalRespondEvent):
                await turns.respond_approval(
                    approval_id=event.approval_id,
                    decision=event.decision,
                )
            elif isinstance(event, HandoffActionEvent):
                await turns.handle_handoff_action(
                    approval_id=event.approval_id,
                    action=event.action,
                )
            elif isinstance(event, BackgroundCancelEvent):
                await background_tasks.cancel_task(event.task_id)
            elif (
                isinstance(event, DeviceToolResultEvent)
                and first_event.client_role == "device_service"
            ):
                dispatcher = getattr(websocket.app.state, "device_tool_dispatcher", None)
                if dispatcher is not None:
                    dispatcher.handle_result(device_id, event)
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.unregister(device_id, websocket)
        if first_event.client_role == "device_service" and not (
            ws_manager.device_service_sockets_for_device(device_id, capability="device_tools")
        ):
            dispatcher = getattr(websocket.app.state, "device_tool_dispatcher", None)
            if dispatcher is not None:
                dispatcher.cancel_device_calls(device_id)
