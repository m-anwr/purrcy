"""Thin HTTP route adapters for Saved Places, Routines, Reminders, and Mini-Apps."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status

from purrcy.contracts import (
    MiniAppCreateRequest,
    MiniAppDeleteResponse,
    MiniAppListResponse,
    MiniAppRecord,
    MiniAppStateUpdateRequest,
    MiniAppUpdateRequest,
    ReminderCompleteRequest,
    ReminderCreateRequest,
    ReminderDeleteResponse,
    ReminderListResponse,
    ReminderRecord,
    ReminderSnoozeRequest,
    ReminderUpdateRequest,
    SavedPlaceCreateRequest,
    SavedPlaceRecord,
    SavedPlaceUpdateRequest,
)
from purrcy.mini_apps import MiniAppNotFoundError, MiniAppValidationError
from purrcy.reminders import ReminderNotFoundError, ReminderValidationError
from purrcy.routines import RoutineBusyError, RoutineEnabledRequest, RoutineSnapshot
from purrcy.runtime import PairedDeviceDep, RuntimeDep
from purrcy.saved_places import SavedPlaceNotFoundError, SavedPlaceValidationError

router = APIRouter()


@router.get(
    "/api/saved-places",
    response_model=list[SavedPlaceRecord],
    operation_id="listSavedPlaces",
    tags=["settings"],
)
async def list_saved_places(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> list[SavedPlaceRecord]:
    return await runtime.saved_places.list_places()


@router.post(
    "/api/saved-places",
    response_model=SavedPlaceRecord,
    status_code=status.HTTP_201_CREATED,
    operation_id="createSavedPlace",
    tags=["settings"],
)
async def create_saved_place(
    body: SavedPlaceCreateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> SavedPlaceRecord:
    try:
        return await runtime.saved_places.create_place(
            name=body.name,
            latitude=body.latitude,
            longitude=body.longitude,
            radius_meters=body.radius_meters,
        )
    except SavedPlaceValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.patch(
    "/api/saved-places/{place_id}",
    response_model=SavedPlaceRecord,
    operation_id="updateSavedPlace",
    tags=["settings"],
)
async def update_saved_place(
    place_id: str,
    body: SavedPlaceUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> SavedPlaceRecord:
    try:
        return await runtime.saved_places.update_place(
            place_id,
            name=body.name,
            latitude=body.latitude,
            longitude=body.longitude,
            radius_meters=body.radius_meters,
        )
    except SavedPlaceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SavedPlaceValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.delete(
    "/api/saved-places/{place_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteSavedPlace",
    tags=["settings"],
)
async def delete_saved_place(
    place_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> None:
    try:
        await runtime.saved_places.delete_place(place_id)
    except SavedPlaceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/api/routines", operation_id="listRoutines", tags=["routines"])
async def list_routines(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> list[RoutineSnapshot]:
    return await runtime.routines.list()


@router.patch("/api/routines/{routine_id}", operation_id="setRoutineEnabled", tags=["routines"])
async def set_routine_enabled(
    routine_id: str,
    body: RoutineEnabledRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> RoutineSnapshot:
    try:
        return await runtime.routines.set_enabled(routine_id, body.enabled)
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Routine not found.") from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.post("/api/routines/{routine_id}/run", operation_id="runRoutine", tags=["routines"])
async def run_routine(
    routine_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> RoutineSnapshot:
    try:
        return await runtime.routines.run_now(routine_id)
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Routine not found.") from exc
    except RoutineBusyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@router.delete(
    "/api/routines/{routine_id}",
    operation_id="deleteRoutine",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["routines"],
)
async def delete_routine(
    routine_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> None:
    try:
        await runtime.routines.delete(routine_id)
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Routine not found.") from exc


@router.get(
    "/api/reminders",
    response_model=ReminderListResponse,
    operation_id="listReminders",
    tags=["reminders"],
)
async def list_reminders(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ReminderListResponse:
    return await runtime.reminders.list_all()


@router.post(
    "/api/reminders",
    response_model=ReminderRecord,
    status_code=status.HTTP_201_CREATED,
    operation_id="createReminder",
    tags=["reminders"],
)
async def create_reminder(
    body: ReminderCreateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ReminderRecord:
    try:
        return await runtime.reminders.create(
            title=body.title,
            notes=body.notes,
            remind_at=body.remind_at,
            recurrence=body.recurrence,
            priority=body.priority,
            alert_mode=body.alert_mode,
            escalate_every_minutes=body.escalate_every_minutes,
            max_escalation_minutes=body.max_escalation_minutes,
            source=body.source,
        )
    except ReminderValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.patch(
    "/api/reminders/{reminder_id}",
    response_model=ReminderRecord,
    operation_id="updateReminder",
    tags=["reminders"],
)
async def update_reminder(
    reminder_id: str,
    body: ReminderUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ReminderRecord:
    try:
        return await runtime.reminders.update(
            reminder_id,
            title=body.title,
            notes=body.notes,
            remind_at=body.remind_at,
            clear_remind_at=body.clear_remind_at,
            recurrence=body.recurrence,
            clear_recurrence=body.clear_recurrence,
            priority=body.priority,
            alert_mode=body.alert_mode,
            escalate_every_minutes=body.escalate_every_minutes,
            max_escalation_minutes=body.max_escalation_minutes,
        )
    except ReminderNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ReminderValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.post(
    "/api/reminders/{reminder_id}/complete",
    response_model=ReminderRecord,
    operation_id="completeReminder",
    tags=["reminders"],
)
async def complete_reminder(
    reminder_id: str,
    body: ReminderCompleteRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ReminderRecord:
    try:
        return await runtime.reminders.complete(reminder_id, status=body.status)
    except ReminderNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ReminderValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.post(
    "/api/reminders/{reminder_id}/snooze",
    response_model=ReminderRecord,
    operation_id="snoozeReminder",
    tags=["reminders"],
)
async def snooze_reminder(
    reminder_id: str,
    body: ReminderSnoozeRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ReminderRecord:
    try:
        return await runtime.reminders.snooze(reminder_id, minutes=body.minutes, until=body.until)
    except ReminderNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ReminderValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.post(
    "/api/reminders/{reminder_id}/reopen",
    response_model=ReminderRecord,
    operation_id="reopenReminder",
    tags=["reminders"],
)
async def reopen_reminder(
    reminder_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ReminderRecord:
    try:
        return await runtime.reminders.reopen(reminder_id)
    except ReminderNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.delete(
    "/api/reminders/{reminder_id}",
    response_model=ReminderDeleteResponse,
    operation_id="deleteReminder",
    tags=["reminders"],
)
async def delete_reminder(
    reminder_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> ReminderDeleteResponse:
    try:
        await runtime.reminders.delete(reminder_id)
        return ReminderDeleteResponse(id=reminder_id, deleted=True)
    except ReminderNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.get(
    "/api/mini-apps",
    response_model=MiniAppListResponse,
    operation_id="listMiniApps",
    tags=["mini-apps"],
)
async def list_mini_apps(
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> MiniAppListResponse:
    return await runtime.mini_apps.list_all()


@router.get(
    "/api/mini-apps/{app_id}",
    response_model=MiniAppRecord,
    operation_id="getMiniApp",
    tags=["mini-apps"],
)
async def get_mini_app(
    app_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> MiniAppRecord:
    try:
        return await runtime.mini_apps.get(app_id)
    except MiniAppNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post(
    "/api/mini-apps",
    response_model=MiniAppRecord,
    status_code=status.HTTP_201_CREATED,
    operation_id="createMiniApp",
    tags=["mini-apps"],
)
async def create_mini_app(
    body: MiniAppCreateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> MiniAppRecord:
    try:
        return await runtime.mini_apps.create(
            title=body.title,
            html=body.html,
            description=body.description,
            icon=body.icon,
            state=body.state,
            pinned=body.pinned,
        )
    except MiniAppValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.patch(
    "/api/mini-apps/{app_id}",
    response_model=MiniAppRecord,
    operation_id="updateMiniApp",
    tags=["mini-apps"],
)
async def update_mini_app(
    app_id: str,
    body: MiniAppUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> MiniAppRecord:
    try:
        return await runtime.mini_apps.update(
            app_id,
            title=body.title,
            description=body.description,
            icon=body.icon,
            html=body.html,
            pinned=body.pinned,
        )
    except MiniAppNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except MiniAppValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.put(
    "/api/mini-apps/{app_id}/state",
    response_model=MiniAppRecord,
    operation_id="setMiniAppState",
    tags=["mini-apps"],
)
async def set_mini_app_state(
    app_id: str,
    body: MiniAppStateUpdateRequest,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> MiniAppRecord:
    try:
        return await runtime.mini_apps.set_state(app_id, body.state)
    except MiniAppNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except MiniAppValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.post(
    "/api/mini-apps/{app_id}/undo",
    response_model=MiniAppRecord,
    operation_id="undoMiniApp",
    tags=["mini-apps"],
)
async def undo_mini_app(
    app_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> MiniAppRecord:
    try:
        return await runtime.mini_apps.undo(app_id)
    except MiniAppNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except MiniAppValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.delete(
    "/api/mini-apps/{app_id}",
    response_model=MiniAppDeleteResponse,
    operation_id="deleteMiniApp",
    tags=["mini-apps"],
)
async def delete_mini_app(
    app_id: str,
    runtime: RuntimeDep,
    _device_id: PairedDeviceDep,
) -> MiniAppDeleteResponse:
    try:
        await runtime.mini_apps.delete(app_id)
        return MiniAppDeleteResponse(id=app_id, deleted=True)
    except MiniAppNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
