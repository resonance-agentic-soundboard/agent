from typing import List

from fastapi import APIRouter, HTTPException

from app import runtime_state
from app.bot_bridge import sync_active_character_to_bot
from app.character_runtime import character_director
from app.config import config_store
from app.event_notifier import event_notifier
from app.prompt_compiler import compile_system_prompt, user_context_provider
from app.schemas import ApiKeyUpsertRequest, ConfigUpdate, PromptPreviewRequest
from app.telemetry import telemetry
from app.utils import current_time_banner

router = APIRouter()


@router.post("/api/prompt/preview")
async def preview_compiled_prompt(req: PromptPreviewRequest):
    """Returns the exact backend-compiled system prompt for live UI inspection."""
    cfg = config_store.get()
    merged = {
        "system_prompt": cfg.system_prompt if req.system_prompt is None else req.system_prompt,
        "anchor_description": cfg.anchor_description if req.anchor_description is None else req.anchor_description,
        "personality_traits": cfg.personality_traits if req.personality_traits is None else req.personality_traits,
        "speech_quirks": cfg.speech_quirks if req.speech_quirks is None else req.speech_quirks,
        "knowledge_focus": cfg.knowledge_focus if req.knowledge_focus is None else req.knowledge_focus,
        "positive_prompts": cfg.positive_prompts if req.positive_prompts is None else req.positive_prompts,
        "negative_prompts": cfg.negative_prompts if req.negative_prompts is None else req.negative_prompts,
        "conversation_examples": cfg.conversation_examples if req.conversation_examples is None else req.conversation_examples,
    }
    user_ctx = (
        user_context_provider.get_user_context(req.user_id, display_name=req.user_name or "")
        if req.user_id
        else None
    )

    runtime_notes: List[str] = []
    if req.include_runtime_notes:
        time_str = current_time_banner(cfg.timezone)
        runtime_notes = [
            f"Current local date and time: {time_str}.",
            f"Passive SFX Observer mode is currently: {'ON' if cfg.sfx_observer_enabled else 'OFF'}.",
        ]

    compiled = compile_system_prompt(
        merged,
        user_context=user_ctx,
        runtime_notes=runtime_notes,
    )
    return {
        "compiled_prompt": compiled,
        "char_count": len(compiled),
        "approx_tokens": max(1, round(len(compiled) / 4)) if compiled else 0,
    }


@router.get("/api/config")
async def get_config():
    return config_store.get_public_dict()


@router.post("/api/config")
async def update_config(patch: ConfigUpdate):
    before = config_store.get()
    prev_prof = before.profiles.get(before.active_profile_id)
    prev_identity = (
        before.active_profile_id,
        prev_prof.discord_nickname if prev_prof else before.discord_nickname,
        prev_prof.discord_avatar_url if prev_prof else before.discord_avatar_url,
        prev_prof.discord_avatar_file if prev_prof else before.discord_avatar_file,
    )

    try:
        updated = config_store.update(patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    next_prof = updated.profiles.get(updated.active_profile_id)
    next_identity = (
        updated.active_profile_id,
        next_prof.discord_nickname if next_prof else updated.discord_nickname,
        next_prof.discord_avatar_url if next_prof else updated.discord_avatar_url,
        next_prof.discord_avatar_file if next_prof else updated.discord_avatar_file,
    )
    identity_changed = bool(patch.avatar_data or patch.clear_avatar or prev_identity != next_identity)

    discord_sync = None
    if identity_changed:
        discord_sync = await sync_active_character_to_bot(updated, reason="save_all")
    if before.active_profile_id != updated.active_profile_id or identity_changed:
        switched = before.active_profile_id != updated.active_profile_id
        character_director.refresh_active(reset_cooldown=switched)
        if switched:
            character_director.clear_pending_handoff()
            if runtime_state.voice_ear is not None:
                runtime_state.voice_ear.clear_post_tts_action()
        runtime_state.push_agent_state_to_bot()

    if bool(before.sfx_observer_enabled) != bool(updated.sfx_observer_enabled):
        event_notifier.emit_observer_change(
            updated.sfx_observer_enabled,
            actor="Web UI",
            source="web_ui",
        )
        telemetry.emit(
            "SFX",
            f"Passive SFX Observer mode turned {'ON' if updated.sfx_observer_enabled else 'OFF'} via Web UI",
            "INFO",
        )

    telemetry.emit(
        "SYSTEM",
        f"Configuration updated (Char={updated.active_profile_id}, Model={updated.active_model_profile_id} [{updated.llm_provider}/{updated.llm_model}], TTS={updated.tts_provider}/{updated.tts_voice}, GoogleTier={updated.google_api_tier})",
        "INFO",
        {
            "wake_phrases": updated.wake_phrases,
            "wake_acknowledgments": updated.wake_acknowledgments,
            "sleep_phrases": updated.sleep_phrases,
            "google_api_tier": updated.google_api_tier,
        },
    )
    return {
        "status": "saved",
        "config": config_store.get_public_dict(),
        "discord_sync": discord_sync,
    }


@router.post("/api/keys")
async def upsert_provider_api_key(req: ApiKeyUpsertRequest):
    try:
        config_store.set_api_key(req.provider, req.api_key)
        runtime_state.llm_health_cache.clear()
        telemetry.emit("SYSTEM", f"Saved API key for provider '{req.provider.lower().strip()}'", "INFO")
        return {"status": "saved", "config": config_store.get_public_dict()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/keys/{provider}")
async def delete_provider_api_key(provider: str):
    try:
        config_store.delete_api_key(provider)
        runtime_state.llm_health_cache.clear()
        telemetry.emit("SYSTEM", f"Removed API key for provider '{provider.lower().strip()}'", "WARN")
        return {"status": "deleted", "config": config_store.get_public_dict()}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
