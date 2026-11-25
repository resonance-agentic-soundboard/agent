from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app import runtime_state
from app.bot_bridge import sync_active_character_to_bot
from app.character_runtime import character_director
from app.config import EXT_TO_MIME, config_store
from app.schemas import ModelProfileSaveRequest, ProfileSaveRequest
from app.telemetry import telemetry

router = APIRouter()


@router.get("/api/profiles/{profile_id}/avatar")
async def get_character_avatar(profile_id: str):
    path = config_store.get_avatar_path(profile_id)
    if not path:
        raise HTTPException(status_code=404, detail="No uploaded avatar for this character profile")
    ext = path.suffix.lstrip(".").lower()
    media_type = EXT_TO_MIME.get(ext, "image/png")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-cache"})


@router.post("/api/profiles/{profile_id}/activate")
async def activate_character_profile(profile_id: str):
    try:
        updated = config_store.activate_profile(profile_id)
        prof = updated.profiles[profile_id]
        character_director.refresh_active(reset_cooldown=True)
        character_director.clear_pending_handoff()
        if runtime_state.voice_ear is not None:
            runtime_state.voice_ear.clear_post_tts_action()
        runtime_state.push_agent_state_to_bot()
        discord_sync = await sync_active_character_to_bot(updated, reason="activate")
        telemetry.emit(
            "SYSTEM",
            f"Switched character -> '{prof.name}' (model_profile={prof.model_profile_id} -> {updated.llm_provider}/{updated.llm_model}, {updated.tts_voice})",
            "INFO",
        )
        return {
            "status": "activated",
            "config": config_store.get_public_dict(),
            "discord_sync": discord_sync,
        }
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/profiles")
async def save_character_profile(req: ProfileSaveRequest):
    try:
        updated = config_store.save_profile(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    prof = updated.profiles[updated.active_profile_id]
    character_director.refresh_active(reset_cooldown=True)
    runtime_state.push_agent_state_to_bot()
    discord_sync = await sync_active_character_to_bot(updated, reason="save_profile")
    telemetry.emit(
        "SYSTEM",
        f"Saved character '{prof.name}' (model_profile={prof.model_profile_id})",
        "INFO",
    )
    return {
        "status": "saved",
        "config": config_store.get_public_dict(),
        "discord_sync": discord_sync,
    }


@router.delete("/api/profiles/{profile_id}")
async def delete_character_profile(profile_id: str):
    try:
        was_active = config_store.get().active_profile_id == profile_id
        updated = config_store.delete_profile(profile_id)
        character_director.refresh_active(reset_cooldown=was_active)
        if was_active:
            character_director.clear_pending_handoff()
            if runtime_state.voice_ear is not None:
                runtime_state.voice_ear.clear_post_tts_action()
        runtime_state.push_agent_state_to_bot()
        discord_sync = None
        if was_active:
            discord_sync = await sync_active_character_to_bot(updated, reason="delete_active")
        telemetry.emit("SYSTEM", f"Deleted character '{profile_id}'", "WARN")
        return {
            "status": "deleted",
            "config": config_store.get_public_dict(),
            "discord_sync": discord_sync,
        }
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/profiles/{profile_id}/reset")
async def reset_character_profile(profile_id: str):
    try:
        updated = config_store.reset_builtin_profile(profile_id)
        prof = updated.profiles[profile_id]
        character_director.refresh_active(reset_cooldown=False)
        runtime_state.push_agent_state_to_bot()
        discord_sync = None
        if updated.active_profile_id == profile_id:
            discord_sync = await sync_active_character_to_bot(updated, reason="reset")
        telemetry.emit("SYSTEM", f"Restored built-in defaults for character '{prof.name}'", "INFO")
        return {
            "status": "reset",
            "config": config_store.get_public_dict(),
            "discord_sync": discord_sync,
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/model-profiles/{model_profile_id}/activate")
async def activate_model_profile(model_profile_id: str):
    try:
        updated = config_store.activate_model_profile(model_profile_id)
        mp = updated.model_profiles[model_profile_id]
        telemetry.emit(
            "SYSTEM",
            f"Switched model profile -> '{mp.name}' ({mp.llm_provider}/{mp.llm_model}, TTS={mp.tts_provider}/{mp.tts_voice}, STT={mp.stt_provider})",
            "INFO",
        )
        return {"status": "activated", "config": config_store.get_public_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/model-profiles")
async def save_model_profile(req: ModelProfileSaveRequest):
    updated = config_store.save_model_profile(req)
    mp = updated.model_profiles[updated.active_model_profile_id]
    telemetry.emit(
        "SYSTEM",
        f"Saved model profile '{mp.name}' ({mp.id}: {mp.llm_provider}/{mp.llm_model}, TTS={mp.tts_provider}/{mp.tts_voice})",
        "INFO",
    )
    return {"status": "saved", "config": config_store.get_public_dict()}


@router.delete("/api/model-profiles/{model_profile_id}")
async def delete_model_profile(model_profile_id: str):
    try:
        config_store.delete_model_profile(model_profile_id)
        telemetry.emit("SYSTEM", f"Deleted model profile '{model_profile_id}'", "WARN")
        return {"status": "deleted", "config": config_store.get_public_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/model-profiles/{model_profile_id}/reset")
async def reset_model_profile(model_profile_id: str):
    try:
        updated = config_store.reset_builtin_model_profile(model_profile_id)
        mp = updated.model_profiles[model_profile_id]
        telemetry.emit("SYSTEM", f"Restored built-in defaults for model profile '{mp.name}'", "INFO")
        return {"status": "reset", "config": config_store.get_public_dict()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
