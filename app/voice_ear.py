import asyncio
import json
import logging
import random
import re
import struct
import time
from typing import Any, Callable, Coroutine, Dict, List, Optional

import httpx
import numpy as np
import websockets

from app.adapters import get_stt_adapter
from app.bot_client import bot_client
from app.config import config_store
from app.event_notifier import event_notifier
from app.memory import memory_store
from app.phrase_matcher import (
    is_ignorable_overlap_filler,
    match_sleep_phrase,
    match_wake_phrase,
    normalize_phrase,
)
from app.speech_tracker import (
    BYTES_PER_SAMPLE,
    HEARTBEAT_INTERVAL_SEC,
    MAX_UTTERANCE_SEC,
    MIN_UTTERANCE_SEC,
    MIN_VOICED_FRAMES,
    RMS_SPEECH_THRESHOLD,
    SAMPLE_RATE,
    UserSpeechTracker,
)
from app.telemetry import ear_state, telemetry

logger = logging.getLogger("resonance-ear")

TurnRunner = Callable[[str, str, str, str, bool, Optional[str]], Coroutine[Any, Any, str]]
InterruptRunner = Callable[[], Coroutine[Any, Any, None]]
DirectSpeakRunner = Callable[[str], Coroutine[Any, Any, None]]
AmbientSfxRunner = Callable[[str, str, str], Coroutine[Any, Any, None]]
ControlHandler = Callable[[Dict[str, Any]], Coroutine[Any, Any, Optional[Dict[str, Any]]]]
ConnectedHook = Callable[[], Coroutine[Any, Any, None]]
PostTtsHook = Callable[[], Coroutine[Any, Any, None]]
StateProvider = Callable[[], Dict[str, Any]]

__all__ = [
    "VoiceEarWorker",
    "UserSpeechTracker",
    "match_wake_phrase",
    "match_sleep_phrase",
]


