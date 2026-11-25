import asyncio
import time
from typing import Any, Dict, Optional, Tuple

from app.bot_bridge import forward_tts_chunk_to_bot
from app.character_runtime import character_director
from app.gratifications import GratificationManager, gratification_store
from app.reminders import ReminderScheduler, ntp_clock, reminder_store

active_interrupt_event: Optional[asyncio.Event] = None
voice_ear: Optional[Any] = None
last_ambient_sfx_ts: float = 0.0
ambient_sfx_lock = asyncio.Lock()
llm_health_cache: Dict[str, Any] = {}

reminder_scheduler = ReminderScheduler(
    store=reminder_store,
    clock=ntp_clock,
    forward_tts_fn=forward_tts_chunk_to_bot,
)

gratification_manager = GratificationManager(
    store=gratification_store,
    clock=ntp_clock,
    forward_tts_fn=forward_tts_chunk_to_bot,
)


def build_agent_ws_state() -> Dict[str, Any]:
    return character_director.build_ws_state()


def push_agent_state_to_bot() -> None:
    if voice_ear is not None:
        voice_ear.push_agent_state()


def llm_signature(cfg: Any) -> Tuple[str, str, str, bool]:
    provider = (getattr(cfg, "llm_provider", "") or "openai").lower().strip()
    key = getattr(cfg, "openai_api_key", "") if provider == "openai" else getattr(cfg, "custom_api_key", "")
    return (
        provider,
        (getattr(cfg, "llm_base_url", "") or "").strip().rstrip("/"),
        (getattr(cfg, "llm_model", "") or "").strip(),
        bool((key or "").strip()),
    )


def record_llm_probe(
    cfg: Any,
    *,
    ok: bool,
    error: Optional[str] = None,
    model_count: Optional[int] = None,
    latency_ms: Optional[int] = None,
    source: str = "probe",
) -> None:
    llm_health_cache.clear()
    llm_health_cache.update(
        {
            "sig": llm_signature(cfg),
            "ok": ok,
            "mode": "verified",
            "service": "chat",
            "provider": getattr(cfg, "llm_provider", "openai"),
            "modelCount": model_count,
            "latencyMs": latency_ms,
            "error": error,
            "source": source,
            "checkedAt": round(time.time(), 2),
        }
    )


def resolve_llm_health(cfg: Any, adapter: Any) -> Dict[str, Any]:
    passive = adapter.passive_health() if hasattr(adapter, "passive_health") else {
        "ok": True,
        "mode": "passive",
        "service": "chat",
        "provider": getattr(cfg, "llm_provider", "openai"),
        "error": None,
    }
    if not passive.get("ok"):
        return passive
    if llm_health_cache.get("sig") == llm_signature(cfg):
        return {k: v for k, v in llm_health_cache.items() if k != "sig"}
    return passive
