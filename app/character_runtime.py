from abc import ABC
import asyncio
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Coroutine, Dict, List, Optional, Sequence, Type

from app.config import CharacterProfile, config_store
from app.event_notifier import event_notifier
from app.memory import memory_store
from app.prompt_compiler import DiscordUserContext, compile_system_prompt
from app.telemetry import telemetry


@dataclass
class CharacterTransitionContext:
    """Contextual metadata passed into character on_exit / on_enter lifecycle hooks."""

    user_id: str = ""
    user_name: str = ""
    channel_id: str = "default"
    actor: str = ""
    source: str = "discord"
    reason: str = "switch"


@dataclass
class CharacterRuntimeServices:
    """Decoupled app-level side-effect delegates wired once by the host server."""

    sync_discord_fn: Callable[[Any, str], Coroutine[Any, Any, Dict[str, Any]]]
    push_state_fn: Callable[[], None]
    speak_arrival_fn: Optional[
        Callable[["BaseCharacter", str, CharacterTransitionContext], Coroutine[Any, Any, Optional[str]]]
    ] = None


def _normalize_lookup(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9\s]", " ", stripped.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


class BaseCharacter(ABC):
    """
    Base runtime actor wrapping a persisted CharacterProfile DataAsset.
    Mirrors Unreal's ACharacter lifecycle (compile_prompt, signoff/arrival guidance, on_exit, on_enter)
    so all personas share a clean contract and future subclasses can override hooks individually.
    """

    def __init__(self, profile: CharacterProfile) -> None:
        self.profile = profile

    @property
    def id(self) -> str:
        return self.profile.id

    @property
    def name(self) -> str:
        return self.profile.name

    @property
    def discord_nickname(self) -> str:
        return self.profile.discord_nickname or ""

    @property
    def model_profile_id(self) -> str:
        return self.profile.model_profile_id

    def compile_prompt(
        self,
        cfg: Any,
        *,
        user_context: Optional[DiscordUserContext] = None,
        extra_runtime_notes: Optional[Sequence[str]] = None,
        available_characters: Optional[Sequence[Dict[str, Any]]] = None,
        include_switch_directive: bool = True,
    ) -> str:
        notes: List[str] = [str(n).strip() for n in (extra_runtime_notes or []) if str(n or "").strip()]

        if include_switch_directive:
            roster = list(available_characters or [])
            roster_parts = []
            for item in roster:
                c_name = str(item.get("name") or item.get("id") or "").strip()
                c_nick = str(item.get("discordNickname") or "").strip()
                tag = " [ACTIVE]" if item.get("active") else ""
                if c_nick and c_nick.lower() != c_name.lower():
                    roster_parts.append(f"{c_name} (nick: {c_nick}){tag}")
                else:
                    roster_parts.append(f"{c_name}{tag}")
            roster_inline = ", ".join(roster_parts) if roster_parts else self.name
            nick_clause = f" (Discord nickname: '{self.discord_nickname}')" if self.discord_nickname else ""
            notes.append(
                f"RUNTIME CAPABILITY — CHARACTER SWITCHING ENABLED: You are currently active as '{self.name}'{nick_clause}. "
                f"You HAVE live tools 'switch_character_profile' and 'list_character_profiles'. "
                f"Available profiles: {roster_inline}. "
                "NEVER claim you cannot change characters or profiles. "
                "If someone asks to switch or become another character, call 'switch_character_profile' silently FIRST "
                "with NO spoken refusal or pre-tool commentary; deliver your brief farewell only after the tool confirms the handoff."
            )

        return compile_system_prompt(
            cfg,
            user_context=user_context,
            runtime_notes=notes,
        )

    def build_signoff_instruction(
        self,
        target: "BaseCharacter",
        *,
        actor: str = "",
    ) -> str:
        who = f" as requested by {actor}" if actor else ""
        return (
            f"Character switch to '{target.name}' is ARMED{who} and will activate immediately after "
            f"your farewell finishes playing. Reluctantly or naturally comply in character as '{self.name}': "
            f"acknowledge you are handing the mic over to {target.name} right now with a brief 1-sentence "
            "in-character sign-off. Do NOT claim the switch cannot happen."
        )

    def build_arrival_instruction(
        self,
        previous: Optional["BaseCharacter"],
        *,
        actor: str = "",
    ) -> str:
        prev_name = previous.name if previous else "the previous character"
        who = f" (requested by {actor})" if actor else ""
        return (
            f"You just took over the Discord voice channel as '{self.name}' from '{prev_name}'{who}. "
            "Speak ONE brief, punchy in-character arrival sentence announcing you have taken over. "
            "Stay 100% in persona. No markdown, no emojis, and no technical talk about tools or profiles."
        )

    def fallback_arrival_line(self) -> str:
        acks = [a.strip() for a in (self.profile.wake_acknowledgments or []) if str(a or "").strip()]
        if acks:
            return acks[0]
        return f"{self.name} is here."

    async def on_exit(
        self,
        next_character: "BaseCharacter",
        ctx: CharacterTransitionContext,
    ) -> None:
        """Runs right before activating next_character (ensures outgoing sign-off posts under outgoing identity)."""
        await event_notifier.flush(timeout=1.5)

    async def on_enter(
        self,
        previous_character: Optional["BaseCharacter"],
        ctx: CharacterTransitionContext,
        services: CharacterRuntimeServices,
        *,
        speak_arrival: bool = True,
    ) -> Optional[str]:
        """Runs right after Discord identity & voice profile activate for this character."""
        if not speak_arrival or services.speak_arrival_fn is None:
            return None
        instruction = self.build_arrival_instruction(previous_character, actor=ctx.actor)
        return await services.speak_arrival_fn(self, instruction, ctx)


