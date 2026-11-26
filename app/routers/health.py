import time
from typing import Optional

from fastapi import APIRouter, HTTPException

from app import runtime_state
from app.adapters import get_chat_adapter, get_tts_adapter, list_adapters
from app.bot_bridge import fetch_bot_manifest
from app.bot_client import bot_client
from app.config import (
    config_store,
    normalize_google_api_tier,
    normalize_tts_model_for_provider,
    normalize_tts_voice_for_provider,
)
from app.extensions import agent_extensions, is_hosted_mode
from app.memory import memory_store
from app.schemas import LlmTestRequest, TtsTestRequest
from app.telemetry import ear_state, telemetry

router = APIRouter()


@router.get("/api/health")
async def health(probe_llm: bool = False):
    cfg = config_store.get()
    adapter = get_chat_adapter(cfg)
    if probe_llm:
        llm_status = await adapter.health_check(probe=True)
        runtime_state.record_llm_probe(
            cfg,
            ok=bool(llm_status.get("ok")),
            error=llm_status.get("error"),
            model_count=llm_status.get("modelCount"),
            latency_ms=llm_status.get("latencyMs"),
            source="probe",
        )
    else:
        llm_status = runtime_state.resolve_llm_health(cfg, adapter)

    bot_status = await bot_client.get_health()

    return {
        "status": "ok",
        "hostedMode": is_hosted_mode(),
        "extensionLoaded": agent_extensions.is_loaded(),
        "provider": cfg.llm_provider,
        "model": cfg.llm_model,
        "activeCharacterId": cfg.active_profile_id,
        "activeModelProfileId": cfg.active_model_profile_id,
        "sfxObserverEnabled": cfg.sfx_observer_enabled,
        "llm": llm_status,
        "bot": bot_status,
        "ear": ear_state.snapshot(),
        "trackedUsers": len(memory_store.list_users()),
    }


@router.post("/api/llm/test")
async def test_llm_connection(req: Optional[LlmTestRequest] = None):
    """Explicit manual probe of the configured LLM provider (never called by background polls)."""
    cfg = config_store.get()
    probe_cfg = cfg.model_copy()
    if req:
        if req.llm_provider:
            probe_cfg.llm_provider = req.llm_provider.strip()
        if req.llm_base_url is not None and req.llm_base_url.strip():
            probe_cfg.llm_base_url = req.llm_base_url.strip()
        if req.llm_model is not None and req.llm_model.strip():
            probe_cfg.llm_model = req.llm_model.strip()

    adapter = get_chat_adapter(probe_cfg)
    result = await adapter.health_check(probe=True)
    if runtime_state.llm_signature(probe_cfg) == runtime_state.llm_signature(cfg):
        runtime_state.record_llm_probe(
            cfg,
            ok=bool(result.get("ok")),
            error=result.get("error"),
            model_count=result.get("modelCount"),
            latency_ms=result.get("latencyMs"),
            source="manual_test",
        )
    if result.get("ok"):
        telemetry.emit(
            "LLM",
            f"Connection test passed for {probe_cfg.llm_provider}/{probe_cfg.llm_model} ({result.get('modelCount', 0)} models in {result.get('latencyMs', 0)}ms)",
            "INFO",
        )
    else:
        telemetry.emit(
            "LLM",
            f"Connection test failed for {probe_cfg.llm_provider}: {result.get('error')}",
            "ERROR",
        )
    return {**result, "model": probe_cfg.llm_model}


