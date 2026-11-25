import asyncio
import base64
import json
import logging
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from app.adapters import (
    CanonicalMessage,
    CanonicalRequest,
    SentenceBuffer,
    get_chat_adapter,
    get_tts_adapter,
    plan_tts_chunks,
    prepare_tts_text,
    should_stream_tts_by_sentence,
    supports_inline_vocal_cues,
)
from app.bot_bridge import (
    fetch_bot_manifest,
    filter_allowed_sounds,
    forward_tts_chunk_to_bot,
    sync_active_character_to_bot,
    trigger_bot_sound,
)
from app.bot_client import bot_client
from app.character_runtime import (
    BaseCharacter,
    CharacterRuntimeServices,
    CharacterTransitionContext,
    character_director,
)
from app.config import ConfigUpdate, config_store
from app.event_notifier import event_notifier
from app.gratifications import GRATIFICATION_TOOL_SCHEMA, VC_ANNOUNCEMENT_TOOL_SCHEMA
from app.memory import memory_store
from app.prompt_compiler import user_context_provider
from app.reminders import REMINDER_TOOL_SCHEMAS, ntp_clock, reminder_store
from app.telemetry import telemetry
from app.time_parser import parse_reminder_time_with_fallback
from app.utils import current_time_banner, format_local_dt
from app.web_search import run_web_search
from app import runtime_state

logger = logging.getLogger("resonance-agent.turn")

_SKIP_SENTINEL_RE = re.compile(r"^\[?\s*skip\s*\]?\.?$", re.IGNORECASE)


def build_character_services() -> CharacterRuntimeServices:
    return CharacterRuntimeServices(
        sync_discord_fn=lambda cfg_obj, reason: sync_active_character_to_bot(cfg_obj, reason=reason),
        push_state_fn=runtime_state.push_agent_state_to_bot,
        speak_arrival_fn=generate_and_speak_character_arrival,
    )


async def speak_direct_vc(text: str) -> None:
    """Synthesizes and plays a short wake acknowledgment directly in VC without an LLM call."""
    cfg = config_store.get()
    tts_adapter = get_tts_adapter(cfg)
    if not tts_adapter.speaks_server_side or tts_adapter.provider_name == "disabled":
        return
    try:
        spoken = prepare_tts_text(
            text,
            provider_name=tts_adapter.provider_name,
            model_name=getattr(tts_adapter, "model", cfg.tts_model),
        )
        if not spoken:
            return
        audio_bytes, ext = await tts_adapter.synthesize(spoken, cfg.tts_voice)
        if audio_bytes:
            await forward_tts_chunk_to_bot(audio_bytes, ext, cfg.tts_volume)
    except Exception as exc:
        telemetry.emit("TTS", f"Wake ack TTS failed: {exc}", "WARN")


async def generate_and_speak_character_arrival(
    incoming_char: BaseCharacter,
    instruction: str,
    ctx: CharacterTransitionContext,
) -> Optional[str]:
    cfg = config_store.get()
    adapter = get_chat_adapter(cfg)
    tts_adapter = get_tts_adapter(cfg)

    arrival_text = ""
    try:
        user_ctx = (
            user_context_provider.get_user_context(ctx.user_id, display_name=ctx.user_name)
            if ctx.user_id
            else None
        )
        sys_prompt = incoming_char.compile_prompt(
            cfg,
            user_context=user_ctx,
            extra_runtime_notes=[f"Current local date and time: {current_time_banner(cfg.timezone)}."],
            include_switch_directive=False,
        )
        req = CanonicalRequest(
            messages=[
                CanonicalMessage(role="system", content=sys_prompt),
                CanonicalMessage(role="system", content=instruction),
                CanonicalMessage(
                    role="user",
                    content=f"[{ctx.actor or ctx.user_name or 'User'}]: Greet the voice channel briefly as you take over.",
                    name=ctx.actor or ctx.user_name or "User",
                ),
            ],
            model=cfg.llm_model,
            temperature=cfg.temperature,
            max_tokens=min(120, max(60, int(getattr(cfg, "max_tokens", 120) or 120))),
            tools=None,
        )
        parts: List[str] = []
        async for ev in adapter.stream_chat(req):
            if ev.type == "text" and ev.text:
                parts.append(ev.text)
        candidate = "".join(parts).strip()
        if candidate and not _SKIP_SENTINEL_RE.match(candidate):
            arrival_text = candidate
    except Exception as exc:
        telemetry.emit("LLM", f"Arrival greeting generation fallback ({incoming_char.name}): {exc}", "WARN")

    if not arrival_text:
        arrival_text = incoming_char.fallback_arrival_line()

    if ctx.user_id:
        memory_store.add_turn(
            ctx.user_id,
            incoming_char.name,
            "assistant",
            arrival_text,
            ctx.channel_id or "default",
        )

    event_notifier.emit_transcript("agent_reply", user_name=incoming_char.name, text=arrival_text)
    if runtime_state.voice_ear is not None:
        runtime_state.voice_ear.record_bot_utterance(arrival_text)

    if tts_adapter.speaks_server_side and tts_adapter.provider_name != "disabled":
        try:
            spoken_arrival = prepare_tts_text(
                arrival_text,
                provider_name=tts_adapter.provider_name,
                model_name=getattr(tts_adapter, "model", cfg.tts_model),
            )
            audio_bytes, ext = await tts_adapter.synthesize(spoken_arrival, cfg.tts_voice) if spoken_arrival else (b"", "")
            if audio_bytes:
                await forward_tts_chunk_to_bot(audio_bytes, ext, cfg.tts_volume)
                if runtime_state.voice_ear is not None:
                    await runtime_state.voice_ear.wait_for_playback_end()
        except Exception as exc:
            telemetry.emit("TTS", f"Arrival greeting TTS failed ({incoming_char.name}): {exc}", "WARN")

    telemetry.emit(
        "LLM",
        f"Arrival greeting delivered as '{incoming_char.name}': {arrival_text}",
        "INFO",
    )
    return arrival_text


def build_agent_tools(
    sounds: List[Dict[str, Any]],
    enable_soundboard: bool = True,
    include_discord_controls: bool = False,
) -> List[Dict[str, Any]]:
    tools: List[Dict[str, Any]] = [
        *character_director.build_tools(),
        {
            "type": "function",
            "function": {
                "name": "web_search",
                "description": (
                    "Search the web for live facts, game wikis (like ARK taming/kibble stats), weather, news, "
                    "or anything you are not 100% sure about."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Concise search engine query.",
                        }
                    },
                    "required": ["query"],
                },
            },
        },
        *REMINDER_TOOL_SCHEMAS,
        GRATIFICATION_TOOL_SCHEMA,
    ]

    if enable_soundboard:
        tools.extend(
            [
                {
                    "type": "function",
                    "function": {
                        "name": "set_sfx_observer_mode",
                        "description": (
                            "Enable or disable passive background soundboard DJ mode. Call with enabled=true when a user asks "
                            "you to listen to the conversation for a while and play sound effects based on context, and "
                            "enabled=false when they tell you to stop playing background sound effects."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "enabled": {
                                    "type": "boolean",
                                    "description": "True to start passive background sound effect listening, False to stop.",
                                }
                            },
                            "required": ["enabled"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "set_sfx_sound_filter",
                        "description": (
                            "Restrict which soundboard profiles or categories you are allowed to play sound effects from "
                            "(e.g. 'only play sounds from Gaming', or pass empty lists to allow all profiles/categories)."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "profiles": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "Allowed profile names (e.g. ['Gaming']). Empty list [] means all profiles.",
                                },
                                "categories": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                    "description": "Allowed category names (e.g. ['Memes', 'Reactions']). Empty list [] means all categories.",
                                },
                            },
                        },
                    },
                },
            ]
        )

    if enable_soundboard and sounds:
        allowed_sounds = filter_allowed_sounds(sounds, config_store.get())
        if allowed_sounds:
            catalog_lines = [
                f"- {s['soundId']}: {s.get('title', '')} | cat={s.get('category', 'General')} | tags={s.get('tags', [])} | desc={s.get('desc', '')}"
                for s in allowed_sounds[:80]
            ]
            catalog_text = "\n".join(catalog_lines)
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": "play_sound_effect",
                        "description": (
                            "Play a soundboard audio clip in the Discord voice channel right now. Call this whenever a user "
                            "asks for a sound/clip or when an effect punctuates your reply. Available sounds:\n" + catalog_text
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "sound_id": {
                                    "type": "string",
                                    "description": "Exact soundId from the available sounds list.",
                                }
                            },
                            "required": ["sound_id"],
                        },
                    },
                }
            )

    if include_discord_controls:
        tools.extend(
            [
                VC_ANNOUNCEMENT_TOOL_SCHEMA,
                {
                    "type": "function",
                    "function": {
                        "name": "set_voice_listening",
                        "description": (
                            "Mute or unmute Resonance's voice channel speech listening (STT). "
                            "Call with muted=true when someone asks you to mute, deafen, stop listening, or quiet down in VC, "
                            "and muted=false when asked to unmute or resume listening."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "muted": {
                                    "type": "boolean",
                                    "description": "True to mute voice listening, False to resume listening.",
                                }
                            },
                            "required": ["muted"],
                        },
                    },
                },
                {
                    "type": "function",
                    "function": {
                        "name": "get_bot_status",
                        "description": (
                            "Get live Resonance status including active character, voice channel connection, "
                            "voice listening mute state, passive SFX observer mode, and pending reminders count."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {},
                        },
                    },
                },
            ]
        )

    return tools


