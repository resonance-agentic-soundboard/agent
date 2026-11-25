from fastapi import APIRouter, HTTPException

from app import runtime_state
from app.gratifications import gratification_store
from app.reminders import ntp_clock, reminder_store
from app.schemas import GratificationCreateRequest
from app.telemetry import telemetry

router = APIRouter()


@router.get("/api/reminders")
async def list_scheduled_reminders(include_history: bool = False):
    return {
        "ntp_offset_sec": ntp_clock.offset_sec,
        "ntp_server": ntp_clock.last_server,
        "reminders": reminder_store.list_all() if include_history else reminder_store.list_active(),
    }


@router.delete("/api/reminders/{reminder_id}")
async def delete_scheduled_reminder(reminder_id: int):
    cancelled = reminder_store.cancel(reminder_id=reminder_id)
    if not cancelled:
        raise HTTPException(status_code=404, detail=f"Active reminder #{reminder_id} not found")
    telemetry.emit("REMINDER", f"Cancelled reminder #{reminder_id} via Console", "INFO")
    return {"status": "cancelled", "cancelled": cancelled}


@router.get("/api/gratifications")
async def list_gratifications(include_history: bool = False):
    now_utc = ntp_clock.now_utc()
    return {
        "gratifications": (
            gratification_store.list_all(now_utc=now_utc)
            if include_history
            else gratification_store.list_active(now_utc=now_utc)
        ),
    }


@router.post("/api/gratifications")
async def create_gratification(req: GratificationCreateRequest):
    try:
        res = runtime_state.gratification_manager.queue_gratification(
            target_user_id=req.target_user_id,
            target_user_name=req.target_user_name,
            sender_user_id=req.sender_user_id,
            sender_user_name=req.sender_user_name,
            message=req.message,
            guild_id=req.guild_id,
            channel_id=req.channel_id,
            require_join_event=req.require_join_event,
        )
        return {"status": "updated" if res["replaced"] else "queued", **res}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/gratifications/{gratification_id}")
async def cancel_gratification(gratification_id: int):
    cancelled = gratification_store.cancel(gratification_id)
    if not cancelled:
        raise HTTPException(status_code=404, detail=f"Active gratification #{gratification_id} not found")
    telemetry.emit(
        "GRATIFICATION",
        f"Cancelled pending greeting #{gratification_id} for {cancelled.get('target_user_name', '')} via Console",
        "INFO",
    )
    return {"status": "cancelled", "cancelled": cancelled}