@router.post("/api/tts/test")
async def test_tts_connection(req: Optional[TtsTestRequest] = None):
    """Explicit manual probe of the selected TTS provider, model, voice, and API quota."""
    cfg = config_store.get()
    probe_cfg = cfg.model_copy()
    if req:
        if req.tts_provider:
            probe_cfg.tts_provider = req.tts_provider.strip().lower()
        if req.tts_model is not None:
            probe_cfg.tts_model = req.tts_model.strip()
        if req.tts_voice is not None:
            probe_cfg.tts_voice = req.tts_voice.strip()
        if req.tts_style is not None:
            probe_cfg.tts_style = req.tts_style.strip()
        if req.google_api_tier is not None:
            probe_cfg.google_api_tier = normalize_google_api_tier(req.google_api_tier)

    probe_cfg.tts_model = normalize_tts_model_for_provider(probe_cfg.tts_provider, probe_cfg.tts_model)
    probe_cfg.tts_voice = normalize_tts_voice_for_provider(probe_cfg.tts_provider, probe_cfg.tts_voice)
    tts_adapter = get_tts_adapter(probe_cfg)
    tier = getattr(probe_cfg, "google_api_tier", "paid")

    if tts_adapter.provider_name == "disabled":
        return {
            "ok": False,
            "mode": "verified",
            "service": "tts",
            "provider": "disabled",
            "model": "",
            "voice": "",
            "tier": tier,
            "latencyMs": 0,
            "audioBytes": 0,
            "speaksServerSide": False,
            "error": "TTS is set to Disabled; choose Edge, OpenAI, or Google Gemini TTS to test.",
        }

    if not tts_adapter.speaks_server_side:
        return {
            "ok": True,
            "mode": "verified",
            "service": "tts",
            "provider": tts_adapter.provider_name,
            "model": probe_cfg.tts_model,
            "voice": probe_cfg.tts_voice,
            "tier": tier,
            "latencyMs": 0,
            "audioBytes": 0,
            "speaksServerSide": False,
            "error": None,
        }

    started = time.perf_counter()
    total_bytes = 0
    chunk_count = 0
    try:
        async for chunk, _ext in tts_adapter.synthesize_stream("Testing voice.", probe_cfg.tts_voice):
            if chunk:
                total_bytes += len(chunk)
                chunk_count += 1
        latency_ms = int(round((time.perf_counter() - started) * 1000))
        if total_bytes <= 0:
            err = f"{tts_adapter.provider_name} TTS returned empty audio for voice '{probe_cfg.tts_voice}'"
            telemetry.emit("TTS", f"TTS probe failed: {err}", "ERROR")
            return {
                "ok": False,
                "mode": "verified",
                "service": "tts",
                "provider": tts_adapter.provider_name,
                "model": probe_cfg.tts_model,
                "voice": probe_cfg.tts_voice,
                "tier": tier,
                "latencyMs": latency_ms,
                "audioBytes": 0,
                "speaksServerSide": True,
                "error": err,
            }
        telemetry.emit(
            "TTS",
            f"TTS probe passed ({tts_adapter.provider_name}/{probe_cfg.tts_model or 'default'}, {probe_cfg.tts_voice}): {total_bytes}B in {chunk_count} chunk(s), {latency_ms}ms",
            "INFO",
        )
        return {
            "ok": True,
            "mode": "verified",
            "service": "tts",
            "provider": tts_adapter.provider_name,
            "model": probe_cfg.tts_model,
            "voice": probe_cfg.tts_voice,
            "tier": tier,
            "latencyMs": latency_ms,
            "audioBytes": total_bytes,
            "chunkCount": chunk_count,
            "speaksServerSide": True,
            "error": None,
        }
    except Exception as exc:
        latency_ms = int(round((time.perf_counter() - started) * 1000))
        err = str(exc)
        telemetry.emit("TTS", f"TTS probe failed ({tts_adapter.provider_name}): {err}", "ERROR")
        return {
            "ok": False,
            "mode": "verified",
            "service": "tts",
            "provider": tts_adapter.provider_name,
            "model": probe_cfg.tts_model,
            "voice": probe_cfg.tts_voice,
            "tier": tier,
            "latencyMs": latency_ms,
            "audioBytes": total_bytes,
            "speaksServerSide": True,
            "error": err,
        }


@router.get("/api/models")
async def list_provider_models():
    cfg = config_store.get()
    adapter = get_chat_adapter(cfg)
    started = time.monotonic()
    try:
        models = await adapter.list_models()
        latency_ms = int(round((time.monotonic() - started) * 1000))
        runtime_state.record_llm_probe(cfg, ok=True, model_count=len(models), latency_ms=latency_ms, source="models")
        telemetry.emit("LLM", f"Fetched {len(models)} models from {cfg.llm_provider}", "INFO")
        return {"provider": cfg.llm_provider, "models": models}
    except Exception as exc:
        latency_ms = int(round((time.monotonic() - started) * 1000))
        runtime_state.record_llm_probe(cfg, ok=False, error=str(exc), latency_ms=latency_ms, source="models")
        telemetry.emit("LLM", f"Failed to fetch models from {cfg.llm_provider}: {exc}", "ERROR")
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/api/tts/voices")
async def list_tts_voices(provider: Optional[str] = None):
    cfg = config_store.get()
    tts_adapter = get_tts_adapter(cfg, provider_override=provider)
    voices = await tts_adapter.list_voices()
    return {
        "provider": tts_adapter.provider_name,
        "speaks_server_side": tts_adapter.speaks_server_side,
        "voices": [v.model_dump() for v in voices],
    }


@router.get("/api/adapters")
async def list_registered_adapters(service: Optional[str] = None):
    try:
        return {"services": list_adapters(service)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/api/soundboard/facets")
async def get_soundboard_facets():
    sounds = await fetch_bot_manifest()
    profiles = sorted(
        {
            str(p).strip()
            for s in sounds
            for p in (s.get("profiles") or [])
            if str(p).strip() and str(p).strip() != "*"
        }
    )
    categories = sorted(
        {
            str(s.get("category", "General")).strip()
            for s in sounds
            if str(s.get("category", "")).strip()
        }
    )
    return {"profiles": profiles, "categories": categories, "total_sounds": len(sounds)}
