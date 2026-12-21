"""WebSocket /ws/agent endpoint, first-frame auth.hello, and active connection registry."""

from __future__ import annotations

import asyncio
import contextlib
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


class ConnectionManager:
    """Tracks authenticated /ws/agent WebSockets per Paired Device."""

    def __init__(self) -> None:
        self._connections: dict[str, set[WebSocket]] = {}
        self._visible: dict[str, set[WebSocket]] = {}

    def register(self, device_id: str, websocket: WebSocket) -> None:
        self._connections.setdefault(device_id, set()).add(websocket)

    def unregister(self, device_id: str, websocket: WebSocket) -> None:
        visible = self._visible.get(device_id)
        if visible is not None:
            visible.discard(websocket)
            if not visible:
                self._visible.pop(device_id, None)
        sockets = self._connections.get(device_id)
        if not sockets:
            return
        sockets.discard(websocket)
        if not sockets:
            self._connections.pop(device_id, None)

    def set_presence(self, device_id: str, websocket: WebSocket, state: str) -> None:
        """Track client.presence so Web Push skips devices actively watching the app."""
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

    async def disconnect_device(self, device_id: str) -> None:
        """Immediately close all active WebSockets for a revoked Paired Device."""
        self._visible.pop(device_id, None)
        sockets = list(self._connections.pop(device_id, set()))
        for ws in sockets:
            with contextlib.suppress(Exception):
                await ws.close(code=WS_CLOSE_UNAUTHORIZED, reason="Paired Device revoked")

    async def broadcast_json(self, payload: dict[str, Any]) -> None:
        """Broadcast a JSON event to all currently connected Paired Devices."""
        all_sockets = [ws for sockets in list(self._connections.values()) for ws in list(sockets)]
        for ws in all_sockets:
            with contextlib.suppress(Exception):
                await ws.send_json(payload)

    async def close_all(self) -> None:
        """Gracefully close all connected WebSockets on Host Node shutdown."""
        all_sockets = [ws for sockets in list(self._connections.values()) for ws in list(sockets)]
        self._connections.clear()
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

    ws_manager.register(device_id, websocket)
    try:
        snapshot = await turns.build_snapshot()
        await websocket.send_json(snapshot.model_dump(mode="json"))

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
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.unregister(device_id, websocket)
