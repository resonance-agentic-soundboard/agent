import asyncio
import logging
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Set
from pydantic import BaseModel

from app.extensions import agent_extensions

_telemetry_logger = logging.getLogger("resonance-agent.telemetry")


class LogEvent(BaseModel):
    id: int
    ts: float
    level: str = "INFO"       # INFO | WARN | ERROR | DEBUG
    category: str = "SYSTEM"  # SYSTEM | STT | LLM | TTS | SFX | REMINDER | GRATIFICATION | MEMORY
    message: str
    meta: Optional[Dict[str, Any]] = None


class EarTelemetry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.connected: bool = False
        self.packets_received: int = 0
        self.last_speaker: Optional[str] = None
        self.last_transcript: Optional[str] = None
        self.conversing_user: Optional[str] = None
        self.conversing_until: float = 0.0
        self.speaking_tts: bool = False
        self.transcription_muted: bool = False
        self.last_vc_voice_ts: float = 0.0
        self.drops_muted: int = 0
        self.drops_tts_blocked: int = 0
        self.drops_below_rms: int = 0
        self.drops_short_utterance: int = 0
        self.last_drop_reason: Optional[str] = None
        self.last_drop_ts: float = 0.0

    def record_drop(self, drop_type: str, detail: str) -> None:
        now = time.time()
        with self._lock:
            if drop_type == "muted":
                self.drops_muted += 1
            elif drop_type == "tts_blocked":
                self.drops_tts_blocked += 1
            elif drop_type == "below_rms":
                self.drops_below_rms += 1
            elif drop_type == "short_utterance":
                self.drops_short_utterance += 1
            self.last_drop_reason = detail[:240]
            self.last_drop_ts = now

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            active = (not self.transcription_muted) and (self.conversing_until > now)
            return {
                "connected": self.connected,
                "packetsReceived": self.packets_received,
                "lastSpeaker": self.last_speaker,
                "lastTranscript": self.last_transcript,
                "conversingUser": self.conversing_user if active else None,
                "conversingRemainingSec": max(0.0, round(self.conversing_until - now, 1)) if active else 0.0,
                "speakingTts": self.speaking_tts,
                "transcriptionMuted": self.transcription_muted,
                "lastVcVoiceTs": self.last_vc_voice_ts,
                "dropsMuted": self.drops_muted,
                "dropsTtsBlocked": self.drops_tts_blocked,
                "dropsBelowRms": self.drops_below_rms,
                "dropsShortUtterance": self.drops_short_utterance,
                "lastDropReason": self.last_drop_reason,
                "lastDropTs": self.last_drop_ts,
            }


class TelemetryStore:
    def __init__(self, max_events: int = 2000) -> None:
        self._lock = threading.Lock()
        self._events: Deque[Dict[str, Any]] = deque(maxlen=max_events)
        self._counter: int = 0
        self._subscribers: Set[asyncio.Queue] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @staticmethod
    def _push_ring(q: asyncio.Queue, ev: Dict[str, Any]) -> None:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            q.put_nowait(ev)
        except asyncio.QueueFull:
            pass

    def emit(
        self,
        category: str,
        message: str,
        level: str = "INFO",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        lvl = level.upper()
        cat = category.upper()
        raw_ev = LogEvent(
            id=0,
            ts=time.time(),
            level=lvl,
            category=cat,
            message=message,
            meta=meta,
        ).model_dump()
        filtered = agent_extensions.filter_telemetry_event(raw_ev)
        if filtered is None:
            return raw_ev

        final_lvl = str(filtered.get("level") or lvl).upper()
        final_cat = str(filtered.get("category") or cat).upper()
        final_msg = str(filtered.get("message") or message)
        final_meta = filtered.get("meta")

        with self._lock:
            self._counter += 1
            ev = {
                "id": self._counter,
                "ts": float(filtered.get("ts") or raw_ev["ts"]),
                "level": final_lvl,
                "category": final_cat,
                "message": final_msg,
                "meta": final_meta,
            }
            self._events.append(ev)
            subs = list(self._subscribers)

        if final_lvl == "ERROR":
            _telemetry_logger.error("[%s] %s", final_cat, final_msg)
        elif final_lvl == "WARN":
            _telemetry_logger.warning("[%s] %s", final_cat, final_msg)
        elif final_lvl == "INFO":
            _telemetry_logger.info("[%s] %s", final_cat, final_msg)

        if self._loop and subs:
            for q in subs:
                try:
                    self._loop.call_soon_threadsafe(self._push_ring, q, ev)
                except Exception:
                    pass
        return ev

    def recent(self, limit: int = 500) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._events)
        return items[-max(1, min(limit, 2000)):]

    def clear(self) -> None:
        with self._lock:
            self._events.clear()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers.discard(q)


ear_state = EarTelemetry()
telemetry = TelemetryStore()