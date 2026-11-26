import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app import runtime_state
from app.bot_bridge import sync_character_on_bot_reconnect
from app.config import config_store
from app.db import DATA_DIR
from app.event_notifier import event_notifier
from app.extensions import agent_extensions
from app.gratifications import gratification_store
from app.memory import memory_store
from app.routers import ALL_ROUTERS
from app.telemetry import ear_state, telemetry
from app.turn_engine import (
    evaluate_ambient_sfx,
    handle_bot_control_message,
    iterate_agent_turn,
    run_voice_turn,
    speak_direct_vc,
    trigger_interrupt_now,
)
from app.voice_ear import VoiceEarWorker

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("resonance-agent")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    telemetry.set_loop(asyncio.get_running_loop())
    cfg = config_store.get()
    recovered = gratification_store.recover_stuck_delivering()
    if recovered:
        telemetry.emit("GRATIFICATION", f"Recovered {recovered} interrupted greeting(s) back to pending", "INFO")
    telemetry.emit(
        "SYSTEM",
        f"Resonance Agent started (Char={cfg.active_profile_id}, Model={cfg.active_model_profile_id} [{cfg.llm_provider}/{cfg.llm_model}], TTS={cfg.tts_provider}/{cfg.tts_voice})",
    )
    runtime_state.reminder_scheduler.start()
    event_notifier.start()
    runtime_state.voice_ear = VoiceEarWorker(
        run_turn=run_voice_turn,
        trigger_interrupt=trigger_interrupt_now,
        speak_direct=speak_direct_vc,
        evaluate_sfx=evaluate_ambient_sfx,
        on_control_message=handle_bot_control_message,
        on_connected=sync_character_on_bot_reconnect,
        state_provider=runtime_state.build_agent_ws_state,
    )
    runtime_state.voice_ear.start()
    yield
    if runtime_state.voice_ear:
        await runtime_state.voice_ear.stop()
    await runtime_state.gratification_manager.stop()
    await event_notifier.stop()
    await runtime_state.reminder_scheduler.stop()


app = FastAPI(title="Resonance LLM & Voice Agent", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

for router in ALL_ROUTERS:
    app.include_router(router)

agent_extensions.bind_fastapi_app(
    app,
    {
        "config_store": config_store,
        "memory_store": memory_store,
        "telemetry": telemetry,
        "ear_state": ear_state,
        "runtime_state": runtime_state,
        "data_dir": DATA_DIR,
    },
)
if agent_extensions.get_memory_backend() is not None:
    memory_store.set_delegate(agent_extensions.get_memory_backend())

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")

__all__ = ["app", "iterate_agent_turn", "run_voice_turn", "trigger_interrupt_now"]