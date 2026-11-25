import base64
import json
import random
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from app import runtime_state
from app.adapters import get_stt_adapter, get_tts_adapter
from app.config import config_store
from app.phrase_matcher import match_sleep_phrase, match_wake_phrase
from app.schemas import ChatTestRequest
from app.telemetry import telemetry
from app.turn_engine import iterate_agent_turn, trigger_interrupt_now

router = APIRouter()


@router.post("/api/interrupt")
async def interrupt_active_response():
    await trigger_interrupt_now()
    return {"status": "interrupted"}


@router.post("/api/wake")
async def wake_agent_manually():
    if runtime_state.voice_ear and runtime_state.voice_ear.is_transcription_muted():
        raise HTTPException(
            status_code=409,
            detail="Transcription is muted (/mute). Resume listening (/listen) before waking.",
        )
    if runtime_state.voice_ear:
        runtime_state.voice_ear.open_global_conversation()
    telemetry.emit("SYSTEM", "Session opened manually via Console Wake button", "INFO")
    return {"status": "awake"}


@router.post("/api/sleep")
async def put_agent_to_sleep():
    if runtime_state.voice_ear:
        runtime_state.voice_ear.close_conversation()
    await trigger_interrupt_now()
    telemetry.emit("SYSTEM", "Session closed manually (put to sleep)", "INFO")
    return {"status": "sleeping"}


@router.post("/api/mute")
async def mute_agent_transcription():
    changed = runtime_state.voice_ear.set_transcription_muted(True, source="console") if runtime_state.voice_ear else False
    return {"status": "muted", "transcriptionMuted": True, "changed": changed}


@router.post("/api/listen")
async def resume_agent_transcription():
    changed = runtime_state.voice_ear.set_transcription_muted(False, source="console") if runtime_state.voice_ear else False
    return {"status": "listening", "transcriptionMuted": False, "changed": changed}


@router.post("/api/stt/test")
async def test_stt_audio(request: Request, sample_rate: int = 16000, user_name: str = "User"):
    """Transcribes raw 16kHz 16-bit mono PCM from the Sandbox mic and evaluates wake/sleep rules."""
    pcm_bytes = await request.body()
    if not pcm_bytes or len(pcm_bytes) < 1600:
        raise HTTPException(status_code=400, detail="Audio clip too short to transcribe.")

    cfg = config_store.get()
    stt_adapter = get_stt_adapter(cfg)
    model_used = cfg.whisper_model if cfg.stt_provider == "local" else cfg.stt_model
    dur_sec = round(len(pcm_bytes) / (sample_rate * 2), 2)

    t_start = time.perf_counter()
    try:
        transcript = await stt_adapter.transcribe(pcm_bytes, sample_rate=sample_rate)
    except Exception as exc:
        telemetry.emit("STT", f"Sandbox STT error ({stt_adapter.provider_name}): {exc}", "ERROR")
        raise HTTPException(status_code=502, detail=str(exc))

    stt_ms = round((time.perf_counter() - t_start) * 1000)
    matched_wake, stripped_prompt = match_wake_phrase(transcript, cfg.wake_phrases)
    matched_sleep = match_sleep_phrase(transcript, cfg.sleep_phrases)

    ack_quip = ""
    ack_audio_data = None
    if matched_wake and not stripped_prompt and not matched_sleep:
        acks = [a.strip() for a in cfg.wake_acknowledgments if a.strip()]
        ack_quip = random.choice(acks) if acks else ""
        if ack_quip:
            tts_adapter = get_tts_adapter(cfg)
            if tts_adapter.speaks_server_side and tts_adapter.provider_name != "disabled":
                try:
                    audio_bytes, ext = await tts_adapter.synthesize(ack_quip, cfg.tts_voice)
                    if audio_bytes:
                        b64 = base64.b64encode(audio_bytes).decode("ascii")
                        ack_audio_data = f"data:audio/{ext};base64,{b64}"
                except Exception as exc:
                    telemetry.emit("TTS", f"Sandbox wake-ack TTS failed ({tts_adapter.provider_name}): {exc}", "WARN")

    telemetry.emit(
        "STT",
        f"Sandbox heard [{user_name}] via {stt_adapter.provider_name}/{model_used} ({stt_ms}ms, {dur_sec}s): \"{transcript}\"",
        "INFO",
        {"matched_wake": matched_wake, "matched_sleep": matched_sleep, "stripped_prompt": stripped_prompt},
    )

    return {
        "provider": stt_adapter.provider_name,
        "model": model_used,
        "latency_ms": stt_ms,
        "duration_sec": dur_sec,
        "transcript": transcript,
        "matched_wake": matched_wake,
        "stripped_prompt": stripped_prompt,
        "matched_sleep": matched_sleep,
        "ack_quip": ack_quip,
        "ack_audio_data": ack_audio_data,
        "tts_volume": cfg.tts_volume,
    }


@router.post("/api/chat/stream")
async def stream_chat_turn(req: ChatTestRequest):
    async def event_generator():
        async for ev in iterate_agent_turn(
            req.user_id,
            req.user_name,
            req.prompt,
            req.channel_id,
            force_bot_vc=False,
            allow_bot_relay=bool(req.speak_in_vc),
        ):
            yield f"data: {json.dumps(ev)}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")