class ConfiguredCharacter(BaseCharacter):
    """Concrete runtime actor instantiated for standard persisted CharacterProfiles."""


_CHARACTER_CLASS_REGISTRY: Dict[str, Type[BaseCharacter]] = {}


def register_character_class(profile_id: str, cls: Type[BaseCharacter]) -> None:
    """Allows registering custom BaseCharacter subclasses for specific profile IDs."""
    _CHARACTER_CLASS_REGISTRY[profile_id] = cls


class CharacterDirector:
    """
    Stage Manager coordinating the live BaseCharacter instance, fuzzy character lookup,
    shared Discord switch cooldown, memory handoff tagging, and post-TTS transitions.
    """

    def __init__(
        self,
        *,
        cooldown_sec: Optional[int] = None,
    ) -> None:
        raw_cd = os.getenv("CHARACTER_SWITCH_COOLDOWN_SEC", "30") if cooldown_sec is None else str(cooldown_sec)
        self.cooldown_sec: int = max(0, int(raw_cd))
        self._active: Optional[BaseCharacter] = None
        self._last_discord_switch_ts: float = 0.0
        self._pending_handoff: Optional[Dict[str, Any]] = None
        self._switch_lock = asyncio.Lock()

    def _instantiate(self, profile: CharacterProfile) -> BaseCharacter:
        cls = _CHARACTER_CLASS_REGISTRY.get(profile.id, ConfiguredCharacter)
        return cls(profile)

    @property
    def active(self) -> BaseCharacter:
        cfg = config_store.get()
        pid = cfg.active_profile_id
        prof = cfg.profiles.get(pid)
        if prof is None and cfg.profiles:
            pid, prof = next(iter(cfg.profiles.items()))
        if self._active is None or (prof is not None and self._active.id != prof.id) or self._active.profile != prof:
            if prof is not None:
                self._active = self._instantiate(prof)
        return self._active  # type: ignore[return-value]

    def refresh_active(self, *, reset_cooldown: bool = False) -> BaseCharacter:
        if reset_cooldown:
            self._last_discord_switch_ts = 0.0
        self._active = None
        return self.active

    def get_cooldown_remaining(self) -> int:
        if self.cooldown_sec <= 0 or self._last_discord_switch_ts <= 0:
            return 0
        elapsed = time.monotonic() - self._last_discord_switch_ts
        remaining = self.cooldown_sec - elapsed
        if remaining <= 0:
            return 0
        return int(remaining) + (1 if remaining - int(remaining) > 0.05 else 0)

    def has_pending_handoff(self) -> bool:
        return self._pending_handoff is not None

    def clear_pending_handoff(self) -> None:
        self._pending_handoff = None

    def get_roster_summary(self, cfg: Optional[Any] = None) -> List[Dict[str, Any]]:
        cfg_obj = cfg or config_store.get()
        active_id = getattr(cfg_obj, "active_profile_id", "") or ""
        profiles = getattr(cfg_obj, "profiles", None) or {}
        roster: List[Dict[str, Any]] = []
        for pid, prof in profiles.items():
            summary_src = (prof.anchor_description or prof.system_prompt or "").strip()
            summary = summary_src[:110].rstrip() + ("…" if len(summary_src) > 110 else "")
            roster.append(
                {
                    "id": pid,
                    "name": prof.name,
                    "discordNickname": prof.discord_nickname or "",
                    "active": pid == active_id,
                    "summary": summary,
                }
            )
        return roster

    def build_ws_state(self, cfg: Optional[Any] = None) -> Dict[str, Any]:
        cfg_obj = cfg or config_store.get()
        return {
            "activeCharacterId": cfg_obj.active_profile_id,
            "characters": [
                {
                    "id": item["id"],
                    "name": item["name"],
                    "discordNickname": item["discordNickname"],
                }
                for item in self.get_roster_summary(cfg_obj)
            ],
        }

    def resolve(self, query: str, cfg: Optional[Any] = None) -> Dict[str, Any]:
        cfg_obj = cfg or config_store.get()
        profiles = getattr(cfg_obj, "profiles", None) or {}
        raw = (query or "").strip()
        if not raw or not profiles:
            return {"status": "not_found", "matches": []}

        # 1. Exact ID match (case-insensitive)
        for pid, prof in profiles.items():
            if pid.lower() == raw.lower():
                return {"status": "matched", "profile": prof}

        q_norm = _normalize_lookup(raw)
        if not q_norm:
            return {"status": "not_found", "matches": []}

        # 2. Exact normalized match on id, display name, or Discord nickname
        exact_matches = []
        for pid, prof in profiles.items():
            candidates = {
                _normalize_lookup(pid),
                _normalize_lookup(prof.name),
                _normalize_lookup(prof.discord_nickname),
            }
            candidates.discard("")
            if q_norm in candidates:
                exact_matches.append(prof)
        if len(exact_matches) == 1:
            return {"status": "matched", "profile": exact_matches[0]}
        if len(exact_matches) > 1:
            return {"status": "ambiguous", "matches": exact_matches}

        # 3. Substring / token match across normalized fields (e.g. "zizek" -> "Slavoj Žižek")
        q_tokens = set(q_norm.split())
        partial_matches = []
        for pid, prof in profiles.items():
            haystack = " ".join(
                part
                for part in (
                    _normalize_lookup(pid),
                    _normalize_lookup(prof.name),
                    _normalize_lookup(prof.discord_nickname),
                )
                if part
            )
            if not haystack:
                continue
            hay_tokens = set(haystack.split())
            if q_norm in haystack or (q_tokens and q_tokens.issubset(hay_tokens)):
                partial_matches.append(prof)
        if len(partial_matches) == 1:
            return {"status": "matched", "profile": partial_matches[0]}
        if len(partial_matches) > 1:
            return {"status": "ambiguous", "matches": partial_matches}

        # 4. Reverse substring (e.g. query contains profile name/nickname)
        reverse_matches = []
        for pid, prof in profiles.items():
            fields = [
                _normalize_lookup(prof.name),
                _normalize_lookup(prof.discord_nickname),
                _normalize_lookup(pid),
            ]
            if any(f and len(f) >= 3 and f in q_norm for f in fields):
                reverse_matches.append(prof)
        if len(reverse_matches) == 1:
            return {"status": "matched", "profile": reverse_matches[0]}
        if len(reverse_matches) > 1:
            return {"status": "ambiguous", "matches": reverse_matches}

        return {"status": "not_found", "matches": []}

    def build_tools(self) -> List[Dict[str, Any]]:
        roster_lines = [
            (
                f"- {item['id']}: \"{item['name']}\""
                + (f" (nick=\"{item['discordNickname']}\")" if item["discordNickname"] else "")
                + (" [CURRENTLY ACTIVE]" if item["active"] else "")
            )
            for item in self.get_roster_summary()
        ]
        roster_hint = "\n".join(roster_lines) if roster_lines else "(none)"
        return [
            {
                "type": "function",
                "function": {
                    "name": "list_character_profiles",
                    "description": (
                        "List all configured character profiles you can switch into, including which one is currently active. "
                        "Call this whenever someone asks who else you can be or what characters are available."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "switch_character_profile",
                    "description": (
                        "Switch your active character profile (persona, voice, Discord nickname, avatar, and webhook) "
                        "to another configured character. Call this silently BEFORE speaking whenever a user asks you "
                        "to change, switch, or become another character.\n"
                        f"Available characters:\n{roster_hint}"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "character": {
                                "type": "string",
                                "description": "Character profile ID, display name, or Discord nickname to switch to.",
                            }
                        },
                        "required": ["character"],
                    },
                },
            },
        ]

    def arm_voice_handoff(
        self,
        query: str,
        *,
        user_id: str,
        user_name: str,
        channel_id: str = "default",
    ) -> Dict[str, Any]:
        """Validates target & cooldown and arms a one-shot handoff waiting for the current character's sign-off."""
        live_cfg = config_store.get()
        resolved = self.resolve(query, cfg=live_cfg)
        status = resolved["status"]

        if status == "not_found":
            avail = ", ".join(p.name for p in live_cfg.profiles.values())
            return {
                "ok": False,
                "status_code": 404,
                "note": f"No character profile matched '{query}'. Available character profiles: {avail}.",
            }
        if status == "ambiguous":
            names = ", ".join(p.name for p in resolved["matches"])
            return {
                "ok": False,
                "status_code": 409,
                "note": f"'{query}' matched multiple character profiles: {names}. Ask the user which one they want.",
            }

        target_prof = resolved["profile"]
        if target_prof.id == live_cfg.active_profile_id:
            return {
                "ok": False,
                "status_code": 200,
                "detail": "already_active",
                "profile_id": target_prof.id,
                "note": f"You are already active as '{target_prof.name}'. Tell the user briefly in persona.",
            }

        if self._pending_handoff is not None:
            return {
                "ok": False,
                "status_code": 429,
                "detail": "switch_in_progress",
                "note": "A character handoff is already in progress. Tell the user to wait a second.",
            }

        rem = self.get_cooldown_remaining()
        if rem > 0:
            return {
                "ok": False,
                "status_code": 429,
                "cooldownRemainingSec": rem,
                "note": (
                    f"Character switching is on cooldown for {rem} more second{'s' if rem != 1 else ''} "
                    "to prevent spam. Tell the user concisely in persona."
                ),
            }

        target_char = self._instantiate(target_prof)
        outgoing_char = self.active
        self._pending_handoff = {
            "target_id": target_prof.id,
            "user_id": user_id,
            "user_name": user_name,
            "channel_id": channel_id,
            "actor": user_name,
            "source": "voice",
            "reason": "voice_switch",
        }
        return {
            "ok": True,
            "status_code": 200,
            "profile_id": target_prof.id,
            "profile_name": target_prof.name,
            "note": outgoing_char.build_signoff_instruction(target_char, actor=user_name),
        }

    async def execute_pending_handoff(
        self,
        services: CharacterRuntimeServices,
        *,
        speak_arrival: bool = True,
    ) -> Optional[Dict[str, Any]]:
        pending = self._pending_handoff
        self._pending_handoff = None
        if not pending:
            return None
        return await self.switch_character(
            pending["target_id"],
            services=services,
            actor=pending.get("actor", ""),
            user_id=pending.get("user_id", ""),
            channel_id=pending.get("channel_id", "default"),
            source=pending.get("source", "voice"),
            reason=pending.get("reason", "voice_switch"),
            enforce_cooldown=False,
            emit_transcript_notice=True,
            speak_arrival=speak_arrival,
        )

    async def switch_character(
        self,
        target_profile_id: str,
        *,
        services: CharacterRuntimeServices,
        actor: str = "",
        user_id: str = "",
        channel_id: str = "default",
        source: str = "discord",
        reason: str = "switch",
        enforce_cooldown: bool = False,
        emit_transcript_notice: bool = True,
        speak_arrival: bool = True,
    ) -> Dict[str, Any]:
        """Executes outgoing.on_exit -> activate -> memory tag/purge -> Discord sync -> incoming.on_enter."""
        async with self._switch_lock:
            if enforce_cooldown:
                rem = self.get_cooldown_remaining()
                if rem > 0:
                    return {
                        "ok": False,
                        "code": "cooldown",
                        "cooldownRemainingSec": rem,
                        "cooldownSec": self.cooldown_sec,
                        "error": f"Character switching is on cooldown for {rem} more second{'s' if rem != 1 else ''}.",
                    }

            before_cfg = config_store.get()
            target_prof = before_cfg.profiles.get(target_profile_id)
            if target_prof is None:
                return {"ok": False, "code": "not_found", "error": f"Character profile '{target_profile_id}' not found"}

            outgoing_char = self.active
            incoming_char = self._instantiate(target_prof)
            ctx = CharacterTransitionContext(
                user_id=user_id,
                user_name=actor or user_id or "User",
                channel_id=channel_id,
                actor=actor,
                source=source,
                reason=reason,
            )

            # 1. Outgoing character teardown / webhook flush under outgoing identity
            await outgoing_char.on_exit(incoming_char, ctx)

            # 2. Activate new CharacterProfile + linked ModelProfile (prompt, LLM, TTS voice, Discord identity)
            try:
                updated = config_store.activate_profile(target_profile_id)
            except KeyError as exc:
                return {"ok": False, "code": "not_found", "error": str(exc)}

            incoming_char = self._instantiate(updated.profiles[target_profile_id])
            self._active = incoming_char
            if source in ("voice", "discord_slash", "discord"):
                self._last_discord_switch_ts = time.monotonic()

            services.push_state_fn()

            # 3. Purge stale switch-refusal turns & record handoff marker in short-term memory
            _, purged_count = memory_store.record_character_handoff(
                from_name=outgoing_char.name,
                to_name=incoming_char.name,
                actor=actor,
                user_id=user_id,
                channel_id=channel_id,
            )
            if purged_count:
                telemetry.emit(
                    "MEMORY",
                    f"Purged {purged_count} stale switch-refusal turn(s) during handoff to '{incoming_char.name}'",
                    "INFO",
                )

            # 4. Push Discord nickname, avatar & webhook identity to Bot Gateway
            discord_sync = await services.sync_discord_fn(updated, reason)

            if emit_transcript_notice:
                event_notifier.emit_character_change(
                    incoming_char.name,
                    nickname=incoming_char.discord_nickname,
                    actor=actor,
                    previous_name=outgoing_char.name,
                )
                await event_notifier.flush(timeout=1.0)

            telemetry.emit(
                "SYSTEM",
                (
                    f"Character switched via {source} -> '{incoming_char.name}' "
                    f"(from '{outgoing_char.name}', by {actor or 'user'}, model={incoming_char.model_profile_id} -> "
                    f"{updated.llm_provider}/{updated.llm_model}, TTS={updated.tts_voice})"
                ),
                "INFO",
            )

            # 5. Incoming character entry / arrival greeting in its own TTS voice
            arrival_text: Optional[str] = None
            if speak_arrival:
                arrival_text = await incoming_char.on_enter(
                    outgoing_char,
                    ctx,
                    services,
                    speak_arrival=True,
                )

            return {
                "ok": True,
                "profileId": incoming_char.id,
                "profileName": incoming_char.name,
                "discordNickname": incoming_char.discord_nickname,
                "previousName": outgoing_char.name,
                "cooldownSec": self.cooldown_sec,
                "discordSync": discord_sync,
                "arrivalLine": arrival_text or "",
            }


character_director = CharacterDirector()
