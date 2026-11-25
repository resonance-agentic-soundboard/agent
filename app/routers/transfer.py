from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException

from app import runtime_state
from app.bot_bridge import sync_active_character_to_bot
from app.character_runtime import character_director
from app.config import config_store
from app.event_notifier import event_notifier
from app.gratifications import gratification_store
from app.memory import memory_store
from app.reminders import ntp_clock, reminder_store
from app.schemas import (
    AgentConfigImportRequest,
    CharacterImportRequest,
    ModelProfileImportRequest,
)
from app.telemetry import telemetry

router = APIRouter()


@router.get("/api/export/characters")
async def export_characters_bundle(profile_id: Optional[str] = None):
    try:
        return config_store.export_characters(profile_id=profile_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/import/characters")
async def import_characters_bundle(req: CharacterImportRequest):
    try:
        result = config_store.import_characters(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    discord_sync = None
    if result.get("active_changed"):
        character_director.refresh_active(reset_cooldown=False)
        runtime_state.push_agent_state_to_bot()
        discord_sync = await sync_active_character_to_bot(config_store.get(), reason="import_characters")

    telemetry.emit(
        "SYSTEM",
        f"Imported characters (new={result.get('imported', 0)}, updated={result.get('updated', 0)}, skipped={result.get('skipped', 0)})",
        "INFO",
    )
    return {**result, "discord_sync": discord_sync}


@router.get("/api/export/models")
async def export_models_bundle(model_profile_id: Optional[str] = None):
    try:
        return config_store.export_model_profiles(model_profile_id=model_profile_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/api/import/models")
async def import_models_bundle(req: ModelProfileImportRequest):
    try:
        result = config_store.import_model_profiles(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if result.get("active_changed"):
        runtime_state.llm_health_cache.clear()
    telemetry.emit(
        "SYSTEM",
        f"Imported model profiles (new={result.get('imported', 0)}, updated={result.get('updated', 0)}, skipped={result.get('skipped', 0)})",
        "INFO",
    )
    return result


@router.get("/api/export/config")
async def export_agent_runtime_config(include_secrets: bool = False):
    return config_store.export_runtime_config(include_secrets=include_secrets)


@router.post("/api/import/config")
async def import_agent_runtime_config(req: AgentConfigImportRequest):
    before = config_store.get()
    try:
        result = config_store.import_runtime_config(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    after = config_store.get()
    if bool(before.sfx_observer_enabled) != bool(after.sfx_observer_enabled):
        event_notifier.emit_observer_change(
            after.sfx_observer_enabled,
            actor="Config Import",
            source="import",
        )
        telemetry.emit(
            "SFX",
            f"Passive SFX Observer mode turned {'ON' if after.sfx_observer_enabled else 'OFF'} via Config Import",
            "INFO",
        )

    if result.get("keys_imported", 0) > 0:
        runtime_state.llm_health_cache.clear()
    telemetry.emit(
        "SYSTEM",
        f"Imported Agent config ({len(result.get('updated_fields', []))} fields, secrets_included={bool(req.secrets_included)})",
        "INFO",
    )
    return result


@router.get("/api/export/{section}")
async def export_section(section: str):
    sec = section.lower().strip()
    payload: Dict[str, Any] = {"exported_at_utc": ntp_clock.now_utc(), "section": sec}

    if sec in ("config", "all"):
        payload["config"] = config_store.get_public_dict()
    if sec in ("profiles", "characters", "all"):
        cfg_pub = config_store.get_public_dict()
        payload["profiles"] = cfg_pub.get("profiles", {})
    if sec in ("model_profiles", "models", "all"):
        cfg_pub = config_store.get_public_dict()
        payload["model_profiles"] = cfg_pub.get("model_profiles", {})
    if sec in ("reminders", "all"):
        payload["reminders"] = reminder_store.list_all(limit=1000)
    if sec in ("gratifications", "all"):
        payload["gratifications"] = gratification_store.list_all(limit=1000, now_utc=ntp_clock.now_utc())
    if sec in ("memory", "all"):
        users = memory_store.list_users()
        payload["memory"] = {
            u["user_id"]: memory_store.get_all_for_user(u["user_id"], limit=500) for u in users
        }

    if len(payload) <= 2:
        raise HTTPException(
            status_code=400,
            detail="Unknown section. Use: config, characters, model_profiles, reminders, gratifications, memory, or all.",
        )
    return payload
