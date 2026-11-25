from typing import Any, Dict, List, Tuple

from app.bot_client import bot_client
from app.config import config_store
from app.telemetry import telemetry


async def fetch_bot_manifest() -> List[Dict[str, Any]]:
    return await bot_client.fetch_manifest()


def filter_allowed_sounds(sounds: List[Dict[str, Any]], cfg: Any) -> List[Dict[str, Any]]:
    allowed_profs = {p.strip().lower() for p in (getattr(cfg, "sfx_allowed_profiles", None) or []) if p.strip()}
    allowed_cats = {c.strip().lower() for c in (getattr(cfg, "sfx_allowed_categories", None) or []) if c.strip()}
    if not allowed_profs and not allowed_cats:
        return sounds

    filtered: List[Dict[str, Any]] = []
    for s in sounds:
        cat_ok = True
        if allowed_cats:
            s_cat = str(s.get("category", "General")).strip().lower()
            cat_ok = s_cat in allowed_cats

        prof_ok = True
        if allowed_profs:
            s_profs = [str(p).strip().lower() for p in (s.get("profiles") or ["*"])]
            prof_ok = ("*" in s_profs) or bool(allowed_profs & set(s_profs))

        if cat_ok and prof_ok:
            filtered.append(s)
    return filtered


async def trigger_bot_sound(sound_id: str) -> Dict[str, Any]:
    return await bot_client.play_sound(sound_id, stack_mode=True)


async def forward_tts_chunk_to_bot(audio_bytes: bytes, ext: str, volume: float) -> Tuple[bool, str]:
    return await bot_client.stream_tts_chunk(audio_bytes, ext, volume)


async def sync_active_character_to_bot(cfg: Any, *, reason: str = "save", quiet: bool = False) -> Dict[str, Any]:
    """Pushes the active character's Discord nickname & avatar to Bot Gateway (non-fatal if offline)."""
    pid = getattr(cfg, "active_profile_id", "") or ""
    prof = (getattr(cfg, "profiles", None) or {}).get(pid)
    if prof is None:
        return {"ok": False, "status": "no_profile", "error": "Active character profile not found"}

    avatar_data = None
    if prof.discord_avatar_file:
        try:
            avatar_data = config_store.read_avatar_data_uri(pid)
        except Exception as exc:
            telemetry.emit("SYSTEM", f"Failed to read avatar file for '{prof.name}': {exc}", "WARN")

    avatar_url = "" if avatar_data else (prof.discord_avatar_url or "").strip()
    reset_avatar = not bool(avatar_data or avatar_url)

    result = await bot_client.sync_bot_identity(
        profile_id=pid,
        profile_name=prof.name,
        nickname=prof.discord_nickname or "",
        avatar_data=avatar_data,
        avatar_url=avatar_url or None,
        reset_avatar=reset_avatar,
    )

    if not quiet:
        if result.get("ok"):
            warns = result.get("warnings") or []
            nick_info = result.get("nickname") or {}
            av_info = result.get("avatar") or {}
            summary = f"nick={nick_info.get('status', 'ok')}, avatar={av_info.get('status', 'ok')}"
            if warns:
                telemetry.emit(
                    "SYSTEM",
                    f"Discord identity sync for '{prof.name}' completed with warning(s) ({', '.join(warns)}; {summary})",
                    "WARN",
                )
            else:
                telemetry.emit(
                    "SYSTEM",
                    f"Synced Discord identity for '{prof.name}' ({summary})",
                    "INFO",
                )
        elif result.get("status") in ("bot_offline", "bot_unconfigured", "bot_not_ready"):
            telemetry.emit(
                "SYSTEM",
                f"Character '{prof.name}' saved locally — Bot Gateway unavailable for Discord sync ({result.get('status')})",
                "WARN",
            )
        else:
            telemetry.emit(
                "SYSTEM",
                f"Discord identity sync failed for '{prof.name}': {result.get('error', 'unknown error')}",
                "WARN",
            )

    return result


async def sync_character_on_bot_reconnect() -> None:
    await sync_active_character_to_bot(config_store.get(), reason="reconnect", quiet=True)