async def evaluate_ambient_sfx(speaker_name: str, transcript: str, channel_id: str) -> None:
    cfg = config_store.get()
    if not cfg.sfx_observer_enabled:
        return

    now = time.time()
    if (now - runtime_state.last_ambient_sfx_ts) < max(3, cfg.sfx_observer_cooldown_sec):
        return

    if runtime_state.ambient_sfx_lock.locked():
        return

    async with runtime_state.ambient_sfx_lock:
        if (time.time() - runtime_state.last_ambient_sfx_ts) < max(3, cfg.sfx_observer_cooldown_sec):
            return

        sounds = filter_allowed_sounds(await fetch_bot_manifest(), cfg)
        if not sounds:
            return

        catalog = "\n".join(
            f"- {s['soundId']}: {s.get('title', '')} (tags={s.get('tags', [])}, desc={s.get('desc', '')})"
            for s in sounds[:60]
        )

        prompt = (
            f"You are a comedic Discord soundboard DJ listening passively to a voice call.\n"
            f"Latest line from [{speaker_name}]: \"{transcript}\"\n\n"
            f"Available sound effects:\n{catalog}\n\n"
            "Does one of these sound effects fit this exact moment (e.g. someone dying in game, failing, telling a bad joke, "
            "celebrating, screaming)? Only trigger if there is a clear comedic or contextual match—do NOT trigger on mundane small talk.\n"
            'Reply ONLY with strict JSON: {"play": true, "sound_id": "<exact soundId>", "reason": "<short reason>"} '
            'or {"play": false}.'
        )

        adapter = get_chat_adapter(cfg)
        req = CanonicalRequest(
            messages=[CanonicalMessage(role="user", content=prompt)],
            model=cfg.llm_model,
            temperature=0.2,
            max_tokens=90,
        )

        raw_parts: List[str] = []
        try:
            async for ev in adapter.stream_chat(req):
                if ev.type == "text" and ev.text:
                    raw_parts.append(ev.text)
            raw = "".join(raw_parts).strip()
            start = raw.find("{")
            end = raw.rfind("}")
            if start == -1 or end == -1:
                return
            decision = json.loads(raw[start : end + 1])
            if decision.get("play") and decision.get("sound_id"):
                sid = str(decision["sound_id"]).strip()
                runtime_state.last_ambient_sfx_ts = time.time()
                telemetry.emit(
                    "SFX",
                    f"Auto-SFX DJ picked '{sid}' on [{speaker_name}]: {decision.get('reason', '')}",
                    "INFO",
                )
                await trigger_bot_sound(sid)
        except Exception as exc:
            telemetry.emit("SFX", f"Auto-SFX evaluation skipped: {exc}", "DEBUG")


async def trigger_interrupt_now() -> None:
    if runtime_state.active_interrupt_event:
        runtime_state.active_interrupt_event.set()
    if runtime_state.voice_ear:
        runtime_state.voice_ear.set_tts_speaking(False)
    telemetry.emit("TTS", "Interrupt triggered — flushing active speech", "WARN")
    await bot_client.interrupt_tts()