class VoiceEarWorker:
    def __init__(
        self,
        run_turn: TurnRunner,
        trigger_interrupt: InterruptRunner,
        speak_direct: Optional[DirectSpeakRunner] = None,
        evaluate_sfx: Optional[AmbientSfxRunner] = None,
        on_control_message: Optional[ControlHandler] = None,
        on_connected: Optional[ConnectedHook] = None,
        state_provider: Optional[StateProvider] = None,
    ) -> None:
        self._run_turn = run_turn
        self._trigger_interrupt = trigger_interrupt
        self._speak_direct = speak_direct
        self._evaluate_sfx = evaluate_sfx
        self._on_control_message = on_control_message
        self._on_connected = on_connected
        self._state_provider = state_provider
        self._trackers: Dict[str, UserSpeechTracker] = {}

        self._open_sessions: Dict[str, float] = {}
        self._active_speaker_id: Optional[str] = None
        self._is_speaking_tts: bool = False
        self._is_transitioning: bool = False
        self._post_tts_action: Optional[PostTtsHook] = None
        self._last_turn_had_handoff: bool = False
        self._transcription_muted: bool = False
        self._current_tts_context: str = ""
        self._last_bot_reply: str = ""
        self._last_bot_reply_ts: float = 0.0

        self._deferred_utterances: List[Dict[str, Any]] = []
        self._turn_lock = asyncio.Lock()

        self._active_ws: Any = None

        self._ws_connected_ts: float = 0.0
        self._last_packet_ts: float = 0.0
        self._peak_rms_window: float = 0.0
        self._in_flight_stt: int = 0
        self._last_sink_reset_ts: float = 0.0
        self._prev_dave_errors: int = 0
        self._logged_active_users: set[str] = set()
        self._drop_throttle: Dict[str, float] = {}

        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task] = None

    def _emit_stt_drop(
        self,
        key: str,
        drop_type: str,
        message: str,
        *,
        category: str = "STT",
        level: str = "INFO",
        interval: float = 10.0,
    ) -> None:
        ear_state.record_drop(drop_type, message)
        now = time.monotonic()
        if (now - self._drop_throttle.get(key, 0.0)) < interval:
            return
        self._drop_throttle[key] = now
        telemetry.emit(category, message, level)

    def _session_key(self, user_id: str, channel_id: str) -> str:
        cfg = config_store.get()
        if cfg.conversation_scope == "channel":
            return f"channel:{channel_id}"
        return f"user:{user_id}"

    def _has_any_active_session(self, now: Optional[float] = None) -> bool:
        ts = now if now is not None else time.time()
        expired = [k for k, exp in self._open_sessions.items() if exp <= ts]
        for k in expired:
            self._open_sessions.pop(k, None)
        return bool(self._open_sessions)

    def is_conversation_open(self, user_id: str, channel_id: str) -> bool:
        now = time.time()
        if self._open_sessions.get("global", 0.0) > now:
            return True
        key = self._session_key(user_id, channel_id)
        expiry = self._open_sessions.get(key, 0.0)
        if expiry > now:
            return True
        self._open_sessions.pop(key, None)
        return False

    def open_conversation(self, user_id: str, user_name: str, channel_id: str) -> None:
        now = time.time()
        was_awake = self._has_any_active_session(now)

        cfg = config_store.get()
        timeout = max(5, cfg.conversation_timeout_sec)
        until = now + timeout
        key = self._session_key(user_id, channel_id)
        self._open_sessions[key] = until

        label = f"Whole VC ({user_name})" if cfg.conversation_scope == "channel" else user_name
        with ear_state._lock:
            ear_state.conversing_user = label
            ear_state.conversing_until = until

        if not was_awake:
            event_notifier.emit_transcript("state_change", user_name="Resonance", text="", is_awake=True)

    def is_transcription_muted(self) -> bool:
        return self._transcription_muted

    def bind_post_tts_action(self, hook: PostTtsHook) -> None:
        self._post_tts_action = hook

    def clear_post_tts_action(self) -> None:
        self._post_tts_action = None

    def record_bot_utterance(self, text: str) -> None:
        cleaned = (text or "").strip()
        if cleaned:
            self._last_bot_reply = cleaned
            self._last_bot_reply_ts = time.time()

    async def wait_for_playback_end(self) -> None:
        await self._wait_for_bot_playback_end()

    async def run_exclusive_transition(
        self,
        hook: PostTtsHook,
        *,
        target_user_id: Optional[str] = None,
    ) -> None:
        has_deferred = False
        async with self._turn_lock:
            self._is_transitioning = True
            self.set_tts_speaking(True, target_user_id=target_user_id)
            try:
                await hook()
                self._last_turn_had_handoff = True
            except Exception as exc:
                telemetry.emit("SYSTEM", f"Transition failed: {exc}", "ERROR")
            finally:
                self._is_transitioning = False
                self.set_tts_speaking(False)
                has_deferred = bool(self._deferred_utterances)
        if has_deferred:
            asyncio.create_task(self._drain_deferred_utterances())

    def _build_agent_state_payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"transcriptionMuted": self._transcription_muted}
        if self._state_provider is not None:
            try:
                extra = self._state_provider()
                if isinstance(extra, dict):
                    payload.update(extra)
            except Exception:
                pass
        return payload

    def push_agent_state(self) -> None:
        self._schedule_state_sync()

    def _schedule_state_sync(self) -> None:
        ws = self._active_ws
        if ws is None:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._send_ws_json(ws, {
                "type": "agent.state",
                "data": self._build_agent_state_payload(),
            }))
        except RuntimeError:
            pass

    async def _send_ws_json(self, ws: Any, payload: Dict[str, Any]) -> None:
        try:
            await ws.send(json.dumps(payload))
        except Exception:
            pass

    def set_transcription_muted(
        self,
        muted: bool,
        *,
        source: str = "console",
        actor: str = "",
    ) -> bool:
        target = bool(muted)
        changed = self._transcription_muted != target
        self._transcription_muted = target
        with ear_state._lock:
            ear_state.transcription_muted = target

        for tracker in self._trackers.values():
            tracker.pop_utterance()
            tracker.pre_roll.clear()
        self._deferred_utterances.clear()

        if target:
            self.close_conversation(emit_state_event=False)
            if changed:
                who = f" by {actor}" if actor else f" via {source}"
                telemetry.emit(
                    "SYSTEM",
                    f"Transcription muted{who} — STT paused (reminders, join greetings, and SFX remain active)",
                    "INFO",
                )
                event_notifier.emit_mute_change(True, actor=actor or source)
        else:
            self._last_packet_ts = time.time()
            if changed:
                who = f" by {actor}" if actor else f" via {source}"
                telemetry.emit(
                    "SYSTEM",
                    f"Transcription resumed{who} — listening for wake phrases",
                    "INFO",
                )
                event_notifier.emit_mute_change(False, actor=actor or source)

        self._schedule_state_sync()
        return changed

    def open_global_conversation(self) -> bool:
        if self._transcription_muted:
            return False
        now = time.time()
        was_awake = self._has_any_active_session(now)

        cfg = config_store.get()
        timeout = max(5, cfg.conversation_timeout_sec)
        until = now + timeout
        self._open_sessions["global"] = until
        with ear_state._lock:
            ear_state.conversing_user = "Manual Wake (VC)"
            ear_state.conversing_until = until

        if not was_awake:
            event_notifier.emit_transcript("state_change", user_name="Resonance", text="", is_awake=True)
        return True

    def close_conversation(
        self,
        user_id: Optional[str] = None,
        channel_id: str = "default",
        *,
        emit_state_event: bool = True,
    ) -> None:
        was_awake = self._has_any_active_session()
        self._deferred_utterances.clear()
        if user_id:
            self._open_sessions.pop(f"user:{user_id}", None)
            self._open_sessions.pop(f"channel:{channel_id}", None)
            self._open_sessions.pop("global", None)
        else:
            self._open_sessions.clear()

        still_awake = self._has_any_active_session()
        if not still_awake:
            with ear_state._lock:
                ear_state.conversing_user = None
                ear_state.conversing_until = 0.0
            if was_awake and emit_state_event:
                event_notifier.emit_transcript("state_change", user_name="Resonance", text="", is_awake=False)

    def set_tts_speaking(self, speaking: bool, target_user_id: Optional[str] = None) -> None:
        self._is_speaking_tts = speaking
        if speaking and target_user_id:
            self._active_speaker_id = target_user_id
        if not speaking:
            self._current_tts_context = ""
        with ear_state._lock:
            ear_state.speaking_tts = speaking

    def _is_self_echo(self, transcript: str) -> bool:
        if not self._last_bot_reply or (time.time() - self._last_bot_reply_ts) > 10.0:
            return False
        t_words = set(normalize_phrase(transcript).split())
        b_words = set(normalize_phrase(self._last_bot_reply).split())
        if len(t_words) < 3 or not b_words:
            return False
        overlap = len(t_words & b_words) / len(t_words)
        return overlap >= 0.65

    async def _wait_for_bot_playback_end(self) -> None:
        if not bot_client.base_url():
            return

        await asyncio.sleep(0.1)
        deadline = time.time() + 25.0

        async with httpx.AsyncClient(timeout=2.0) as client:
            while time.time() < deadline and self._is_speaking_tts:
                speaking = await bot_client.is_tts_speaking(client=client)
                if speaking is not True:
                    break
                await asyncio.sleep(0.2)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def _ws_url(self) -> str:
        cfg = config_store.get()
        base = cfg.bot_base_url.rstrip("/")
        if base.startswith("https://"):
            ws_base = "wss://" + base[8:]
        elif base.startswith("http://"):
            ws_base = "ws://" + base[7:]
        else:
            ws_base = "ws://" + base

        if cfg.bot_api_key:
            return f"{ws_base}/ws/audio-in?api_key={cfg.bot_api_key}"
        return f"{ws_base}/ws/audio-in"

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            url = self._ws_url()
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                    self._ws_connected_ts = time.time()
                    self._active_ws = ws
                    self._logged_active_users.clear()
                    with ear_state._lock:
                        ear_state.connected = True
                    telemetry.emit("SYSTEM", "Audio-in stream connected (/ws/audio-in)", "INFO")
                    await self._send_ws_json(ws, {
                        "type": "agent.state",
                        "data": self._build_agent_state_payload(),
                    })
                    if self._on_connected is not None:
                        asyncio.create_task(self._run_on_connected())

                    flusher = asyncio.create_task(self._silence_watchdog())
                    heartbeat = asyncio.create_task(self._heartbeat_loop())
                    try:
                        async for message in ws:
                            if isinstance(message, bytes):
                                await self._handle_packet(message)
                            elif isinstance(message, str):
                                asyncio.create_task(self._handle_control_text(ws, message))
                    finally:
                        self._active_ws = None
                        flusher.cancel()
                        heartbeat.cancel()

            except asyncio.CancelledError:
                break
            except websockets.exceptions.ConnectionClosed as exc:
                with ear_state._lock:
                    ear_state.connected = False
                telemetry.emit(
                    "SYSTEM",
                    f"Audio-in stream closed (code={exc.code}, reason='{exc.reason or 'none'}'); reconnecting in 3s...",
                    "WARN",
                )
                await asyncio.sleep(3.0)
            except Exception as exc:
                with ear_state._lock:
                    ear_state.connected = False
                telemetry.emit("SYSTEM", f"Audio-in stream disconnected ({exc}); retrying in 3s...", "WARN")
                await asyncio.sleep(3.0)

        with ear_state._lock:
            ear_state.connected = False

    async def _run_on_connected(self) -> None:
        if self._on_connected is None:
            return
        try:
            await self._on_connected()
        except Exception as exc:
            telemetry.emit("SYSTEM", f"Post-connect sync skipped: {exc}", "DEBUG")

    async def _handle_control_text(self, ws: Any, raw_text: str) -> None:
        try:
            msg = json.loads(raw_text)
        except Exception:
            return
        if not isinstance(msg, dict):
            return

        req_id = msg.get("reqId")
        if self._on_control_message is None:
            if req_id:
                await self._send_ws_json(ws, {"type": "ack", "reqId": req_id, "ok": False, "error": "No control handler"})
            return

        try:
            result = await self._on_control_message(msg)
            if req_id:
                payload = {"type": "ack", "reqId": req_id, "ok": True}
                if isinstance(result, dict):
                    payload.update(result)
                await self._send_ws_json(ws, payload)
        except Exception as exc:
            telemetry.emit("SYSTEM", f"Control event '{msg.get('type')}' error: {exc}", "WARN")
            if req_id:
                await self._send_ws_json(ws, {"type": "ack", "reqId": req_id, "ok": False, "error": str(exc)})

    async def _heartbeat_loop(self) -> None:
        prev_packets = ear_state.packets_received
        while True:
            await asyncio.sleep(HEARTBEAT_INTERVAL_SEC)
            now = time.time()
            uptime_sec = int(now - self._ws_connected_ts) if self._ws_connected_ts else 0
            total_pkts = ear_state.packets_received
            pkt_delta = total_pkts - prev_packets
            prev_packets = total_pkts

            peak_rms = int(self._peak_rms_window)
            self._peak_rms_window = 0.0

            active_in_speech = [t.user_name for t in self._trackers.values() if t.in_speech]
            silent_for = int(now - self._last_packet_ts) if self._last_packet_ts else -1

            health: Optional[Dict[str, Any]] = None
            if bot_client.base_url():
                try:
                    health = await bot_client.get_health(timeout=2.5)
                except Exception:
                    health = None

            vc_connected = bool(health and health.get("ok") and health.get("vcConnected"))
            vc_members = (health.get("vcMembers") or []) if vc_connected else []
            bot_rx_pkts = int(health.get("vcRxPackets") or 0) if vc_connected else 0
            raw_udp_pkts = int(health.get("vcRawUdpRxPackets") or 0) if vc_connected else 0
            transport_errs = int(health.get("vcTransportDecryptErrors") or 0) if vc_connected else 0
            reader_errs = int(health.get("vcReaderErrors") or 0) if vc_connected else 0
            router_errs = int(health.get("vcRouterErrors") or 0) if vc_connected else 0
            unmapped_ssrc = int(health.get("vcUnmappedSsrcDrops") or 0) if vc_connected else 0
            user_none_drops = int(health.get("vcUserNoneDrops") or 0) if vc_connected else 0
            bot_dave_errs = int(health.get("vcDaveErrors") or 0) if vc_connected else 0
            dave_delta = max(0, bot_dave_errs - self._prev_dave_errors)
            self._prev_dave_errors = bot_dave_errs
            vc_listening = health.get("vcListening") if vc_connected else None
            router_alive = health.get("vcRouterAlive") if vc_connected else None
            vc_deaf = bool(health.get("vcDeaf") or health.get("vcSelfDeaf")) if vc_connected else False
            voice_mode = health.get("voiceMode") if vc_connected else None
            dave_ready = health.get("daveReady") if vc_connected else None

            hb_level = "INFO" if vc_connected else "DEBUG"
            vc_diag = (
                f", vc_members={len(vc_members)}, raw_udp={raw_udp_pkts}, bot_rx={bot_rx_pkts}, "
                f"tx_err={int(health.get('vcTxErrors') or 0)}, t_errs={transport_errs}, "
                f"rdr_errs={reader_errs}, rtr_errs={router_errs}, unmapped={unmapped_ssrc}, "
                f"dave_errs={bot_dave_errs}, dave_ready={dave_ready}, deaf={vc_deaf}, "
                f"listening={vc_listening}, router_alive={router_alive}"
                if vc_connected
                else ""
            )
            ear_snap = ear_state.snapshot()
            drop_total = (
                ear_snap["dropsMuted"]
                + ear_snap["dropsTtsBlocked"]
                + ear_snap["dropsBelowRms"]
                + ear_snap["dropsShortUtterance"]
            )
            drop_diag = (
                f", stt_drops={drop_total}(muted={ear_snap['dropsMuted']},tts={ear_snap['dropsTtsBlocked']},"
                f"low_rms={ear_snap['dropsBelowRms']},short={ear_snap['dropsShortUtterance']})"
                if drop_total
                else ""
            )
            telemetry.emit(
                "SYSTEM",
                (
                    f"Audio-in heartbeat (up={uptime_sec}s): +{pkt_delta} pkts (total={total_pkts}), "
                    f"peak_rms={peak_rms}, in_flight_stt={self._in_flight_stt}, "
                    f"muted={self._transcription_muted}, "
                    f"trackers={len(self._trackers)} (speaking={active_in_speech or 'none'})"
                    f"{vc_diag}{drop_diag}"
                ),
                hb_level,
            )

            if self._transcription_muted or not vc_connected or not bot_client.base_url():
                continue

            if vc_deaf:
                self._emit_stt_drop(
                    "bot_vc_deaf",
                    "other",
                    "Bot is deafened in Discord VC (server_deaf or self_deaf) — inbound VC audio is disabled until undeafened",
                    category="VOICE",
                    level="WARN",
                    interval=30.0,
                )
                continue

            immediate_listener_loss = (vc_listening is False) or (router_alive is False)
            min_cooldown = 15.0 if immediate_listener_loss else 45.0
            if (now - self._last_sink_reset_ts) < min_cooldown:
                continue

            stall_reason = ""
            if vc_listening is False:
                stall_reason = "Bot voice_recv sink stopped listening"
            elif router_alive is False:
                stall_reason = "Bot voice_recv router thread stopped"
            elif pkt_delta == 0 and total_pkts > 0 and silent_for >= 30:
                stall_reason = f"Audio-in silent for {silent_for}s"
            elif pkt_delta == 0 and total_pkts == 0 and len(vc_members) > 0 and uptime_sec >= 25:
                if raw_udp_pkts == 0:
                    stall_reason = (
                        f"VC has {len(vc_members)} member(s) but 0 raw UDP packets reached bot "
                        f"(mode={voice_mode or '?'}, dave_ready={dave_ready}) — check Docker/host UDP NAT or firewall"
                    )
                else:
                    stall_reason = (
                        f"Bot received {raw_udp_pkts} raw UDP packets but 0 decoded frames "
                        f"(t_errs={transport_errs}, rdr_errs={reader_errs}, rtr_errs={router_errs}, "
                        f"unmapped={unmapped_ssrc}, user_none={user_none_drops}, dave_errs={bot_dave_errs})"
                    )
            elif pkt_delta > 0 and peak_rms == 0 and dave_delta > 0:
                stall_reason = f"Received {pkt_delta} zero-RMS packets with +{dave_delta} DAVE decrypt errors"

            if stall_reason:
                try:
                    self._last_sink_reset_ts = now
                    telemetry.emit(
                        "SYSTEM",
                        f"{stall_reason} — requesting Bot listener cycle...",
                        "WARN",
                    )
                    ok, status_code = await bot_client.reset_voice_listener()
                    if ok:
                        telemetry.emit("SYSTEM", "Audio-in listener cycle succeeded", "INFO")
                    else:
                        telemetry.emit(
                            "SYSTEM",
                            f"Audio-in listener cycle returned HTTP {status_code}",
                            "WARN",
                        )
                except Exception as exc:
                    telemetry.emit("SYSTEM", f"Audio-in stall check failed: {exc}", "WARN")

    async def _silence_watchdog(self) -> None:
        while True:
            await asyncio.sleep(0.1)
            cfg = config_store.get()
            cutoff_sec = max(0.2, cfg.vad_silence_ms / 1000.0)
            now = time.time()

            if (
                not self._is_speaking_tts
                and not self._is_transitioning
                and self._open_sessions
                and not self._has_any_active_session(now)
            ):
                with ear_state._lock:
                    ear_state.conversing_user = None
                    ear_state.conversing_until = 0.0
                telemetry.emit(
                    "SYSTEM",
                    f"Session auto-slept after {cfg.conversation_timeout_sec}s of silence",
                    "INFO",
                )
                event_notifier.emit_transcript("state_change", user_name="Resonance", text="", is_awake=False, detail="inactivity timeout")

            if self._transcription_muted:
                continue

            for tracker in list(self._trackers.values()):
                if tracker.in_speech and (now - tracker.last_voice_ts) >= cutoff_sec:
                    chunks, vf = tracker.pop_utterance()
                    asyncio.create_task(self._process_utterance(tracker, chunks, vf))

    async def _handle_packet(self, payload: bytes) -> None:
        if len(payload) < 8:
            return
        header_len = struct.unpack(">I", payload[:4])[0]
        if len(payload) < 4 + header_len:
            return

        meta = json.loads(payload[4 : 4 + header_len].decode("utf-8"))
        pcm = payload[4 + header_len :]
        if not pcm:
            return

        user_id = meta["userId"]
        user_name = meta["userName"]
        channel_id = meta.get("channelId", "default")
        avatar_url = meta.get("avatarUrl", "")
        now = time.time()
        self._last_packet_ts = now

        with ear_state._lock:
            ear_state.packets_received += 1
            ear_state.last_speaker = user_name

        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
        if rms > self._peak_rms_window:
            self._peak_rms_window = rms

        if user_id not in self._logged_active_users and not self._transcription_muted:
            self._logged_active_users.add(user_id)
            telemetry.emit(
                "VOICE",
                f"Audio-in receiving VC audio from {user_name} (rms={int(rms)})",
                "INFO",
            )

        if rms >= RMS_SPEECH_THRESHOLD:
            with ear_state._lock:
                ear_state.last_vc_voice_ts = now

        if self._transcription_muted:
            if rms >= RMS_SPEECH_THRESHOLD:
                self._emit_stt_drop(
                    f"muted:{user_id}",
                    "muted",
                    f"Dropped speech from {user_name} (rms={int(rms)}): transcription is muted (use /listen to resume)",
                    interval=15.0,
                )
            return

        cfg = config_store.get()

        if self._is_speaking_tts and not self._is_transitioning:
            if not cfg.barge_in_enabled:
                if rms >= RMS_SPEECH_THRESHOLD:
                    self._emit_stt_drop(
                        f"tts_barge_disabled:{user_id}",
                        "tts_blocked",
                        f"Ignored speech from {user_name} (rms={int(rms)}) while TTS is speaking (barge-in disabled)",
                        interval=8.0,
                    )
                return
            if cfg.barge_in_mode == "speaker_only" and user_id != self._active_speaker_id:
                if rms >= RMS_SPEECH_THRESHOLD:
                    self._emit_stt_drop(
                        f"tts_speaker_only:{user_id}",
                        "tts_blocked",
                        f"Ignored speech from {user_name} (rms={int(rms)}) while TTS is speaking (barge_in_mode=speaker_only)",
                        interval=8.0,
                    )
                return

        tracker = self._trackers.get(user_id)
        if tracker is None:
            tracker = UserSpeechTracker(user_id, user_name, channel_id, avatar_url=avatar_url)
            self._trackers[user_id] = tracker
        else:
            tracker.user_name = user_name
            tracker.channel_id = channel_id
            if avatar_url:
                tracker.avatar_url = avatar_url

        if rms >= RMS_SPEECH_THRESHOLD:
            if not tracker.in_speech:
                tracker.in_speech = True
                tracker.voiced_frames = 0
                tracker.speech_start_ts = now
                tracker.barge_in_fired = False
                tracker.active_chunks = list(tracker.pre_roll)
            tracker.voiced_frames += 1
            tracker.active_chunks.append(pcm)
            tracker.last_voice_ts = now

            hold_sec = max(0.25, cfg.barge_in_hold_ms / 1000.0)
            if (
                cfg.barge_in_enabled
                and cfg.barge_in_mode in ("any", "speaker_only")
                and self._is_speaking_tts
                and not tracker.barge_in_fired
                and rms >= float(cfg.barge_in_rms)
                and (now - tracker.speech_start_ts) >= hold_sec
            ):
                allowed = cfg.barge_in_mode == "any" or user_id == self._active_speaker_id
                if allowed:
                    tracker.barge_in_fired = True
                    self.set_tts_speaking(False)
                    telemetry.emit(
                        "STT",
                        f"Barge-in by {user_name} (mode={cfg.barge_in_mode}, rms={int(rms)})",
                        "WARN",
                    )
                    await self._trigger_interrupt()

            total_bytes = sum(len(c) for c in tracker.active_chunks)
            if (total_bytes / (SAMPLE_RATE * BYTES_PER_SAMPLE)) >= MAX_UTTERANCE_SEC:
                chunks, vf = tracker.pop_utterance()
                asyncio.create_task(self._process_utterance(tracker, chunks, vf))
        else:
            if not tracker.in_speech and rms >= 250.0:
                self._emit_stt_drop(
                    f"below_rms:{user_id}",
                    "below_rms",
                    f"VC audio from {user_name} below VAD gate (rms={int(rms)} < threshold={int(RMS_SPEECH_THRESHOLD)}); mic gain may be low",
                    interval=12.0,
                )
            tracker.pre_roll.append(pcm)
            if tracker.in_speech:
                tracker.active_chunks.append(pcm)
                cutoff_sec = max(0.2, cfg.vad_silence_ms / 1000.0)
                if (now - tracker.last_voice_ts) >= cutoff_sec:
                    chunks, vf = tracker.pop_utterance()
                    asyncio.create_task(self._process_utterance(tracker, chunks, vf))

    async def _process_utterance(self, tracker: UserSpeechTracker, chunks: List[bytes], voiced_frames: int) -> None:
        if self._transcription_muted:
            return
        channel_id = tracker.channel_id

        pcm_bytes = b"".join(chunks)
        dur_sec = len(pcm_bytes) / (SAMPLE_RATE * BYTES_PER_SAMPLE)
        if dur_sec < MIN_UTTERANCE_SEC or voiced_frames < MIN_VOICED_FRAMES:
            self._emit_stt_drop(
                f"short_utt:{tracker.user_id}",
                "short_utterance",
                f"Ignored short clip from {tracker.user_name} (dur={dur_sec:.2f}s < {MIN_UTTERANCE_SEC:.2f}s or voiced={voiced_frames} < {MIN_VOICED_FRAMES})",
                interval=6.0,
            )
            return

        cfg = config_store.get()
        stt_adapter = get_stt_adapter(cfg)

        self._in_flight_stt += 1
        t_stt = time.perf_counter()
        try:
            transcript = await asyncio.wait_for(
                stt_adapter.transcribe(pcm_bytes, sample_rate=SAMPLE_RATE),
                timeout=15.0,
            )
            stt_ms = round((time.perf_counter() - t_stt) * 1000)
            if stt_ms > 4000:
                telemetry.emit(
                    "STT",
                    f"Slow transcription for {tracker.user_name}: {stt_ms}ms ({dur_sec:.1f}s audio)",
                    "WARN",
                )
        except asyncio.TimeoutError:
            telemetry.emit(
                "STT",
                f"Transcription timed out (>15s) for {tracker.user_name} ({dur_sec:.1f}s audio)",
                "ERROR",
            )
            return
        except Exception as exc:
            telemetry.emit("STT", f"Transcription error ({stt_adapter.provider_name}): {exc}", "ERROR")
            return
        finally:
            self._in_flight_stt = max(0, self._in_flight_stt - 1)

        if not transcript:
            self._emit_stt_drop(
                f"empty_stt:{tracker.user_id}",
                "empty_stt",
                f"STT ({stt_adapter.provider_name}) returned empty transcript for {tracker.user_name} ({dur_sec:.2f}s, {voiced_frames} voiced frames)",
                interval=6.0,
            )
            return

        if not re.search(r"[a-zA-Z]", transcript):
            telemetry.emit(
                "STT",
                f"Ignored non-English noise [{tracker.user_name}]: \"{transcript}\"",
                "DEBUG",
            )
            return

        if self._is_self_echo(transcript):
            telemetry.emit(
                "STT",
                f"Ignored speaker echo [{tracker.user_name}]: \"{transcript}\"",
                "DEBUG",
            )
            return

        convo_open = self.is_conversation_open(tracker.user_id, channel_id)
        matched_wake, stripped_prompt = match_wake_phrase(transcript, cfg.wake_phrases)
        matched_sleep = match_sleep_phrase(transcript, cfg.sleep_phrases)

        letters_only = re.sub(r"[^a-zA-Z]", "", transcript)
        min_letters = 2 if convo_open else 4
        if not matched_wake and not matched_sleep and len(letters_only) < min_letters and " " not in transcript.strip():
            telemetry.emit(
                "STT",
                f"Ignored short noise token [{tracker.user_name}]: \"{transcript}\"",
                "DEBUG",
            )
            return

        with ear_state._lock:
            ear_state.last_transcript = f"{tracker.user_name}: {transcript}"

        event_notifier.emit_transcript(
            msg_type="user_speech",
            user_name=tracker.user_name,
            text=transcript,
            is_awake=(matched_wake or convo_open),
            avatar_url=tracker.avatar_url,
            user_id=tracker.user_id,
        )

        if matched_sleep:
            self.close_conversation(tracker.user_id, channel_id)
            if self._is_speaking_tts:
                await self._trigger_interrupt()
            telemetry.emit(
                "SYSTEM",
                f"Session closed by {tracker.user_name} (sleep phrase: \"{transcript}\")",
                "INFO",
            )
            return

        if matched_wake:
            if self._is_speaking_tts and cfg.barge_in_enabled:
                self._deferred_utterances.clear()
                await self._trigger_interrupt()

            self.open_conversation(tracker.user_id, tracker.user_name, channel_id)

            if not stripped_prompt:
                acks = [a.strip() for a in cfg.wake_acknowledgments if a.strip()]
                quip = random.choice(acks) if acks else ""
                telemetry.emit(
                    "SYSTEM",
                    f"Session opened by {tracker.user_name} (ack=\"{quip or 'silent'}\")",
                    "INFO",
                    {"transcript": transcript},
                )
                if quip and self._speak_direct:
                    asyncio.create_task(
                        self._execute_wake_ack(tracker.user_id, tracker.user_name, quip, channel_id)
                    )
                return

            telemetry.emit(
                "STT",
                f"Heard wake [{tracker.user_name}]: \"{stripped_prompt}\"",
                "INFO",
                {"raw_transcript": transcript},
            )
            asyncio.create_task(
                self._execute_voice_reply(tracker.user_id, tracker.user_name, stripped_prompt, channel_id)
            )
            return

        if convo_open:
            if self._is_transitioning or (self._is_speaking_tts and cfg.barge_in_mode == "wake_word"):
                self._deferred_utterances.append(
                    {
                        "user_id": tracker.user_id,
                        "user_name": tracker.user_name,
                        "channel_id": channel_id,
                        "text": transcript,
                        "while_res_said": self._current_tts_context or self._last_bot_reply,
                        "during_transition": self._is_transitioning,
                        "ts": time.time(),
                    }
                )
                telemetry.emit(
                    "STT",
                    f"Queued {'transition ' if self._is_transitioning else ''}overlap [{tracker.user_name}]: \"{transcript}\"",
                    "INFO",
                )
                return

            self.open_conversation(tracker.user_id, tracker.user_name, channel_id)
            telemetry.emit(
                "STT",
                f"Heard [{tracker.user_name}]: \"{transcript}\"",
                "INFO",
            )
            asyncio.create_task(
                self._execute_voice_reply(tracker.user_id, tracker.user_name, transcript, channel_id)
            )
            return

        telemetry.emit(
            "STT",
            f"Heard (sleeping) [{tracker.user_name}]: \"{transcript}\"",
            "DEBUG",
        )
        if cfg.include_ambient_context:
            memory_store.add_turn(
                tracker.user_id,
                tracker.user_name,
                "user",
                transcript,
                channel_id=channel_id,
                is_ambient=True,
            )

        if cfg.sfx_observer_enabled and self._evaluate_sfx:
            asyncio.create_task(
                self._evaluate_sfx(tracker.user_name, transcript, channel_id)
            )

    async def _drain_deferred_utterances(self) -> None:
        if not self._deferred_utterances:
            return

        raw_batch = list(self._deferred_utterances)
        self._deferred_utterances.clear()
        had_handoff = self._last_turn_had_handoff
        self._last_turn_had_handoff = False

        batch = [item for item in raw_batch if not is_ignorable_overlap_filler(item.get("text", ""))]
        if not batch:
            telemetry.emit(
                "STT",
                f"Dropped {len(raw_batch)} filler overlap utterance(s) without waking LLM",
                "DEBUG",
            )
            return

        last_item = batch[-1]
        user_id = last_item["user_id"]
        user_name = last_item["user_name"]
        channel_id = last_item["channel_id"]

        if not self.is_conversation_open(user_id, channel_id):
            return

        combined_lines = []
        for item in batch:
            speaker = item["user_name"]
            txt = item["text"]
            combined_lines.append(f"[{speaker}]: {txt}" if len(batch) > 1 else txt)

        merged_prompt = "\n".join(combined_lines)
        while_saying = last_item.get("while_res_said", "")
        if had_handoff or any(item.get("during_transition") for item in batch):
            phase_desc = "while the previous character was signing off and handing over to you"
        else:
            phase_desc = f'while you were finishing saying "{while_saying}"'

        overlap_note = (
            f"The following VC chatter was captured {phase_desc}. "
            "Be strict and selective: ignore casual side-chatter between friends, filler comments, laughs, "
            "or background remarks not clearly aimed at you. "
            "ONLY respond if a speaker clearly asked you a direct question, gave you an explicit command, "
            "or directly addressed/provoked you. "
            "If it does not genuinely warrant a reply, output ONLY the exact token [SKIP] and nothing else."
        )

        telemetry.emit(
            "STT",
            f"Evaluating {len(batch)} overlapping utterance(s) [{user_name}]: \"{merged_prompt}\"",
            "INFO",
        )
        await self._execute_voice_reply(
            user_id,
            user_name,
            merged_prompt,
            channel_id,
            overlap_context=overlap_note,
        )

    async def _execute_wake_ack(
        self, user_id: str, user_name: str, quip: str, channel_id: str
    ) -> None:
        has_deferred = False
        async with self._turn_lock:
            self.set_tts_speaking(True, target_user_id=user_id)
            self._current_tts_context = quip
            try:
                self._last_bot_reply = quip
                self._last_bot_reply_ts = time.time()
                event_notifier.emit_transcript("agent_reply", user_name="Resonance", text=quip)
                if self._speak_direct:
                    await self._speak_direct(quip)
                await self._wait_for_bot_playback_end()
            finally:
                self.set_tts_speaking(False)
                if self.is_conversation_open(user_id, channel_id):
                    self.open_conversation(user_id, user_name, channel_id)
                has_deferred = bool(self._deferred_utterances)
        if has_deferred:
            asyncio.create_task(self._drain_deferred_utterances())

    async def _execute_voice_reply(
        self,
        user_id: str,
        user_name: str,
        prompt: str,
        channel_id: str,
        overlap_context: Optional[str] = None,
    ) -> None:
        has_deferred = False
        async with self._turn_lock:
            self.set_tts_speaking(True, target_user_id=user_id)
            self._current_tts_context = prompt
            self._post_tts_action = None
            self._last_turn_had_handoff = False
            try:
                reply = await self._run_turn(user_id, user_name, prompt, channel_id, True, overlap_context)
                if reply:
                    self._last_bot_reply = reply
                    self._last_bot_reply_ts = time.time()
                await self._wait_for_bot_playback_end()
            finally:
                hook = self._post_tts_action
                self._post_tts_action = None
                if hook is not None:
                    self._is_transitioning = True
                    self.set_tts_speaking(True, target_user_id=user_id)
                    try:
                        await hook()
                        self._last_turn_had_handoff = True
                    except Exception as exc:
                        telemetry.emit("SYSTEM", f"Post-TTS transition failed: {exc}", "ERROR")
                    finally:
                        self._is_transitioning = False

                self.set_tts_speaking(False)
                if self.is_conversation_open(user_id, channel_id):
                    self.open_conversation(user_id, user_name, channel_id)
                has_deferred = bool(self._deferred_utterances)
        if has_deferred:
            asyncio.create_task(self._drain_deferred_utterances())