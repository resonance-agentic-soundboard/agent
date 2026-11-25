import asyncio
import json

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.config import config_store
from app.memory import memory_store
from app.telemetry import telemetry

router = APIRouter()


@router.get("/api/logs")
async def get_recent_logs(limit: int = 200):
    return {"events": telemetry.recent(limit)}


@router.post("/api/logs/clear")
async def clear_logs():
    telemetry.clear()
    telemetry.emit("SYSTEM", "Agent log buffer cleared by operator", "INFO")
    return {"status": "cleared"}


@router.get("/api/logs/stream")
async def stream_backend_logs():
    q = telemetry.subscribe()

    async def log_generator():
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(ev)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            telemetry.unsubscribe(q)

    return StreamingResponse(log_generator(), media_type="text/event-stream")


@router.get("/api/users")
async def list_tracked_users():
    return {"users": memory_store.list_users()}


@router.get("/api/users/{user_id}/history")
async def get_user_history(user_id: str, limit: int = 50):
    cfg = config_store.get()
    return {
        "user_id": user_id,
        "active_window_n": cfg.history_n,
        "extracted_context": memory_store.extract_user_history(user_id, cfg.history_n, cfg.history_ttl_minutes),
        "all_turns": memory_store.get_all_for_user(user_id, limit=limit),
    }


@router.delete("/api/users/{user_id}/history")
async def clear_user_history(user_id: str):
    deleted = memory_store.clear_user(user_id)
    telemetry.emit("MEMORY", f"Cleared {deleted} stored turns for user {user_id}", "WARN")
    return {"status": "cleared", "user_id": user_id, "deleted": deleted}