async def iterate_agent_turn(
    user_id: str,
    user_name: str,
    prompt: str,
    channel_id: str = "default",
    force_bot_vc: bool = False,
    overlap_context: Optional[str] = None,
    allow_bot_relay: bool = True,
) -> AsyncIterator[Dict[str, Any]]:
    if runtime_state.active_interrupt_event:
        runtime_state.active_interrupt_event.set()

    interrupt_ev = asyncio.Event()
    runtime_state.active_interrupt_event = interrupt_ev

    cfg = config_store.get()
    adapter = get_chat_adapter(cfg)
    tts_adapter = get_tts_adapter(cfg)

    prior_turns = memory_store.extract_user_history(
        user_id, cfg.history_n, cfg.history_ttl_minutes
    )
    ambient_turns = (
        memory_store.extract_ambient_context(user_id, cfg.ambient_n)
        if cfg.include_ambient_context
        else []
    )

    telemetry.emit(
        "MEMORY",
        f"Context built for {user_name} ({user_id}): {len(prior_turns)} user turns + {len(ambient_turns)} ambient turns",
        "INFO",
        {"prompt": prompt, "source": "vc_voice" if force_bot_vc else "console"},
    )

    time_str = current_time_banner(cfg.timezone)
    user_ctx = user_context_provider.get_user_context(user_id, display_name=user_name)
    active_char = character_director.active

    extra_notes = [
        f"Current local date and time: {time_str}.",
        f"Passive SFX Observer mode is currently: {'ON' if cfg.sfx_observer_enabled else 'OFF'}.",
        (
            "You have the 'queue_gratification' tool to leave a spoken greeting/message for another Discord user "
            "for the next time they join VC. If the user asks to leave/send a message without saying who it is for "
            "or what the message says, ask them naturally who it is for and what to say before calling the tool."
        ),
    ]
    if supports_inline_vocal_cues(tts_adapter.provider_name, getattr(tts_adapter, "model", cfg.tts_model)):
        extra_notes.append(
            "Expressive TTS vocal cues are active: you may sparingly use inline cues like "
            "<laugh>, <chuckle>, <sigh>, <gasp>, <breath>, or <short pause> where natural in speech."
        )
    handoff_note = memory_store.get_recent_handoff_note(channel_id=channel_id)
    if handoff_note:
        extra_notes.append(handoff_note)

    system_block = active_char.compile_prompt(
        cfg,
        user_context=user_ctx,
        extra_runtime_notes=extra_notes,
        available_characters=character_director.get_roster_summary(cfg),
        include_switch_directive=True,
    )

    messages: List[CanonicalMessage] = [
        CanonicalMessage(role="system", content=system_block)
    ]
    if ambient_turns:
        chatter = "\n".join(f"[{t['user_name']}]: {t['content']}" for t in ambient_turns)
        messages.append(
            CanonicalMessage(
                role="system",
                content=f"Recent ambient voice channel chatter for context:\n{chatter}",
            )
        )
    if overlap_context:
        messages.append(CanonicalMessage(role="system", content=overlap_context))
    for turn in prior_turns:
        messages.append(
            CanonicalMessage(
                role=turn["role"],
                content=turn["content"],
                name=turn["user_name"] if turn["role"] == "user" else None,
            )
        )
    messages.append(
        CanonicalMessage(
            role="user",
            content=f"[{user_name}]: {prompt}",
            name=user_name,
        )
    )

    manifest_sounds = await fetch_bot_manifest() if cfg.enable_soundboard_tools else []
    tools = build_agent_tools(manifest_sounds, enable_soundboard=cfg.enable_soundboard_tools)

    memory_store.add_turn(user_id, user_name, "user", prompt, channel_id)

    yield {"type": "context", "injected_turns": len(prior_turns), "ambient_turns": len(ambient_turns)}

    sentence_buf = SentenceBuffer()
    chunk_by_sentence = should_stream_tts_by_sentence(
        tts_adapter.provider_name,
        getattr(cfg, "google_api_tier", "paid"),
    ) and (not bool(overlap_context))
    hold_pass1_output = bool(tools)
    pass1_text_parts: List[str] = []
    full_reply_parts: List[str] = []
    t_start = time.perf_counter()
    first_token_logged = False

    pending_searches: List[str] = []
    pending_tool_notes: List[str] = []
    pending_console_switch: Optional[Tuple[str, str]] = None

    tts_disabled_notified = False

    async def handle_sentence(sentence: str) -> AsyncIterator[Dict[str, Any]]:
        nonlocal tts_disabled_notified
        if interrupt_ev.is_set():
            return

        if tts_adapter.provider_name == "disabled":
            if (not force_bot_vc) and (not tts_disabled_notified):
                tts_disabled_notified = True
                msg = "TTS is set to Disabled in Model Profiles (no audio generated)."
                telemetry.emit("TTS", msg, "INFO")
                yield {"type": "tts_warn", "detail": msg}
            return

        send_to_bot = force_bot_vc or (allow_bot_relay and cfg.tts_routing_mode == "bot")
        send_to_browser = not force_bot_vc

        spoken_sentence = prepare_tts_text(
            sentence,
            provider_name=tts_adapter.provider_name,
            model_name=getattr(tts_adapter, "model", cfg.tts_model),
        )
        if not spoken_sentence:
            return

        if not tts_adapter.speaks_server_side:
            if send_to_browser:
                yield {
                    "type": "tts_browser",
                    "text": spoken_sentence,
                    "voice": cfg.tts_voice,
                    "volume": cfg.tts_volume,
                }
            if send_to_bot:
                msg = f"{tts_adapter.provider_name} TTS only speaks locally; select Edge, OpenAI, or Google TTS for Discord VC."
                telemetry.emit("TTS", msg, "WARN")
                yield {"type": "tts_warn", "detail": msg}
            return

        t_tts = time.perf_counter()
        total_bytes = 0
        chunk_count = 0
        first_chunk_ms: Optional[int] = None
        try:
            async for audio_bytes, ext in tts_adapter.synthesize_stream(spoken_sentence, cfg.tts_voice):
                if interrupt_ev.is_set():
                    break
                if not audio_bytes:
                    continue
                chunk_count += 1
                total_bytes += len(audio_bytes)
                if first_chunk_ms is None:
                    first_chunk_ms = round((time.perf_counter() - t_tts) * 1000)

                if send_to_browser:
                    b64 = base64.b64encode(audio_bytes).decode("ascii")
                    yield {
                        "type": "tts_audio",
                        "audioData": f"data:audio/{ext};base64,{b64}",
                        "volume": cfg.tts_volume,
                    }

                if send_to_bot:
                    ok, msg = await forward_tts_chunk_to_bot(audio_bytes, ext, cfg.tts_volume)
                    if not ok:
                        yield {"type": "tts_warn", "detail": f"Bot TTS relay: {msg}"}
        except Exception as exc:
            telemetry.emit("TTS", f"Synthesis failed ({tts_adapter.provider_name}): {exc}", "ERROR")
            yield {"type": "tts_warn", "detail": str(exc)}
            return

        if interrupt_ev.is_set():
            return

        tts_ms = round((time.perf_counter() - t_tts) * 1000)
        if total_bytes == 0:
            msg = f"{tts_adapter.provider_name} TTS returned empty audio for voice '{cfg.tts_voice}'"
            telemetry.emit("TTS", msg, "ERROR")
            yield {"type": "tts_warn", "detail": msg}
            return

        timing_note = (
            f" in {chunk_count} chunks (first {first_chunk_ms}ms, total {tts_ms}ms)"
            if chunk_count > 1
            else f" in {tts_ms}ms"
        )
        telemetry.emit(
            "TTS",
            f"Synthesized {total_bytes}B via {tts_adapter.provider_name}/{cfg.tts_voice}{timing_note}",
            "INFO",
            {"sentence": sentence},
        )

    try:
        telemetry.emit(
            "LLM",
            f"Streaming completion from {cfg.llm_provider} ({cfg.llm_model}) as '{active_char.name}'",
            "INFO",
            {"user": user_name, "tools_enabled": bool(tools)},
        )
        canon_req = CanonicalRequest(
            messages=messages,
            model=cfg.llm_model,
            temperature=cfg.temperature,
            max_tokens=cfg.max_tokens,
            tools=tools,
        )

        async for ev in adapter.stream_chat(canon_req):
            if interrupt_ev.is_set():
                telemetry.emit("LLM", "Stream aborted by interrupt", "WARN")
                yield {"type": "interrupted"}
                break

            if ev.type == "text" and ev.text:
                if not first_token_logged:
                    first_token_logged = True
                    ttft = round((time.perf_counter() - t_start) * 1000)
                    telemetry.emit("LLM", f"First token received in {ttft}ms", "DEBUG")

                if hold_pass1_output:
                    pass1_text_parts.append(ev.text)
                else:
                    full_reply_parts.append(ev.text)
                    yield {"type": "text", "text": ev.text}
                    if chunk_by_sentence:
                        for completed in sentence_buf.push(ev.text):
                            async for sub_ev in handle_sentence(completed):
                                yield sub_ev

            elif ev.type == "tool_call":
                if ev.tool_name == "play_sound_effect":
                    sound_id = (ev.tool_args or {}).get("sound_id", "")
                    play_res = await trigger_bot_sound(sound_id)
                    yield {"type": "tool_call", "sound_id": sound_id, "result": play_res}

                elif ev.tool_name == "set_sfx_observer_mode":
                    enabled = bool((ev.tool_args or {}).get("enabled", True))
                    before_enabled = bool(config_store.get().sfx_observer_enabled)
                    if before_enabled == enabled:
                        state_word = "ON" if enabled else "OFF"
                        telemetry.emit(
                            "SFX",
                            f"Passive SFX Observer mode already {state_word} (requested by {user_name})",
                            "DEBUG",
                        )
                        pending_tool_notes.append(
                            f"Passive SFX Observer mode is already {state_word}. No change was made."
                        )
                        yield {
                            "type": "tool_call",
                            "sound_id": f"sfx_observer={state_word}",
                            "result": {"status_code": 200, "changed": False, "enabled": enabled},
                        }
                    else:
                        state_word = "ON" if enabled else "OFF"
                        config_store.update(ConfigUpdate(sfx_observer_enabled=enabled))
                        event_notifier.emit_observer_change(enabled, actor=user_name, source="voice")
                        telemetry.emit(
                            "SFX",
                            f"Passive SFX Observer mode turned {state_word} by {user_name}",
                            "INFO",
                        )
                        pending_tool_notes.append(
                            f"Passive SFX Observer mode is now {state_word}."
                        )
                        yield {
                            "type": "tool_call",
                            "sound_id": f"sfx_observer={state_word}",
                            "result": {"status_code": 200, "changed": True, "enabled": enabled},
                        }

                elif ev.tool_name == "set_sfx_sound_filter":
                    args = ev.tool_args or {}
                    profs = [str(p).strip() for p in args.get("profiles", []) if str(p).strip()]
                    cats = [str(c).strip() for c in args.get("categories", []) if str(c).strip()]
                    config_store.update(ConfigUpdate(sfx_allowed_profiles=profs, sfx_allowed_categories=cats))
                    label = f"profiles={profs or 'ALL'}, categories={cats or 'ALL'}"
                    telemetry.emit("SFX", f"Soundboard SFX filter updated by {user_name}: {label}", "INFO")
                    yield {"type": "tool_call", "sound_id": f"sfx_filter ({label})", "result": {"status_code": 200}}

                elif ev.tool_name == "web_search":
                    query = (ev.tool_args or {}).get("query", "").strip()
                    if query:
                        pending_searches.append(query)
                        yield {"type": "tool_call", "sound_id": f"web_search: {query}", "result": {"status_code": 200}}

                elif ev.tool_name in ("set_reminder", "list_reminders", "cancel_reminder"):
                    note = runtime_state.reminder_scheduler.execute_tool(
                        ev.tool_name,
                        ev.tool_args or {},
                        user_id=user_id,
                        user_name=user_name,
                        channel_id=channel_id,
                    )
                    pending_tool_notes.append(note)
                    yield {
                        "type": "tool_call",
                        "sound_id": f"{ev.tool_name}",
                        "result": {"status_code": 200, "detail": note},
                    }

                elif ev.tool_name == "queue_gratification":
                    args = ev.tool_args or {}
                    target_label = str(args.get("target_name") or "").strip() or "unknown"
                    grat_res = await runtime_state.gratification_manager.execute_voice_tool(
                        args,
                        sender_user_id=user_id,
                        sender_user_name=user_name,
                        channel_id=channel_id,
                    )
                    pending_tool_notes.append(str(grat_res.get("note") or ""))
                    yield {
                        "type": "tool_call",
                        "sound_id": f"queue_gratification ({grat_res.get('targetUserName') or target_label})",
                        "result": {
                            "status_code": 200 if grat_res.get("ok") else 400,
                            "status": grat_res.get("status"),
                            "detail": grat_res.get("note"),
                        },
                    }

                elif ev.tool_name == "list_character_profiles":
                    roster = character_director.get_roster_summary()
                    lines = []
                    for item in roster:
                        tag = " (currently active)" if item["active"] else ""
                        nick = f", nickname: {item['discordNickname']}" if item["discordNickname"] else ""
                        lines.append(f"- {item['name']}{nick}{tag}: {item['summary']}")
                    rem = character_director.get_cooldown_remaining()
                    cd_line = f"\nSwitch cooldown active: {rem}s remaining." if rem > 0 else ""
                    note = "Available character profiles:\n" + "\n".join(lines) + cd_line
                    pending_tool_notes.append(note)
                    yield {
                        "type": "tool_call",
                        "sound_id": "list_character_profiles",
                        "result": {"status_code": 200, "count": len(roster)},
                    }

                elif ev.tool_name == "switch_character_profile":
                    raw_target = str((ev.tool_args or {}).get("character") or "").strip()
                    arm_res = character_director.arm_voice_handoff(
                        raw_target,
                        user_id=user_id,
                        user_name=user_name,
                        channel_id=channel_id,
                    )
                    if not arm_res.get("ok"):
                        pending_tool_notes.append(arm_res["note"])
                        yield {
                            "type": "tool_call",
                            "sound_id": f"switch_character_profile ({arm_res.get('profile_id') or raw_target})",
                            "result": {
                                k: v
                                for k, v in arm_res.items()
                                if k in ("status_code", "detail", "cooldownRemainingSec")
                            },
                        }
                    else:
                        target_id = arm_res["profile_id"]
                        target_name = arm_res["profile_name"]
                        if force_bot_vc and runtime_state.voice_ear is not None:
                            async def _commit_after_signoff() -> None:
                                await character_director.execute_pending_handoff(
                                    build_character_services(),
                                    speak_arrival=True,
                                )

                            runtime_state.voice_ear.bind_post_tts_action(_commit_after_signoff)
                        else:
                            character_director.clear_pending_handoff()
                            pending_console_switch = (target_id, user_name)

                        pending_tool_notes.append(arm_res["note"])
                        yield {
                            "type": "tool_call",
                            "sound_id": f"switch_character_profile -> {target_name}",
                            "result": {"status_code": 200, "profileId": target_id, "queued": True},
                        }

        needs_followup = bool(pending_searches or pending_tool_notes)
        if hold_pass1_output and not interrupt_ev.is_set():
            held_draft = "".join(pass1_text_parts)
            if needs_followup:
                if held_draft.strip():
                    telemetry.emit(
                        "LLM",
                        f"Discarded speculative Pass-1 draft ({len(held_draft.strip())} chars) prior to tool follow-up",
                        "DEBUG",
                    )
                pass1_text_parts.clear()
            elif held_draft:
                full_reply_parts.append(held_draft)
                if not (overlap_context and _SKIP_SENTINEL_RE.match(held_draft.strip())):
                    yield {"type": "text", "text": held_draft}
                    if chunk_by_sentence:
                        for completed in sentence_buf.push(held_draft):
                            async for sub_ev in handle_sentence(completed):
                                yield sub_ev
                pass1_text_parts.clear()

        if needs_followup and not interrupt_ev.is_set():
            context_blocks: List[str] = list(pending_tool_notes)
            for q in pending_searches[:2]:
                telemetry.emit("LLM", f"Searching web for: \"{q}\"", "INFO")
                try:
                    snippet_text = await run_web_search(q)
                except Exception as exc:
                    telemetry.emit("LLM", f"Web search failed: {exc}", "ERROR")
                    snippet_text = f"Search failed ({exc})."
                context_blocks.append(f"Query: {q}\nResults:\n{snippet_text}")

            messages.append(
                CanonicalMessage(
                    role="system",
                    content=(
                        "Tool execution results:\n\n"
                        + "\n\n".join(context_blocks)
                        + "\n\nRespond to the user naturally in 1-2 spoken sentences in your usual persona. "
                        "Never read out URLs, links, or markdown."
                    ),
                )
            )

            followup_req = CanonicalRequest(
                messages=messages,
                model=cfg.llm_model,
                temperature=cfg.temperature,
                max_tokens=cfg.max_tokens,
                tools=None,
            )
            async for ev in adapter.stream_chat(followup_req):
                if interrupt_ev.is_set():
                    yield {"type": "interrupted"}
                    break
                if ev.type == "text" and ev.text:
                    full_reply_parts.append(ev.text)
                    yield {"type": "text", "text": ev.text}
                    if chunk_by_sentence:
                        for completed in sentence_buf.push(ev.text):
                            async for sub_ev in handle_sentence(completed):
                                yield sub_ev

        final_reply = "".join(full_reply_parts).strip()

        if overlap_context and _SKIP_SENTINEL_RE.match(final_reply):
            total_ms = round((time.perf_counter() - t_start) * 1000)
            runtime_state.record_llm_probe(cfg, ok=True, latency_ms=total_ms, source="chat")
            telemetry.emit(
                "STT",
                f"Skipped non-directed overlap chatter from {user_name} ({total_ms}ms)",
                "DEBUG",
            )
            yield {"type": "done", "reply": "", "skipped": True}
            return

        if not interrupt_ev.is_set():
            if chunk_by_sentence:
                for rem in sentence_buf.flush():
                    async for sub_ev in handle_sentence(rem):
                        yield sub_ev
            elif final_reply:
                tts_chunks, inter_delay = plan_tts_chunks(
                    final_reply,
                    provider_name=tts_adapter.provider_name,
                    google_api_tier=getattr(cfg, "google_api_tier", "paid"),
                    max_chars=900,
                )

                for idx, tts_chunk in enumerate(tts_chunks):
                    if interrupt_ev.is_set():
                        break
                    if idx > 0 and inter_delay > 0:
                        await asyncio.sleep(inter_delay)
                    async for sub_ev in handle_sentence(tts_chunk):
                        yield sub_ev

        total_ms = round((time.perf_counter() - t_start) * 1000)
        runtime_state.record_llm_probe(cfg, ok=True, latency_ms=total_ms, source="chat")
        if final_reply:
            memory_store.add_turn(user_id, active_char.name, "assistant", final_reply, channel_id)
            if force_bot_vc:
                event_notifier.emit_transcript("agent_reply", user_name=active_char.name, text=final_reply)

        if pending_console_switch is not None:
            pid, actor_name = pending_console_switch
            await character_director.switch_character(
                pid,
                services=build_character_services(),
                actor=actor_name,
                user_id=user_id,
                channel_id=channel_id,
                source="console",
                reason="console_tool_switch",
                enforce_cooldown=False,
                emit_transcript_notice=True,
                speak_arrival=False,
            )

        telemetry.emit(
            "LLM",
            f"Turn completed in {total_ms}ms ({len(final_reply)} chars)",
            "INFO",
            {"reply": final_reply},
        )
        yield {"type": "done", "reply": final_reply}
    except Exception as exc:
        logger.exception("Agent generation failed")
        runtime_state.record_llm_probe(cfg, ok=False, error=str(exc), source="chat")
        telemetry.emit("LLM", f"Generation error: {exc}", "ERROR")
        yield {"type": "error", "detail": str(exc)}


