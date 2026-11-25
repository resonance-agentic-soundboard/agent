import json
import logging
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.avatars import (
    copy_avatar_file,
    delete_avatar_file,
    read_avatar_data_uri as _read_avatar_data_uri,
    resolve_avatar_path,
    save_avatar_file,
)
from app.presets import (
    BLUNT_RES_PROMPT,
    DEFAULT_SLEEP_PHRASES,
    DEFAULT_WAKE_ACKS,
    DEFAULT_WAKE_PHRASES,
    normalize_google_api_tier,
    normalize_tts_model_for_provider,
    normalize_tts_voice_for_provider,
)
from app.schemas import (
    AGENT_RUNTIME_CONFIG_KEYS,
    CHARACTER_BUNDLED_FIELDS,
    MODEL_PROFILE_BUNDLED_FIELDS,
    AgentConfig,
    AgentConfigImportRequest,
    CharacterImportRequest,
    CharacterProfile,
    ConfigUpdate,
    ModelProfile,
    ModelProfileImportRequest,
    ModelProfileSaveRequest,
    ProfileSaveRequest,
    default_model_profiles,
    default_profiles,
)

logger = logging.getLogger("resonance-agent.config")


def _utc_iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class ConfigStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._avatars_dir = path.parent / "avatars"
        self._avatars_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._config = self._load()

    @staticmethod
    def _normalize_provider_name(name: str) -> str:
        return re.sub(r"[^a-z0-9_-]", "", name.lower().strip())

    @staticmethod
    def _normalize_slug(text: str, fallback: str = "profile") -> str:
        return re.sub(r"[^a-z0-9_-]+", "_", text.lower().strip()).strip("_-") or fallback

    def _sync_keys_locked(self, cfg: AgentConfig) -> None:
        vault: Dict[str, str] = {}
        for k, v in (cfg.api_keys or {}).items():
            nk = self._normalize_provider_name(k)
            if nk and v and v.strip():
                vault[nk] = v.strip()

        if cfg.openai_api_key and "openai" not in vault:
            vault["openai"] = cfg.openai_api_key.strip()
        if cfg.google_api_key and "google" not in vault:
            vault["google"] = cfg.google_api_key.strip()
        if cfg.bot_api_key and "bot" not in vault:
            vault["bot"] = cfg.bot_api_key.strip()
        if cfg.custom_api_key and not any(k not in {"openai", "google", "bot"} for k in vault):
            vault["custom"] = cfg.custom_api_key.strip()

        cfg.api_keys = vault
        cfg.openai_api_key = vault.get("openai", "")
        cfg.google_api_key = vault.get("google", "")
        cfg.bot_api_key = vault.get("bot", "")

        url_lower = (cfg.llm_base_url or "").lower()
        matched_custom = ""
        for k, v in vault.items():
            if k not in {"openai", "google", "bot"} and k in url_lower:
                matched_custom = v
                break
        if not matched_custom:
            matched_custom = (
                vault.get("openai_compat")
                or vault.get("custom")
                or next((v for k, v in vault.items() if k not in {"openai", "google", "bot"}), "")
            )
        cfg.custom_api_key = matched_custom

    def _apply_model_profile_locked(self, cfg: AgentConfig, model_profile_id: str) -> None:
        mp = cfg.model_profiles.get(model_profile_id)
        if not mp and cfg.model_profiles:
            mp = next(iter(cfg.model_profiles.values()))
        if not mp:
            return
        mp.tts_voice = normalize_tts_voice_for_provider(mp.tts_provider, mp.tts_voice)
        mp.tts_model = normalize_tts_model_for_provider(mp.tts_provider, mp.tts_model)
        cfg.active_model_profile_id = mp.id
        cfg.model_profile_id = mp.id
        cfg.llm_provider = mp.llm_provider
        cfg.llm_base_url = mp.llm_base_url
        cfg.llm_model = mp.llm_model
        cfg.temperature = mp.temperature
        cfg.max_tokens = mp.max_tokens
        cfg.tts_provider = mp.tts_provider
        cfg.tts_voice = mp.tts_voice
        cfg.tts_style = mp.tts_style
        cfg.tts_model = mp.tts_model
        cfg.stt_provider = mp.stt_provider
        cfg.stt_model = mp.stt_model
        cfg.whisper_model = mp.whisper_model
        cfg.vad_silence_ms = mp.vad_silence_ms

    def _load(self) -> AgentConfig:
        if self._path.exists():
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                prior_schema = int(raw.get("persona_schema_version") or 0)

                if "model_profiles" not in raw or not raw["model_profiles"]:
                    default_mps = {k: v.model_dump() for k, v in default_model_profiles().items()}
                    default_mps["default_openai"].update(
                        {
                            "llm_provider": raw.get("llm_provider", "openai"),
                            "llm_base_url": raw.get("llm_base_url", "https://api.openai.com/v1"),
                            "llm_model": raw.get("llm_model", "gpt-4o"),
                            "temperature": raw.get("temperature", 0.75),
                            "max_tokens": raw.get("max_tokens", 180),
                            "tts_provider": raw.get("tts_provider", "edge"),
                            "tts_voice": raw.get("tts_voice", "en-GB-RyanNeural"),
                            "tts_style": raw.get("tts_style", "Speak in a flat, deadpan, unimpressed tone"),
                            "tts_model": raw.get("tts_model", "tts-1"),
                            "stt_provider": raw.get("stt_provider", "openai"),
                            "stt_model": raw.get("stt_model", "gpt-4o-mini-transcribe"),
                            "whisper_model": raw.get("whisper_model", "base.en"),
                            "vad_silence_ms": raw.get("vad_silence_ms", 450),
                        }
                    )
                    raw["model_profiles"] = default_mps
                    raw["active_model_profile_id"] = "default_openai"

                if "profiles" not in raw or not raw["profiles"]:
                    defaults = default_profiles()
                    defaults["custom_legacy"] = CharacterProfile(
                        id="custom_legacy",
                        name="Previous Saved Setup",
                        model_profile_id="default_openai",
                        system_prompt=raw.get("system_prompt", BLUNT_RES_PROMPT),
                        anchor_description=raw.get("anchor_description", ""),
                        wake_phrases=raw.get("wake_phrases", list(DEFAULT_WAKE_PHRASES)),
                        sleep_phrases=raw.get("sleep_phrases", list(DEFAULT_SLEEP_PHRASES)),
                        wake_acknowledgments=raw.get("wake_acknowledgments", list(DEFAULT_WAKE_ACKS)),
                    )
                    raw["profiles"] = {k: v.model_dump() for k, v in defaults.items()}
                    raw["active_profile_id"] = "custom_legacy"

                if prior_schema < 3:
                    builtin_chars = default_profiles()
                    global_wake = raw.get("wake_phrases") or list(DEFAULT_WAKE_PHRASES)
                    global_sleep = raw.get("sleep_phrases") or list(DEFAULT_SLEEP_PHRASES)
                    for pid, pdata in (raw.get("profiles") or {}).items():
                        if isinstance(pdata, dict):
                            pdata.pop("emotional_vectors", None)
                            if not pdata.get("model_profile_id"):
                                pdata["model_profile_id"] = raw.get("active_model_profile_id", "default_openai")
                            if "wake_phrases" not in pdata or not pdata["wake_phrases"]:
                                pdata["wake_phrases"] = list(global_wake)
                            if "sleep_phrases" not in pdata or not pdata["sleep_phrases"]:
                                pdata["sleep_phrases"] = list(global_sleep)
                            if pid in builtin_chars:
                                bdef = builtin_chars[pid]
                                if not pdata.get("anchor_description"):
                                    pdata["anchor_description"] = bdef.anchor_description
                                has_any_pills = any(
                                    pdata.get(f)
                                    for f in (
                                        "personality_traits",
                                        "speech_quirks",
                                        "knowledge_focus",
                                        "positive_prompts",
                                        "negative_prompts",
                                        "conversation_examples",
                                    )
                                )
                                if not has_any_pills:
                                    pdata["personality_traits"] = list(bdef.personality_traits)
                                    pdata["speech_quirks"] = list(bdef.speech_quirks)
                                    pdata["knowledge_focus"] = list(bdef.knowledge_focus)
                                    pdata["positive_prompts"] = list(bdef.positive_prompts)
                                    pdata["negative_prompts"] = list(bdef.negative_prompts)
                                    pdata["conversation_examples"] = [e.model_dump() for e in bdef.conversation_examples]
                    if not raw.get("anchor_description") and raw.get("active_profile_id") in builtin_chars:
                        raw["anchor_description"] = builtin_chars[raw["active_profile_id"]].anchor_description

                if prior_schema < 4:
                    builtin_chars = default_profiles()
                    for pid, pdata in (raw.get("profiles") or {}).items():
                        if isinstance(pdata, dict):
                            if "discord_nickname" not in pdata and pid in builtin_chars:
                                pdata["discord_nickname"] = builtin_chars[pid].discord_nickname
                            pdata.setdefault("discord_avatar_url", "")
                            pdata.setdefault("discord_avatar_file", "")
                    active_pid = raw.get("active_profile_id")
                    active_p = (raw.get("profiles") or {}).get(active_pid)
                    if isinstance(active_p, dict):
                        if "discord_nickname" not in raw:
                            raw["discord_nickname"] = active_p.get("discord_nickname", "")
                        raw.setdefault("discord_avatar_url", active_p.get("discord_avatar_url", ""))
                        raw.setdefault("discord_avatar_file", active_p.get("discord_avatar_file", ""))
                    raw["persona_schema_version"] = 4

                cfg = AgentConfig(**raw)
                cfg.google_api_tier = normalize_google_api_tier(cfg.google_api_tier)
                cfg.tts_voice = normalize_tts_voice_for_provider(cfg.tts_provider, cfg.tts_voice)
                cfg.tts_model = normalize_tts_model_for_provider(cfg.tts_provider, cfg.tts_model)
                for mp in cfg.model_profiles.values():
                    mp.tts_voice = normalize_tts_voice_for_provider(mp.tts_provider, mp.tts_voice)
                    mp.tts_model = normalize_tts_model_for_provider(mp.tts_provider, mp.tts_model)
                self._sync_keys_locked(cfg)
                self._save(cfg)
                return cfg
            except Exception as exc:
                logger.warning("Failed to parse persisted %s (%s); reverting to defaults", self._path, exc)
        cfg = AgentConfig()
        self._sync_keys_locked(cfg)
        self._save(cfg)
        return cfg

    def _save(self, cfg: AgentConfig) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")

    def get(self) -> AgentConfig:
        with self._lock:
            return self._config.model_copy(deep=True)

    @staticmethod
    def _mask_secret(secret: str) -> str:
        if not secret:
            return ""
        return f"{secret[:4]}...{secret[-4:]}" if len(secret) >= 8 else "***"

    def get_public_dict(self) -> Dict[str, Any]:
        cfg = self.get()
        data = cfg.model_dump()
        raw_vault = data.pop("api_keys", {}) or {}
        data["api_keys_masked"] = {k: self._mask_secret(v) for k, v in raw_vault.items() if v}

        for k in [
            "openai_api_key",
            "google_api_key",
            "custom_api_key",
            "bot_api_key",
        ]:
            val = data.pop(k, "")
            data[f"{k}_set"] = bool(val)
            data[f"{k}_mask"] = self._mask_secret(val)

        data["builtin_profile_ids"] = list(default_profiles().keys())
        data["builtin_model_profile_ids"] = list(default_model_profiles().keys())
        return data

    def set_api_key(self, provider: str, api_key: str) -> AgentConfig:
        norm = self._normalize_provider_name(provider)
        if not norm:
            raise ValueError("Provider name cannot be empty")
        if not api_key or not api_key.strip():
            raise ValueError("API key value cannot be empty")

        with self._lock:
            self._config.api_keys[norm] = api_key.strip()
            self._sync_keys_locked(self._config)
            self._save(self._config)
            return self._config.model_copy(deep=True)

    def delete_api_key(self, provider: str) -> AgentConfig:
        norm = self._normalize_provider_name(provider)
        with self._lock:
            if norm not in self._config.api_keys:
                raise KeyError(f"No API key saved for '{provider}'")
            del self._config.api_keys[norm]
            self._sync_keys_locked(self._config)
            self._save(self._config)
            return self._config.model_copy(deep=True)

    def _safe_avatar_stem(self, profile_id: str) -> str:
        return self._normalize_slug(profile_id, fallback="char")

    def _delete_avatar_file_locked(self, profile_id: str, filename: str = "") -> None:
        delete_avatar_file(self._avatars_dir, self._safe_avatar_stem(profile_id), filename)

    def _save_avatar_file_locked(self, profile_id: str, avatar_data: str) -> str:
        return save_avatar_file(self._avatars_dir, self._safe_avatar_stem(profile_id), avatar_data)

    def _copy_avatar_file_locked(self, source_profile_id: str, dest_profile_id: str) -> str:
        src_prof = self._config.profiles.get(source_profile_id)
        src_name = src_prof.discord_avatar_file if src_prof else ""
        return copy_avatar_file(self._avatars_dir, src_name, self._safe_avatar_stem(dest_profile_id))

    def get_avatar_path(self, profile_id: str) -> Optional[Path]:
        with self._lock:
            prof = self._config.profiles.get(profile_id)
            filename = prof.discord_avatar_file if prof else ""
        return resolve_avatar_path(self._avatars_dir, filename)

    def read_avatar_data_uri(self, profile_id: str) -> Optional[str]:
        with self._lock:
            prof = self._config.profiles.get(profile_id)
            filename = prof.discord_avatar_file if prof else ""
        return _read_avatar_data_uri(self._avatars_dir, filename)

    def update(self, patch: ConfigUpdate) -> AgentConfig:
        with self._lock:
            data = self._config.model_dump()
            updates = patch.model_dump(exclude_unset=True)

            avatar_data = updates.pop("avatar_data", None)
            clear_avatar = bool(updates.pop("clear_avatar", False))

            if "discord_nickname" in updates and updates["discord_nickname"] is not None:
                updates["discord_nickname"] = str(updates["discord_nickname"]).strip()[:32]
            if "discord_avatar_url" in updates and updates["discord_avatar_url"] is not None:
                updates["discord_avatar_url"] = str(updates["discord_avatar_url"]).strip()

            key_map = {
                "openai_api_key": "openai",
                "google_api_key": "google",
                "custom_api_key": "custom",
                "bot_api_key": "bot",
            }
            for field_name, vault_name in key_map.items():
                if updates.pop(f"clear_{field_name}", False):
                    data["api_keys"].pop(vault_name, None)
                    data[field_name] = ""
                elif updates.get(field_name):
                    data["api_keys"][vault_name] = updates[field_name].strip()
                else:
                    updates.pop(field_name, None)

            prev_pid = data.get("active_profile_id")
            prev_mp_id = data.get("active_model_profile_id")

            requested_pid = updates.get("active_profile_id")
            if requested_pid and requested_pid in (data.get("profiles") or {}) and requested_pid != prev_pid:
                target_char_base = data["profiles"][requested_pid]
                for field_name in CHARACTER_BUNDLED_FIELDS:
                    if field_name not in updates and field_name in target_char_base:
                        data[field_name] = target_char_base[field_name]

            data.update(updates)

            active_pid = data.get("active_profile_id")
            if active_pid and active_pid in (data.get("profiles") or {}):
                active_char_dict = data["profiles"][active_pid]
                if clear_avatar:
                    self._delete_avatar_file_locked(active_pid, active_char_dict.get("discord_avatar_file", ""))
                    active_char_dict["discord_avatar_file"] = ""
                    active_char_dict["discord_avatar_url"] = ""
                    data["discord_avatar_file"] = ""
                    data["discord_avatar_url"] = ""
                elif avatar_data:
                    saved_file = self._save_avatar_file_locked(active_pid, avatar_data)
                    active_char_dict["discord_avatar_file"] = saved_file
                    active_char_dict["discord_avatar_url"] = ""
                    data["discord_avatar_file"] = saved_file
                    data["discord_avatar_url"] = ""
                else:
                    incoming_url = updates.get("discord_avatar_url")
                    if incoming_url:
                        self._delete_avatar_file_locked(active_pid, active_char_dict.get("discord_avatar_file", ""))
                        active_char_dict["discord_avatar_file"] = ""
                        data["discord_avatar_file"] = ""
                    else:
                        data["discord_avatar_file"] = active_char_dict.get("discord_avatar_file", "")

                for field_name in CHARACTER_BUNDLED_FIELDS:
                    if field_name == "discord_avatar_file":
                        continue
                    if clear_avatar and field_name == "discord_avatar_url":
                        continue
                    if avatar_data and field_name == "discord_avatar_url":
                        continue
                    if field_name in updates:
                        active_char_dict[field_name] = data[field_name]

            if "google_api_tier" in updates:
                data["google_api_tier"] = normalize_google_api_tier(updates["google_api_tier"])

            if "tts_provider" in updates or "tts_voice" in updates:
                eff_prov = str(data.get("tts_provider") or "edge")
                data["tts_voice"] = normalize_tts_voice_for_provider(eff_prov, data.get("tts_voice"))
            if "tts_provider" in updates or "tts_model" in updates:
                eff_prov = str(data.get("tts_provider") or "edge")
                data["tts_model"] = normalize_tts_model_for_provider(eff_prov, data.get("tts_model"))

            has_model_field_edits = any(field_name in updates for field_name in MODEL_PROFILE_BUNDLED_FIELDS)
            requested_mp_id = updates.get("model_profile_id")
            switching_char_mp_only = bool(
                requested_mp_id
                and requested_mp_id in (data.get("model_profiles") or {})
                and requested_mp_id != prev_mp_id
                and not has_model_field_edits
            )

            active_mp_id = data.get("active_model_profile_id")
            if (
                not switching_char_mp_only
                and active_mp_id
                and active_mp_id in (data.get("model_profiles") or {})
            ):
                active_mp_dict = data["model_profiles"][active_mp_id]
                for field_name in MODEL_PROFILE_BUNDLED_FIELDS:
                    if field_name in updates:
                        active_mp_dict[field_name] = data[field_name]
                mp_prov = active_mp_dict.get("tts_provider", "edge")
                active_mp_dict["tts_voice"] = normalize_tts_voice_for_provider(
                    mp_prov,
                    active_mp_dict.get("tts_voice"),
                )
                active_mp_dict["tts_model"] = normalize_tts_model_for_provider(
                    mp_prov,
                    active_mp_dict.get("tts_model"),
                )

            cfg = AgentConfig(**data)

            if requested_mp_id and requested_mp_id in cfg.model_profiles and requested_mp_id != prev_mp_id:
                if not has_model_field_edits or updates.get("active_model_profile_id") == requested_mp_id:
                    self._apply_model_profile_locked(cfg, requested_mp_id)

            cfg.google_api_tier = normalize_google_api_tier(cfg.google_api_tier)
            cfg.tts_voice = normalize_tts_voice_for_provider(cfg.tts_provider, cfg.tts_voice)
            cfg.tts_model = normalize_tts_model_for_provider(cfg.tts_provider, cfg.tts_model)
            self._sync_keys_locked(cfg)
            self._config = cfg
            self._save(self._config)
            return self._config.model_copy(deep=True)

    def activate_profile(self, profile_id: str) -> AgentConfig:
        with self._lock:
            prof = self._config.profiles.get(profile_id)
            if not prof:
                raise KeyError(f"Character profile '{profile_id}' not found")

            self._config.active_profile_id = profile_id
            self._config.system_prompt = prof.system_prompt
            self._config.anchor_description = prof.anchor_description
            self._config.personality_traits = list(prof.personality_traits)
            self._config.speech_quirks = list(prof.speech_quirks)
            self._config.knowledge_focus = list(prof.knowledge_focus)
            self._config.positive_prompts = list(prof.positive_prompts)
            self._config.negative_prompts = list(prof.negative_prompts)
            self._config.conversation_examples = [e.model_copy() for e in prof.conversation_examples]
            self._config.wake_phrases = list(prof.wake_phrases)
            self._config.sleep_phrases = list(prof.sleep_phrases)
            self._config.wake_acknowledgments = list(prof.wake_acknowledgments)
            self._config.discord_nickname = prof.discord_nickname
            self._config.discord_avatar_url = prof.discord_avatar_url
            self._config.discord_avatar_file = prof.discord_avatar_file

            target_mp_id = (
                prof.model_profile_id
                if prof.model_profile_id in self._config.model_profiles
                else self._config.active_model_profile_id
            )
            self._apply_model_profile_locked(self._config, target_mp_id)
            prof.model_profile_id = self._config.active_model_profile_id

            self._sync_keys_locked(self._config)
            self._save(self._config)
            return self._config.model_copy(deep=True)

    def save_profile(self, req: ProfileSaveRequest) -> AgentConfig:
        with self._lock:
            pid = (req.profile_id or "").strip()
            is_new = not pid
            if is_new:
                slug = self._normalize_slug(req.name, fallback="char")
                pid = f"{slug}_{uuid.uuid4().hex[:4]}"

            existing = self._config.profiles.get(pid)
            mp_id = (
                req.model_profile_id
                if req.model_profile_id in self._config.model_profiles
                else self._config.active_model_profile_id
            )

            clean_nick = (req.discord_nickname or "").strip()[:32]
            clean_url = (req.discord_avatar_url or "").strip()
            avatar_file = existing.discord_avatar_file if existing else ""

            if req.clear_avatar:
                self._delete_avatar_file_locked(pid, avatar_file)
                avatar_file = ""
                clean_url = ""
            elif req.avatar_data:
                avatar_file = self._save_avatar_file_locked(pid, req.avatar_data)
                clean_url = ""
            elif clean_url:
                if avatar_file:
                    self._delete_avatar_file_locked(pid, avatar_file)
                avatar_file = ""
            elif is_new and req.copy_avatar_from:
                avatar_file = self._copy_avatar_file_locked(req.copy_avatar_from, pid)

            prof = CharacterProfile(
                id=pid,
                name=req.name.strip() or pid,
                model_profile_id=mp_id,
                system_prompt=req.system_prompt,
                anchor_description=req.anchor_description.strip(),
                personality_traits=list(req.personality_traits),
                speech_quirks=list(req.speech_quirks),
                knowledge_focus=list(req.knowledge_focus),
                positive_prompts=list(req.positive_prompts),
                negative_prompts=list(req.negative_prompts),
                conversation_examples=[e.model_copy() for e in req.conversation_examples],
                wake_phrases=list(req.wake_phrases),
                sleep_phrases=list(req.sleep_phrases),
                wake_acknowledgments=list(req.wake_acknowledgments),
                discord_nickname=clean_nick,
                discord_avatar_url=clean_url,
                discord_avatar_file=avatar_file,
            )
            self._config.profiles[pid] = prof
            self._save(self._config)
        return self.activate_profile(pid)

    def delete_profile(self, profile_id: str) -> AgentConfig:
        with self._lock:
            if len(self._config.profiles) <= 1:
                raise ValueError("Cannot delete the last remaining character profile.")
            if profile_id not in self._config.profiles:
                raise KeyError(f"Character profile '{profile_id}' not found")
            old_prof = self._config.profiles.pop(profile_id)
            self._delete_avatar_file_locked(profile_id, old_prof.discord_avatar_file)
            next_id = next(iter(self._config.profiles.keys()))

        if self._config.active_profile_id == profile_id:
            return self.activate_profile(next_id)
        with self._lock:
            self._save(self._config)
            return self._config.model_copy(deep=True)

    def reset_builtin_profile(self, profile_id: str) -> AgentConfig:
        defaults = default_profiles()
        if profile_id not in defaults:
            raise ValueError(f"Profile '{profile_id}' is not a built-in default character profile.")
        with self._lock:
            old_prof = self._config.profiles.get(profile_id)
            if old_prof and old_prof.discord_avatar_file:
                self._delete_avatar_file_locked(profile_id, old_prof.discord_avatar_file)
            restored = defaults[profile_id].model_copy(deep=True)
            if restored.model_profile_id not in self._config.model_profiles and self._config.model_profiles:
                restored.model_profile_id = next(iter(self._config.model_profiles.keys()))
            self._config.profiles[profile_id] = restored
            is_active = self._config.active_profile_id == profile_id
            if not is_active:
                self._save(self._config)
                return self._config.model_copy(deep=True)
        return self.activate_profile(profile_id)

    def activate_model_profile(self, model_profile_id: str) -> AgentConfig:
        with self._lock:
            if model_profile_id not in self._config.model_profiles:
                raise KeyError(f"Model profile '{model_profile_id}' not found")
            self._apply_model_profile_locked(self._config, model_profile_id)
            self._sync_keys_locked(self._config)
            self._save(self._config)
            return self._config.model_copy(deep=True)

    def save_model_profile(self, req: ModelProfileSaveRequest) -> AgentConfig:
        with self._lock:
            mp_id = self._normalize_slug(req.model_profile_id, fallback="") if req.model_profile_id else ""
            if not mp_id:
                slug = self._normalize_slug(req.name, fallback="model")
                mp_id = f"{slug}_{uuid.uuid4().hex[:4]}"

            clean_tts_provider = (req.tts_provider or "edge").strip().lower()
            clean_tts_voice = normalize_tts_voice_for_provider(clean_tts_provider, req.tts_voice)
            clean_tts_model = normalize_tts_model_for_provider(clean_tts_provider, req.tts_model)
            mp = ModelProfile(
                id=mp_id,
                name=req.name.strip() or mp_id,
                llm_provider=req.llm_provider,
                llm_base_url=req.llm_base_url,
                llm_model=req.llm_model,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                tts_provider=clean_tts_provider,
                tts_voice=clean_tts_voice,
                tts_style=req.tts_style,
                tts_model=clean_tts_model,
                stt_provider=req.stt_provider,
                stt_model=req.stt_model,
                whisper_model=req.whisper_model,
                vad_silence_ms=req.vad_silence_ms,
            )
            self._config.model_profiles[mp_id] = mp
            self._save(self._config)
        return self.activate_model_profile(mp_id)

    def delete_model_profile(self, model_profile_id: str) -> AgentConfig:
        with self._lock:
            if len(self._config.model_profiles) <= 1:
                raise ValueError("Cannot delete the last remaining model profile.")
            if model_profile_id not in self._config.model_profiles:
                raise KeyError(f"Model profile '{model_profile_id}' not found")
            del self._config.model_profiles[model_profile_id]
            next_id = next(iter(self._config.model_profiles.keys()))

            for char_prof in self._config.profiles.values():
                if char_prof.model_profile_id == model_profile_id:
                    char_prof.model_profile_id = next_id
            if self._config.model_profile_id == model_profile_id:
                self._config.model_profile_id = next_id

        if self._config.active_model_profile_id == model_profile_id:
            return self.activate_model_profile(next_id)
        with self._lock:
            self._save(self._config)
            return self._config.model_copy(deep=True)

    def reset_builtin_model_profile(self, model_profile_id: str) -> AgentConfig:
        defaults = default_model_profiles()
        if model_profile_id not in defaults:
            raise ValueError(f"Model profile '{model_profile_id}' is not a built-in default model profile.")
        with self._lock:
            self._config.model_profiles[model_profile_id] = defaults[model_profile_id].model_copy(deep=True)
            is_active = self._config.active_model_profile_id == model_profile_id
            if not is_active:
                self._save(self._config)
                return self._config.model_copy(deep=True)
        return self.activate_model_profile(model_profile_id)

    def _sync_active_character_fields_locked(self, cfg: AgentConfig, prof: CharacterProfile) -> None:
        cfg.active_profile_id = prof.id
        cfg.system_prompt = prof.system_prompt
        cfg.anchor_description = prof.anchor_description
        cfg.personality_traits = list(prof.personality_traits)
        cfg.speech_quirks = list(prof.speech_quirks)
        cfg.knowledge_focus = list(prof.knowledge_focus)
        cfg.positive_prompts = list(prof.positive_prompts)
        cfg.negative_prompts = list(prof.negative_prompts)
        cfg.conversation_examples = [e.model_copy() for e in prof.conversation_examples]
        cfg.wake_phrases = list(prof.wake_phrases)
        cfg.sleep_phrases = list(prof.sleep_phrases)
        cfg.wake_acknowledgments = list(prof.wake_acknowledgments)
        cfg.discord_nickname = prof.discord_nickname
        cfg.discord_avatar_url = prof.discord_avatar_url
        cfg.discord_avatar_file = prof.discord_avatar_file
        target_mp_id = (
            prof.model_profile_id
            if prof.model_profile_id in cfg.model_profiles
            else cfg.active_model_profile_id
        )
        self._apply_model_profile_locked(cfg, target_mp_id)
        prof.model_profile_id = cfg.active_model_profile_id

    def export_characters(self, profile_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            target = (profile_id or "").strip()
            if target:
                if target not in self._config.profiles:
                    raise KeyError(f"Character profile '{target}' not found")
                selected = [self._config.profiles[target].model_copy(deep=True)]
            else:
                selected = [p.model_copy(deep=True) for p in self._config.profiles.values()]
            active_pid = self._config.active_profile_id

        exported: List[Dict[str, Any]] = []
        for prof in selected:
            item = prof.model_dump()
            avatar_file = item.pop("discord_avatar_file", "")
            item["avatar_data"] = self.read_avatar_data_uri(prof.id) if avatar_file else None
            exported.append(item)

        return {
            "format": "resonance.agent.characters",
            "schema_version": 1,
            "exported_at": _utc_iso_now(),
            "active_profile_id": active_pid,
            "characters": exported,
        }

    def import_characters(self, req: CharacterImportRequest) -> Dict[str, Any]:
        if req.format != "resonance.agent.characters":
            raise ValueError("Invalid character export format (expected 'resonance.agent.characters').")
        mode = (req.conflict_mode or "overwrite").strip().lower()
        if mode not in ("overwrite", "skip", "duplicate"):
            raise ValueError("Invalid conflict_mode (expected 'overwrite', 'skip', or 'duplicate').")
        if not req.characters:
            raise ValueError("Import payload contains no characters.")

        imported = 0
        updated = 0
        skipped = 0
        warnings: List[str] = []
        imported_ids: List[str] = []
        active_changed = False

        with self._lock:
            existing_names = {p.name.strip().lower() for p in self._config.profiles.values()}
            for item in req.characters:
                raw_id = self._normalize_slug(item.id or item.name, fallback="char")
                target_name = (item.name or "").strip() or raw_id
                collision = raw_id in self._config.profiles

                if collision:
                    if mode == "skip":
                        skipped += 1
                        continue
                    elif mode == "overwrite":
                        target_id = raw_id
                        is_update = True
                    else:
                        candidate_id = f"{raw_id}_{uuid.uuid4().hex[:4]}"
                        while candidate_id in self._config.profiles:
                            candidate_id = f"{raw_id}_{uuid.uuid4().hex[:4]}"
                        target_id = candidate_id
                        is_update = False
                        if target_name.lower() in existing_names:
                            base_name = f"{target_name} (Imported)"
                            final_name = base_name
                            idx = 2
                            while final_name.lower() in existing_names:
                                final_name = f"{target_name} (Imported {idx})"
                                idx += 1
                            target_name = final_name
                else:
                    target_id = raw_id
                    is_update = False

                mp_id = (item.model_profile_id or "").strip()
                if mp_id not in self._config.model_profiles:
                    fallback_mp = self._config.active_model_profile_id
                    if fallback_mp not in self._config.model_profiles and self._config.model_profiles:
                        fallback_mp = next(iter(self._config.model_profiles.keys()))
                    warnings.append(
                        f"Character '{target_name}': model profile '{mp_id or 'none'}' not found; assigned '{fallback_mp}'."
                    )
                    mp_id = fallback_mp

                existing_prof = self._config.profiles.get(target_id)
                old_avatar_file = existing_prof.discord_avatar_file if existing_prof else ""
                clean_url = (item.discord_avatar_url or "").strip()
                avatar_file = ""

                if item.avatar_data:
                    try:
                        avatar_file = self._save_avatar_file_locked(target_id, item.avatar_data)
                        clean_url = ""
                    except ValueError as exc:
                        warnings.append(f"Character '{target_name}': skipped invalid avatar ({exc}).")
                        if old_avatar_file:
                            self._delete_avatar_file_locked(target_id, old_avatar_file)
                        avatar_file = ""
                elif clean_url:
                    if old_avatar_file:
                        self._delete_avatar_file_locked(target_id, old_avatar_file)
                    avatar_file = ""
                else:
                    if old_avatar_file:
                        self._delete_avatar_file_locked(target_id, old_avatar_file)
                    avatar_file = ""

                prof = CharacterProfile(
                    id=target_id,
                    name=target_name,
                    model_profile_id=mp_id,
                    system_prompt=item.system_prompt or "",
                    anchor_description=(item.anchor_description or "").strip(),
                    personality_traits=list(item.personality_traits),
                    speech_quirks=list(item.speech_quirks),
                    knowledge_focus=list(item.knowledge_focus),
                    positive_prompts=list(item.positive_prompts),
                    negative_prompts=list(item.negative_prompts),
                    conversation_examples=[e.model_copy() for e in item.conversation_examples],
                    wake_phrases=list(item.wake_phrases) if item.wake_phrases else list(DEFAULT_WAKE_PHRASES),
                    sleep_phrases=list(item.sleep_phrases) if item.sleep_phrases else list(DEFAULT_SLEEP_PHRASES),
                    wake_acknowledgments=list(item.wake_acknowledgments) if item.wake_acknowledgments else list(DEFAULT_WAKE_ACKS),
                    discord_nickname=(item.discord_nickname or "").strip()[:32],
                    discord_avatar_url=clean_url,
                    discord_avatar_file=avatar_file,
                )
                self._config.profiles[target_id] = prof
                existing_names.add(target_name.lower())
                imported_ids.append(target_id)
                if is_update:
                    updated += 1
                else:
                    imported += 1

                if target_id == self._config.active_profile_id:
                    self._sync_active_character_fields_locked(self._config, prof)
                    active_changed = True

            self._sync_keys_locked(self._config)
            self._save(self._config)

        return {
            "status": "imported",
            "imported": imported,
            "updated": updated,
            "skipped": skipped,
            "warnings": warnings,
            "imported_ids": imported_ids,
            "active_changed": active_changed,
            "config": self.get_public_dict(),
        }

    def export_model_profiles(self, model_profile_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            target = (model_profile_id or "").strip()
            if target:
                if target not in self._config.model_profiles:
                    raise KeyError(f"Model profile '{target}' not found")
                items = [self._config.model_profiles[target].model_dump()]
            else:
                items = [mp.model_dump() for mp in self._config.model_profiles.values()]
            active_mp = self._config.active_model_profile_id

        return {
            "format": "resonance.agent.models",
            "schema_version": 1,
            "exported_at": _utc_iso_now(),
            "active_model_profile_id": active_mp,
            "model_profiles": items,
        }

    def import_model_profiles(self, req: ModelProfileImportRequest) -> Dict[str, Any]:
        if req.format != "resonance.agent.models":
            raise ValueError("Invalid model export format (expected 'resonance.agent.models').")
        mode = (req.conflict_mode or "overwrite").strip().lower()
        if mode not in ("overwrite", "skip", "duplicate"):
            raise ValueError("Invalid conflict_mode (expected 'overwrite', 'skip', or 'duplicate').")
        if not req.model_profiles:
            raise ValueError("Import payload contains no model profiles.")

        imported = 0
        updated = 0
        skipped = 0
        imported_ids: List[str] = []
        active_changed = False

        with self._lock:
            existing_names = {mp.name.strip().lower() for mp in self._config.model_profiles.values()}
            for item in req.model_profiles:
                raw_id = self._normalize_slug(item.id or item.name, fallback="model")
                target_name = (item.name or "").strip() or raw_id
                collision = raw_id in self._config.model_profiles

                if collision:
                    if mode == "skip":
                        skipped += 1
                        continue
                    elif mode == "overwrite":
                        target_id = raw_id
                        is_update = True
                    else:
                        candidate_id = f"{raw_id}_{uuid.uuid4().hex[:4]}"
                        while candidate_id in self._config.model_profiles:
                            candidate_id = f"{raw_id}_{uuid.uuid4().hex[:4]}"
                        target_id = candidate_id
                        is_update = False
                        if target_name.lower() in existing_names:
                            base_name = f"{target_name} (Imported)"
                            final_name = base_name
                            idx = 2
                            while final_name.lower() in existing_names:
                                final_name = f"{target_name} (Imported {idx})"
                                idx += 1
                            target_name = final_name
                else:
                    target_id = raw_id
                    is_update = False

                clean_tts_provider = (item.tts_provider or "edge").strip().lower()
                clean_tts_voice = normalize_tts_voice_for_provider(clean_tts_provider, item.tts_voice)
                clean_tts_model = normalize_tts_model_for_provider(clean_tts_provider, item.tts_model)

                mp = ModelProfile(
                    id=target_id,
                    name=target_name,
                    llm_provider=(item.llm_provider or "openai").strip(),
                    llm_base_url=(item.llm_base_url or "https://api.openai.com/v1").strip(),
                    llm_model=(item.llm_model or "gpt-4o").strip(),
                    temperature=float(item.temperature),
                    max_tokens=int(item.max_tokens),
                    tts_provider=clean_tts_provider,
                    tts_voice=clean_tts_voice,
                    tts_style=(item.tts_style or "").strip(),
                    tts_model=clean_tts_model,
                    stt_provider=(item.stt_provider or "openai").strip(),
                    stt_model=(item.stt_model or "gpt-4o-mini-transcribe").strip(),
                    whisper_model=(item.whisper_model or "base.en").strip(),
                    vad_silence_ms=int(item.vad_silence_ms),
                )
                self._config.model_profiles[target_id] = mp
                existing_names.add(target_name.lower())
                imported_ids.append(target_id)
                if is_update:
                    updated += 1
                else:
                    imported += 1

                if target_id == self._config.active_model_profile_id:
                    self._apply_model_profile_locked(self._config, target_id)
                    active_changed = True

            self._sync_keys_locked(self._config)
            self._save(self._config)

        return {
            "status": "imported",
            "imported": imported,
            "updated": updated,
            "skipped": skipped,
            "imported_ids": imported_ids,
            "active_changed": active_changed,
            "config": self.get_public_dict(),
        }

    def export_runtime_config(self, include_secrets: bool = False) -> Dict[str, Any]:
        cfg = self.get()
        raw = cfg.model_dump()
        runtime_data = {k: raw[k] for k in AGENT_RUNTIME_CONFIG_KEYS if k in raw}
        vault = dict(cfg.api_keys or {})
        return {
            "format": "resonance.agent.config",
            "schema_version": 1,
            "exported_at": _utc_iso_now(),
            "secrets_included": bool(include_secrets),
            "redacted_keys_count": 0 if include_secrets else len(vault),
            "config": runtime_data,
            "api_keys": vault if include_secrets else None,
        }

    def import_runtime_config(self, req: AgentConfigImportRequest) -> Dict[str, Any]:
        if req.format != "resonance.agent.config":
            raise ValueError("Invalid Agent config export format (expected 'resonance.agent.config').")

        raw_cfg = req.config if isinstance(req.config, dict) else {}
        filtered = {
            k: raw_cfg[k]
            for k in AGENT_RUNTIME_CONFIG_KEYS
            if k in raw_cfg and raw_cfg[k] is not None
        }
        patch = ConfigUpdate(**filtered)
        self.update(patch)

        keys_imported = 0
        if req.secrets_included and isinstance(req.api_keys, dict):
            with self._lock:
                for prov, secret in req.api_keys.items():
                    norm = self._normalize_provider_name(str(prov))
                    if norm and isinstance(secret, str) and secret.strip():
                        self._config.api_keys[norm] = secret.strip()
                        keys_imported += 1
                self._sync_keys_locked(self._config)
                self._save(self._config)

        return {
            "status": "imported",
            "updated_fields": sorted(filtered.keys()),
            "keys_imported": keys_imported,
            "secrets_included": bool(req.secrets_included),
            "config": self.get_public_dict(),
        }