async def run_discord_text_turn(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Executes a natural-language Discord text-channel turn without TTS synthesis
    and without interrupting active voice channel speech.
    """
    cfg = config_store.get()
    adapter = get_chat_adapter(cfg)

    user_id = str(data.get("userId") or "").strip() or "discord"
    user_name = str(data.get("userName") or "").strip() or "User"
    prompt = str(data.get("prompt") or "").strip() or "hey"
    channel_id = str(data.get("channelId") or "").strip() or "default"
    channel_name = str(data.get("channelName") or "").strip()
    guild_id = str(data.get("guildId") or "").strip()
    message_id = str(data.get("messageId") or "").strip()
    message_url = str(data.get("messageUrl") or "").strip()
    message_excerpt = str(data.get("messageExcerpt") or "").strip()[:300]
    vc_connected = bool(data.get("vcConnected", False))
    vc_channel_name = str(data.get("vcChannelName") or "").strip()

    reply_context = data.get("replyContext") if isinstance(data.get("replyContext"), dict) else None
    recent_messages = data.get("recentMessages") if isinstance(data.get("recentMessages"), list) else []
    mentioned_users = data.get("mentionedUsers") if isinstance(data.get("mentionedUsers"), list) else []
    live_vc_members = data.get("vcMembers") if isinstance(data.get("vcMembers"), list) else []

    prior_turns = memory_store.extract_user_history(
        user_id, cfg.history_n, cfg.history_ttl_minutes
    )

    telemetry.emit(
        "MEMORY",
        f"Text-chat context built for {user_name} ({user_id}) in #{channel_name or channel_id}: "
        f"{len(prior_turns)} user turns + {len(recent_messages)} channel msgs",
        "INFO",
        {"prompt": prompt, "source": "discord_text"},
    )

    time_str = current_time_banner(cfg.timezone)
    user_ctx = user_context_provider.get_user_context(user_id, display_name=user_name)
    active_char = character_director.active

    if vc_connected:
        vc_names = [
            str(m.get("displayName") or m.get("globalName") or m.get("username") or m.get("userId") or "").strip()
            for m in live_vc_members
            if isinstance(m, dict) and not m.get("bot")
        ]
        vc_names = [n for n in vc_names if n]
        members_part = f" Current human members in VC: {', '.join(vc_names)}." if vc_names else " No human members are currently in VC."
        vc_line = f"Voice channel status: Connected to '{vc_channel_name or 'Voice Channel'}'.{members_part}"
    else:
        vc_line = "Voice channel status: Not currently connected to a voice channel."
    listening_muted = bool(getattr(runtime_state.voice_ear, "_transcription_muted", False)) if runtime_state.voice_ear else False
    extra_notes: List[str] = [
        f"Current local date and time: {time_str}.",
        (
            f"You are replying in a Discord text channel ({'#' + channel_name if channel_name else channel_id}), "
            "NOT speaking via voice TTS. Reply directly as Discord text: do NOT emit inline audio/vocal cue tags "
            "such as <laugh>, <chuckle>, <sigh>, <gasp>, <breath>, or <short pause>."
        ),
        (
            "Keep replies concise, conversational, and in persona. Concise Discord markdown and useful links from "
            "web searches are allowed here."
        ),
        vc_line,
        f"Voice listening is currently {'MUTED' if listening_muted else 'LISTENING'}. Passive SFX Observer mode is {'ON' if cfg.sfx_observer_enabled else 'OFF'}.",
        (
            "Use 'send_vc_announcement' when the user wants you to tell someone who is currently in VC something right now "
            "(e.g. 'tell alex I'll be in in 5 mins' or 'tell sam in VC that they can talk to you'). It checks whether they "
            "are in your active voice channel, speaks out loud in VC, or reports that they aren't in VC right now."
        ),
        (
            "Use 'queue_gratification' ONLY when the user wants to leave a delayed message for the next time someone joins VC "
            "later. If either recipient or message is missing, ask cleanly before calling either tool."
        ),
        (
            "You also have reminder tools ('set_reminder', 'list_reminders', 'cancel_reminder') that will ping back in this channel, "
            "plus 'web_search', 'list_character_profiles', 'switch_character_profile', 'set_voice_listening', and 'get_bot_status'."
        ),
    ]
    if not vc_connected:
        extra_notes.append(
            "Note: Soundboard audio playback is unavailable right now because the bot is not in a voice channel; "
            "if the user asks you to play a soundboard clip, let them know you need to be in a voice channel first."
        )
    if mentioned_users:
        mention_desc = ", ".join(
            f"@{str(m.get('displayName') or m.get('username') or m.get('userId') or 'user')} (userId={m.get('userId')})"
            for m in mentioned_users[:8]
            if isinstance(m, dict)
        )
        if mention_desc:
            extra_notes.append(f"Discord users tagged in this message: {mention_desc}.")

    handoff_note = memory_store.get_recent_handoff_note(channel_id=channel_id)
    if handoff_note:
        extra_notes.append(handoff_note)

    system_block = active_char.compile_prompt(
        cfg,
        user_context=user_ctx,
        extra_runtime_notes=extra_notes,
        available_characters=character_director.get_roster_summary(cfg),
        include_switch_directive=True,
    )

    messages: List[CanonicalMessage] = [CanonicalMessage(role="system", content=system_block)]

    if recent_messages:
        transcript_lines: List[str] = []
        for item in recent_messages[-20:]:
            if not isinstance(item, dict):
                continue
            author = str(item.get("author") or "User").strip()
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            bot_tag = " (bot)" if item.get("isBot") else ""
            transcript_lines.append(f"[{author}{bot_tag}]: {content}")
        if transcript_lines:
            messages.append(
                CanonicalMessage(
                    role="system",
                    content=(
                        "Recent Discord text channel messages before this prompt for conversation context:\n"
                        + "\n".join(transcript_lines)
                    ),
                )
            )

    if reply_context:
        rep_author = str(reply_context.get("author") or "someone").strip()
        rep_content = str(reply_context.get("content") or "").strip()
        if rep_content:
            messages.append(
                CanonicalMessage(
                    role="system",
                    content=f"The user directly replied to this earlier message by [{rep_author}]: \"{rep_content}\"",
                )
            )

    for turn in prior_turns:
        messages.append(
            CanonicalMessage(
                role=turn["role"],
                content=turn["content"],
                name=turn["user_name"] if turn["role"] == "user" else None,
            )
        )

    messages.append(
        CanonicalMessage(
            role="user",
            content=f"[{user_name}]: {prompt}",
            name=user_name,
        )
    )

    enable_soundboard = bool(cfg.enable_soundboard_tools and vc_connected)
    manifest_sounds = await fetch_bot_manifest() if enable_soundboard else []
    tools = build_agent_tools(
        manifest_sounds,
        enable_soundboard=enable_soundboard,
        include_discord_controls=True,
    )

    memory_store.add_turn(user_id, user_name, "user", prompt, channel_id)

    t_start = time.perf_counter()
    pass1_text_parts: List[str] = []
    pending_searches: List[str] = []
    pending_tool_notes: List[str] = []
    tools_used: List[str] = []
    pending_text_switch: Optional[Tuple[str, str]] = None

    delivery_context: Optional[Dict[str, Any]] = None
    if channel_id and channel_id != "default" and message_id:
        delivery_context = {
            "guildId": guild_id,
            "sourceChannelId": channel_id,
            "sourceMessageId": message_id,
            "messageUrl": message_url,
            "messageExcerpt": message_excerpt or prompt[:300],
        }

    try:
        canon_req = CanonicalRequest(
            messages=messages,
            model=cfg.llm_model,
            temperature=cfg.temperature,
            max_tokens=cfg.max_tokens,
            tools=tools,
        )
        async for ev in adapter.stream_chat(canon_req):
            if ev.type == "text" and ev.text:
                pass1_text_parts.append(ev.text)
            elif ev.type == "tool_call":
                tools_used.append(str(ev.tool_name or ""))
                if ev.tool_name == "play_sound_effect":
                    sound_id = (ev.tool_args or {}).get("sound_id", "")
                    play_res = await trigger_bot_sound(sound_id)
                    status_code = int(play_res.get("status_code") or 0)
                    if status_code == 200:
                        pending_tool_notes.append(f"Played soundboard clip '{sound_id}' in voice channel.")
                    else:
                        err_detail = ""
                        if isinstance(play_res.get("body"), dict):
                            err_detail = str(play_res["body"].get("detail") or "")
                        err_detail = err_detail or str(play_res.get("error") or f"HTTP {status_code}")
                        pending_tool_notes.append(f"Soundboard clip '{sound_id}' failed ({err_detail}).")

                elif ev.tool_name == "set_sfx_observer_mode":
                    enabled = bool((ev.tool_args or {}).get("enabled", True))
                    before_enabled = bool(config_store.get().sfx_observer_enabled)
                    state_word = "ON" if enabled else "OFF"
                    if before_enabled == enabled:
                        pending_tool_notes.append(
                            f"Passive SFX Observer mode is already {state_word}. No change was made."
                        )
                    else:
                        config_store.update(ConfigUpdate(sfx_observer_enabled=enabled))
                        event_notifier.emit_observer_change(enabled, actor=user_name, source="discord_text")
                        telemetry.emit(
                            "SFX",
                            f"Passive SFX Observer mode turned {state_word} by {user_name} (text chat)",
                            "INFO",
                        )
                        pending_tool_notes.append(f"Passive SFX Observer mode is now {state_word}.")

                elif ev.tool_name == "set_sfx_sound_filter":
                    args = ev.tool_args or {}
                    profs = [str(p).strip() for p in args.get("profiles", []) if str(p).strip()]
                    cats = [str(c).strip() for c in args.get("categories", []) if str(c).strip()]
                    config_store.update(ConfigUpdate(sfx_allowed_profiles=profs, sfx_allowed_categories=cats))
                    label = f"profiles={profs or 'ALL'}, categories={cats or 'ALL'}"
                    telemetry.emit("SFX", f"Soundboard SFX filter updated by {user_name} (text chat): {label}", "INFO")
                    pending_tool_notes.append(f"Updated soundboard SFX filter ({label}).")

                elif ev.tool_name == "web_search":
                    query = str((ev.tool_args or {}).get("query") or "").strip()
                    if query:
                        pending_searches.append(query)

                elif ev.tool_name in ("set_reminder", "list_reminders", "cancel_reminder"):
                    note = runtime_state.reminder_scheduler.execute_tool(
                        ev.tool_name,
                        ev.tool_args or {},
                        user_id=user_id,
                        user_name=user_name,
                        channel_id=channel_id,
                        delivery_context=delivery_context,
                    )
                    pending_tool_notes.append(note)

                elif ev.tool_name == "send_vc_announcement":
                    args = ev.tool_args or {}
                    live_res = await runtime_state.gratification_manager.deliver_live_vc_announcement(
                        args,
                        sender_user_id=user_id,
                        sender_user_name=user_name,
                        guild_id=guild_id or None,
                        mentioned_users=mentioned_users,
                        vc_connected_hint=vc_connected,
                        vc_channel_name_hint=vc_channel_name,
                        live_vc_members=live_vc_members,
                    )
                    pending_tool_notes.append(str(live_res.get("note") or ""))

                elif ev.tool_name == "queue_gratification":
                    args = ev.tool_args or {}
                    grat_res = await runtime_state.gratification_manager.execute_voice_tool(
                        args,
                        sender_user_id=user_id,
                        sender_user_name=user_name,
                        channel_id=channel_id,
                        guild_id=guild_id or None,
                        mentioned_users=mentioned_users,
                    )
                    pending_tool_notes.append(str(grat_res.get("note") or ""))

                elif ev.tool_name == "list_character_profiles":
                    roster = character_director.get_roster_summary()
                    lines = []
                    for item in roster:
                        tag = " (currently active)" if item["active"] else ""
                        nick = f", nickname: {item['discordNickname']}" if item["discordNickname"] else ""
                        lines.append(f"- {item['name']}{nick}{tag}: {item['summary']}")
                    rem = character_director.get_cooldown_remaining()
                    cd_line = f"\nSwitch cooldown active: {rem}s remaining." if rem > 0 else ""
                    pending_tool_notes.append("Available character profiles:\n" + "\n".join(lines) + cd_line)

                elif ev.tool_name == "switch_character_profile":
                    raw_target = str((ev.tool_args or {}).get("character") or "").strip()
                    arm_res = character_director.arm_voice_handoff(
                        raw_target,
                        user_id=user_id,
                        user_name=user_name,
                        channel_id=channel_id,
                    )
                    if not arm_res.get("ok"):
                        pending_tool_notes.append(str(arm_res.get("note") or "Character switch failed."))
                    else:
                        character_director.clear_pending_handoff()
                        pending_text_switch = (str(arm_res["profile_id"]), user_name)
                        pending_tool_notes.append(str(arm_res["note"]))

                elif ev.tool_name == "set_voice_listening":
                    muted = bool((ev.tool_args or {}).get("muted", True))
                    if runtime_state.voice_ear is not None:
                        changed = runtime_state.voice_ear.set_transcription_muted(
                            muted,
                            source="discord_text",
                            actor=user_name,
                        )
                        state_word = "MUTED" if muted else "LISTENING"
                        if changed:
                            pending_tool_notes.append(f"Voice channel listening is now {state_word}.")
                        else:
                            pending_tool_notes.append(f"Voice channel listening was already {state_word}.")
                    else:
                        pending_tool_notes.append("Voice ear worker is currently offline.")

                elif ev.tool_name == "get_bot_status":
                    live_cfg = config_store.get()
                    ear_muted = bool(getattr(runtime_state.voice_ear, "_transcription_muted", False)) if runtime_state.voice_ear else False
                    pending_rems = len(reminder_store.list_for_user(user_id, include_done=False))
                    pending_tool_notes.append(
                        f"Active character: {active_char.name}. "
                        f"Voice channel: {'Connected (' + (vc_channel_name or 'VC') + ')' if vc_connected else 'Not connected'}. "
                        f"Voice listening: {'Muted' if ear_muted else 'Active'}. "
                        f"Passive SFX Observer: {'ON' if live_cfg.sfx_observer_enabled else 'OFF'}. "
                        f"Your pending reminders: {pending_rems}."
                    )

        needs_followup = bool(pending_searches or pending_tool_notes)
        if needs_followup:
            context_blocks: List[str] = list(pending_tool_notes)
            for q in pending_searches[:2]:
                telemetry.emit("LLM", f"Searching web for (text chat): \"{q}\"", "INFO")
                try:
                    snippet_text = await run_web_search(q)
                except Exception as exc:
                    telemetry.emit("LLM", f"Web search failed: {exc}", "ERROR")
                    snippet_text = f"Search failed ({exc})."
                context_blocks.append(f"Query: {q}\nResults:\n{snippet_text}")

            messages.append(
                CanonicalMessage(
                    role="system",
                    content=(
                        "Tool execution results:\n\n"
                        + "\n\n".join(context_blocks)
                        + "\n\nReply concisely in Discord text in your usual persona. "
                        "You may include helpful links or concise markdown when appropriate. "
                        "Do not emit spoken TTS vocal tags like <laugh> or <sigh>."
                    ),
                )
            )
            followup_req = CanonicalRequest(
                messages=messages,
                model=cfg.llm_model,
                temperature=cfg.temperature,
                max_tokens=cfg.max_tokens,
                tools=None,
            )
            followup_parts: List[str] = []
            async for ev in adapter.stream_chat(followup_req):
                if ev.type == "text" and ev.text:
                    followup_parts.append(ev.text)
            final_reply = "".join(followup_parts).strip()
        else:
            final_reply = "".join(pass1_text_parts).strip()

        total_ms = round((time.perf_counter() - t_start) * 1000)
        runtime_state.record_llm_probe(cfg, ok=True, latency_ms=total_ms, source="discord_text")

        if final_reply:
            memory_store.add_turn(user_id, active_char.name, "assistant", final_reply, channel_id)

        if pending_text_switch is not None:
            pid, actor_name = pending_text_switch
            await character_director.switch_character(
                pid,
                services=build_character_services(),
                actor=actor_name,
                user_id=user_id,
                channel_id=channel_id,
                source="discord_text",
                reason="discord_text_tool_switch",
                enforce_cooldown=False,
                emit_transcript_notice=True,
                speak_arrival=False,
            )

        telemetry.emit(
            "LLM",
            f"Discord text turn completed in {total_ms}ms ({len(final_reply)} chars)",
            "INFO",
            {"reply": final_reply, "user": user_name, "channelId": channel_id},
        )
        return {
            "ok": True,
            "reply": final_reply,
            "characterName": active_char.name,
            "characterId": active_char.id,
            "toolsUsed": tools_used,
        }
    except Exception as exc:
        logger.exception("Discord text turn generation failed")
        runtime_state.record_llm_probe(cfg, ok=False, error=str(exc), source="discord_text")
        telemetry.emit("LLM", f"Discord text turn error: {exc}", "ERROR")
        return {"ok": False, "error": str(exc)}


async def run_urgent_vc_command(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Handles `/urgent <request>` by parsing recipient + message, validating that the
    recipient is currently in Resonance's active voice channel, speaking the relay via
    TTS after a brief silence check, and returning an in-character confirmation.
    Never mirrors confirmations to the VC transcript webhook.
    """
    cfg = config_store.get()
    adapter = get_chat_adapter(cfg)

    user_id = str(data.get("userId") or "").strip() or "discord"
    user_name = str(data.get("userName") or "").strip() or "User"
    raw_request = str(data.get("request") or "").strip()
    guild_id = str(data.get("guildId") or "").strip()
    vc_connected = bool(data.get("vcConnected", False))
    vc_channel_name = str(data.get("vcChannelName") or "").strip()
    mentioned_users = data.get("mentionedUsers") if isinstance(data.get("mentionedUsers"), list) else []
    live_vc_members = data.get("vcMembers") if isinstance(data.get("vcMembers"), list) else []

    if not raw_request:
        return {
            "ok": False,
            "error": "Enter a request such as: tell alex that i'll be in in 5 mins",
        }

    active_char = character_director.active
    user_ctx = user_context_provider.get_user_context(user_id, display_name=user_name)

    if vc_connected:
        vc_names = [
            str(m.get("displayName") or m.get("globalName") or m.get("username") or m.get("userId") or "").strip()
            for m in live_vc_members
            if isinstance(m, dict) and not m.get("bot")
        ]
        vc_names = [n for n in vc_names if n]
        members_part = f"Current human members in VC: {', '.join(vc_names)}." if vc_names else "The voice channel currently has no human members."
        vc_line = f"Voice channel status: Connected to '{vc_channel_name or 'Voice Channel'}'. {members_part}"
    else:
        vc_line = "Voice channel status: Not currently connected to any voice channel."

    extra_notes: List[str] = [
        f"Current local date and time: {current_time_banner(cfg.timezone)}.",
        vc_line,
        (
            "The user ran `/urgent` to send an immediate spoken message right now to someone in your active voice channel. "
            "Extract the recipient name and the message to deliver, and call `send_vc_announcement`. "
            "Do NOT refuse to call `send_vc_announcement` even if the recipient does not appear in VC — call the tool so it can check live presence cleanly. "
            "Only skip calling the tool if the user did not include any recipient or message at all."
        ),
        (
            "Reply ONLY as plain Discord text in your character persona (1 short sentence). "
            "Never emit vocal tags like <laugh> or <sigh>."
        ),
    ]
    if mentioned_users:
        mention_desc = ", ".join(
            f"@{str(m.get('displayName') or m.get('username') or m.get('userId') or 'user')} (userId={m.get('userId')})"
            for m in mentioned_users[:8]
            if isinstance(m, dict)
        )
        if mention_desc:
            extra_notes.append(f"Discord users tagged in this request: {mention_desc}.")

    system_block = active_char.compile_prompt(
        cfg,
        user_context=user_ctx,
        extra_runtime_notes=extra_notes,
        include_switch_directive=False,
    )
    messages: List[CanonicalMessage] = [
        CanonicalMessage(role="system", content=system_block),
        CanonicalMessage(role="user", content=f"[{user_name}]: {raw_request}", name=user_name),
    ]

    t_start = time.perf_counter()
    pass1_parts: List[str] = []
    tool_call_args: Optional[Dict[str, Any]] = None

    try:
        req = CanonicalRequest(
            messages=messages,
            model=cfg.llm_model,
            temperature=cfg.temperature,
            max_tokens=min(200, max(80, int(getattr(cfg, "max_tokens", 200) or 200))),
            tools=[VC_ANNOUNCEMENT_TOOL_SCHEMA],
        )
        async for ev in adapter.stream_chat(req):
            if ev.type == "text" and ev.text:
                pass1_parts.append(ev.text)
            elif ev.type == "tool_call" and ev.tool_name == "send_vc_announcement" and tool_call_args is None:
                tool_call_args = dict(ev.tool_args or {})

        if tool_call_args is None:
            reply_text = "".join(pass1_parts).strip() or "Tell me who in VC you'd like to reach and what to say."
            return {
                "ok": True,
                "delivered": False,
                "status": "clarification",
                "reply": reply_text,
                "characterName": active_char.name,
            }

        result = await runtime_state.gratification_manager.deliver_live_vc_announcement(
            tool_call_args,
            sender_user_id=user_id,
            sender_user_name=user_name,
            guild_id=guild_id or None,
            mentioned_users=mentioned_users,
            vc_connected_hint=vc_connected,
            vc_channel_name_hint=vc_channel_name,
            live_vc_members=live_vc_members,
        )

        outcome_note = str(result.get("note") or "")
        messages.append(
            CanonicalMessage(
                role="system",
                content=(
                    f"Tool result from `send_vc_announcement`: {outcome_note}\n"
                    "Confirm the outcome to the caller in 1 crisp sentence in your active character persona "
                    "(e.g. 'Message sent to Alex.' or 'Alex isn't in the VC right now.'). "
                    "Plain text only, no TTS vocal cue tags."
                ),
            )
        )
        followup_req = CanonicalRequest(
            messages=messages,
            model=cfg.llm_model,
            temperature=cfg.temperature,
            max_tokens=min(140, max(60, int(getattr(cfg, "max_tokens", 140) or 140))),
            tools=None,
        )
        followup_parts: List[str] = []
        async for ev in adapter.stream_chat(followup_req):
            if ev.type == "text" and ev.text:
                followup_parts.append(ev.text)

        reply_text = "".join(followup_parts).strip()
        if not reply_text:
            target_lbl = str(result.get("targetUserName") or result.get("targetName") or tool_call_args.get("target_name") or "them")
            reply_text = (
                f"Message sent to {target_lbl}."
                if result.get("ok")
                else outcome_note or f"{target_lbl} isn't in the VC."
            )

        total_ms = round((time.perf_counter() - t_start) * 1000)
        telemetry.emit(
            "URGENT",
            f"/urgent completed in {total_ms}ms (status={result.get('status')}, user={user_name})",
            "INFO",
        )
        return {
            "ok": True,
            "delivered": bool(result.get("ok")),
            "status": str(result.get("status") or ""),
            "targetUserId": result.get("targetUserId"),
            "targetUserName": result.get("targetUserName") or result.get("targetName"),
            "reply": reply_text,
            "characterName": active_char.name,
        }
    except Exception as exc:
        logger.exception("/urgent execution failed")
        telemetry.emit("URGENT", f"/urgent error: {exc}", "ERROR")
        return {"ok": False, "error": str(exc)}


async def run_voice_turn(
    user_id: str,
    user_name: str,
    prompt: str,
    channel_id: str,
    force_bot_vc: bool,
    overlap_context: Optional[str] = None,
) -> str:
    reply = ""
    async for ev in iterate_agent_turn(
        user_id,
        user_name,
        prompt,
        channel_id,
        force_bot_vc=force_bot_vc,
        overlap_context=overlap_context,
    ):
        if ev.get("type") == "done":
            reply = ev.get("reply", "")
    return reply


async def handle_bot_control_message(msg: Dict[str, Any]) -> Dict[str, Any]:
    """Handles decoupled JSON control/event frames sent by the Bot over /ws/audio-in."""
    msg_type = str(msg.get("type") or "").strip()
    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}

    if msg_type == "cmd.gratification":
        res = runtime_state.gratification_manager.queue_gratification(
            target_user_id=str(data.get("targetUserId") or ""),
            target_user_name=str(data.get("targetUserName") or ""),
            sender_user_id=str(data.get("senderUserId") or ""),
            sender_user_name=str(data.get("senderUserName") or ""),
            message=str(data.get("message") or ""),
            guild_id=str(data.get("guildId") or ""),
            channel_id=str(data.get("channelId") or "default"),
            require_join_event=bool(data.get("requireJoinEvent", False)),
        )
        return {"ok": True, **res}

    if msg_type == "cmd.mute":
        actor = str(data.get("userName") or "Discord user")
        changed = runtime_state.voice_ear.set_transcription_muted(True, source="discord", actor=actor) if runtime_state.voice_ear else False
        return {"ok": True, "muted": True, "changed": changed}

    if msg_type == "cmd.listen":
        actor = str(data.get("userName") or "Discord user")
        changed = runtime_state.voice_ear.set_transcription_muted(False, source="discord", actor=actor) if runtime_state.voice_ear else False
        return {"ok": True, "muted": False, "changed": changed}

    if msg_type == "cmd.parse_reminder_time":
        live_cfg = config_store.get()
        now_utc = ntp_clock.now_utc()
        when_text = str(data.get("whenText") or "").strip()
        due_utc, err = await parse_reminder_time_with_fallback(
            when_text,
            cfg=live_cfg,
            now_utc=now_utc,
        )
        if due_utc is None:
            return {"ok": False, "error": err or "Could not parse reminder time."}
        return {
            "ok": True,
            "dueAtUtc": due_utc,
            "formattedLocal": format_local_dt(due_utc, live_cfg.timezone),
            "timezone": live_cfg.timezone,
        }

    if msg_type == "cmd.create_message_reminder":
        live_cfg = config_store.get()
        now_utc = ntp_clock.now_utc()
        user_id = str(data.get("userId") or "").strip()
        user_name = str(data.get("userName") or "User").strip() or "User"
        source_channel_id = str(data.get("sourceChannelId") or "").strip()
        source_message_id = str(data.get("sourceMessageId") or "").strip()
        guild_id = str(data.get("guildId") or "").strip()
        message_url = str(data.get("messageUrl") or "").strip()
        message_author_id = str(data.get("messageAuthorId") or "").strip()
        message_author_name = str(data.get("messageAuthorName") or "").strip()
        message_excerpt = str(data.get("messageExcerpt") or "").strip()[:300]
        raw_task = str(data.get("task") or "").strip()
        task = raw_task or message_excerpt or "Revisit this message"
        delivery_mode = str(data.get("deliveryMode") or "channel_reply").strip()
        if delivery_mode not in ("channel_reply", "dm_private"):
            delivery_mode = "channel_reply"

        try:
            due_utc = float(data.get("dueAtUtc"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "Invalid reminder timestamp."}

        if due_utc <= (now_utc - 10):
            return {
                "ok": False,
                "error": f"Target time {format_local_dt(due_utc, live_cfg.timezone)} is already in the past.",
            }

        raw_targets = data.get("mentionTargets") if isinstance(data.get("mentionTargets"), dict) else {}
        mention_targets = {
            "userIds": [str(u).strip() for u in (raw_targets.get("userIds") or []) if str(u).strip().isdigit()],
            "roleIds": [str(r).strip() for r in (raw_targets.get("roleIds") or []) if str(r).strip().isdigit()],
            "mentionHere": bool(raw_targets.get("mentionHere", False)),
            "labels": [str(lbl).strip() for lbl in (raw_targets.get("labels") or []) if str(lbl).strip()],
        }

        row = reminder_store.create(
            user_id=user_id or "discord",
            user_name=user_name,
            task=task,
            due_at_utc=due_utc,
            channel_id=source_channel_id or "default",
            created_at_utc=now_utc,
            delivery_mode=delivery_mode,
            guild_id=guild_id or None,
            source_channel_id=source_channel_id or None,
            source_message_id=source_message_id or None,
            message_url=message_url or None,
            message_author_id=message_author_id or None,
            message_author_name=message_author_name or None,
            message_excerpt=message_excerpt or None,
            mention_targets=mention_targets,
        )
        when_str = format_local_dt(row["due_at_utc"], live_cfg.timezone)
        audience_lbl = ", ".join(mention_targets["labels"]) if mention_targets["labels"] else user_name
        telemetry.emit(
            "REMINDER",
            f"Message reminder #{row['id']} ({delivery_mode}) set by {user_name} for {audience_lbl}: '{task}' at {when_str}",
            "INFO",
        )
        return {"ok": True, "reminder": row, "formattedLocal": when_str}

    if msg_type == "event.vc_member_join":
        claimed = runtime_state.gratification_manager.handle_member_join(
            user_id=str(data.get("userId") or ""),
            user_name=str(data.get("userName") or ""),
            channel_id=str(data.get("channelId") or "default"),
            channel_name=str(data.get("channelName") or ""),
            from_join_event=bool(data.get("fromJoinEvent", True)),
        )
        return {"ok": True, "claimed": claimed}

    if msg_type == "cmd.list_characters":
        live_cfg = config_store.get()
        return {
            "ok": True,
            "activeCharacterId": live_cfg.active_profile_id,
            "cooldownRemainingSec": character_director.get_cooldown_remaining(),
            "cooldownSec": character_director.cooldown_sec,
            "characters": character_director.get_roster_summary(live_cfg),
        }

    if msg_type == "cmd.switch_character":
        actor = str(data.get("userName") or "Discord user")
        slash_user_id = str(data.get("userId") or "")
        slash_channel_id = str(data.get("channelId") or "default")
        raw_query = str(data.get("character") or "").strip()
        live_cfg = config_store.get()
        resolved = character_director.resolve(raw_query, cfg=live_cfg)
        status = resolved["status"]

        if status == "not_found":
            return {
                "ok": False,
                "code": "not_found",
                "error": f"No character profile matched '{raw_query}'.",
                "characters": character_director.get_roster_summary(live_cfg),
            }
        if status == "ambiguous":
            return {
                "ok": False,
                "code": "ambiguous",
                "error": f"'{raw_query}' matched multiple characters.",
                "matches": [
                    {"id": p.id, "name": p.name, "discordNickname": p.discord_nickname or ""}
                    for p in resolved["matches"]
                ],
            }

        target_prof = resolved["profile"]
        if target_prof.id == live_cfg.active_profile_id:
            return {
                "ok": True,
                "alreadyActive": True,
                "profileId": target_prof.id,
                "profileName": target_prof.name,
                "discordNickname": target_prof.discord_nickname or "",
                "cooldownRemainingSec": character_director.get_cooldown_remaining(),
                "cooldownSec": character_director.cooldown_sec,
            }

        if character_director.has_pending_handoff():
            return {
                "ok": False,
                "code": "in_progress",
                "error": "A character sign-off handoff is already in progress — try again in a few seconds.",
            }

        prev_char = character_director.active
        services = build_character_services()
        res = await character_director.switch_character(
            target_prof.id,
            services=services,
            actor=actor,
            user_id=slash_user_id,
            channel_id=slash_channel_id,
            source="discord_slash",
            reason="discord_slash_switch",
            enforce_cooldown=True,
            emit_transcript_notice=True,
            speak_arrival=False,
        )

        if res.get("ok") and runtime_state.voice_ear is not None and bot_client.base_url():
            try:
                if await bot_client.is_vc_connected():
                    incoming_char = character_director.active
                    arrival_ctx = CharacterTransitionContext(
                        user_id=slash_user_id,
                        user_name=actor,
                        channel_id=slash_channel_id,
                        actor=actor,
                        source="discord_slash",
                        reason="discord_slash_switch",
                    )

                    async def _speak_slash_arrival() -> None:
                        await incoming_char.on_enter(
                            prev_char,
                            arrival_ctx,
                            services,
                            speak_arrival=True,
                        )

                    asyncio.create_task(
                        runtime_state.voice_ear.run_exclusive_transition(
                            _speak_slash_arrival,
                            target_user_id=slash_user_id or None,
                        )
                    )
            except Exception as exc:
                telemetry.emit("SYSTEM", f"Slash switch arrival greeting skipped: {exc}", "DEBUG")

        return res

    if msg_type == "cmd.discord_text_turn":
        return await run_discord_text_turn(data)

    if msg_type == "cmd.urgent":
        return await run_urgent_vc_command(data)

    return {"ok": False, "error": f"Unknown control message type: {msg_type}"}
