import os
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from app.presets import (
    BLUNT_RES_ANCHOR,
    BLUNT_RES_EXAMPLES,
    BLUNT_RES_NEGATIVE,
    BLUNT_RES_POSITIVE,
    BLUNT_RES_PROMPT,
    BLUNT_RES_QUIRKS,
    BLUNT_RES_TRAITS,
    DEFAULT_SLEEP_PHRASES,
    DEFAULT_WAKE_ACKS,
    DEFAULT_WAKE_PHRASES,
    ZIZEK_ANCHOR,
    ZIZEK_EXAMPLES,
    ZIZEK_NEGATIVE,
    ZIZEK_POSITIVE,
    ZIZEK_PROMPT,
    ZIZEK_QUIRKS,
    ZIZEK_TOPICS,
    ZIZEK_TRAITS,
)
from app.prompt_compiler import ConversationExample


class ModelProfile(BaseModel):
    """Reusable model arrangement across Completion (LLM), Speech (TTS), and Transcription (STT)."""

    id: str
    name: str
    llm_provider: str = "openai"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o"
    temperature: float = 0.75
    max_tokens: int = 180
    tts_provider: str = "edge"
    tts_voice: str = "en-GB-RyanNeural"
    tts_style: str = "Speak in a flat, deadpan, unimpressed tone"
    tts_model: str = "tts-1"
    stt_provider: str = "openai"
    stt_model: str = "gpt-4o-mini-transcribe"
    whisper_model: str = "base.en"
    vad_silence_ms: int = 450


class CharacterProfile(BaseModel):
    """Character persona, anchors, descriptors, examples, phrases, and Model Profile reference."""

    id: str
    name: str
    model_profile_id: str = "default_openai"
    system_prompt: str = BLUNT_RES_PROMPT
    anchor_description: str = ""
    personality_traits: List[str] = Field(default_factory=list)
    speech_quirks: List[str] = Field(default_factory=list)
    knowledge_focus: List[str] = Field(default_factory=list)
    positive_prompts: List[str] = Field(default_factory=list)
    negative_prompts: List[str] = Field(default_factory=list)
    conversation_examples: List[ConversationExample] = Field(default_factory=list)
    wake_phrases: List[str] = Field(default_factory=lambda: list(DEFAULT_WAKE_PHRASES))
    sleep_phrases: List[str] = Field(default_factory=lambda: list(DEFAULT_SLEEP_PHRASES))
    wake_acknowledgments: List[str] = Field(default_factory=lambda: list(DEFAULT_WAKE_ACKS))
    discord_nickname: str = ""
    discord_avatar_url: str = ""
    discord_avatar_file: str = ""


def default_model_profiles() -> Dict[str, ModelProfile]:
    return {
        "default_openai": ModelProfile(
            id="default_openai",
            name="Cloud Balanced (GPT-4o + Edge TTS)",
            llm_provider="openai",
            llm_base_url="https://api.openai.com/v1",
            llm_model="gpt-4o",
            temperature=0.75,
            max_tokens=180,
            tts_provider="edge",
            tts_voice="en-GB-RyanNeural",
            tts_style="Speak in a flat, deadpan, unimpressed tone",
            tts_model="tts-1",
            stt_provider="openai",
            stt_model="gpt-4o-mini-transcribe",
            whisper_model="base.en",
            vad_silence_ms=450,
        ),
        "local_ollama": ModelProfile(
            id="local_ollama",
            name="Local Ollama (Llama 3.1 + Faster-Whisper)",
            llm_provider="ollama",
            llm_base_url="http://host.docker.internal:11434",
            llm_model="llama3.1:8b",
            temperature=0.75,
            max_tokens=180,
            tts_provider="edge",
            tts_voice="en-GB-RyanNeural",
            tts_style="Speak in a flat, deadpan, unimpressed tone",
            tts_model="tts-1",
            stt_provider="local",
            stt_model="gpt-4o-mini-transcribe",
            whisper_model="base.en",
            vad_silence_ms=450,
        ),
    }


def default_profiles() -> Dict[str, CharacterProfile]:
    return {
        "blunt_res": CharacterProfile(
            id="blunt_res",
            name="Res (Blunt & Zero-Cringe)",
            model_profile_id="default_openai",
            system_prompt=BLUNT_RES_PROMPT,
            anchor_description=BLUNT_RES_ANCHOR,
            personality_traits=list(BLUNT_RES_TRAITS),
            speech_quirks=list(BLUNT_RES_QUIRKS),
            knowledge_focus=[],
            positive_prompts=list(BLUNT_RES_POSITIVE),
            negative_prompts=list(BLUNT_RES_NEGATIVE),
            conversation_examples=[e.model_copy() for e in BLUNT_RES_EXAMPLES],
            wake_phrases=list(DEFAULT_WAKE_PHRASES),
            sleep_phrases=list(DEFAULT_SLEEP_PHRASES),
            wake_acknowledgments=list(DEFAULT_WAKE_ACKS),
            discord_nickname="Res",
            discord_avatar_url="",
            discord_avatar_file="",
        ),
        "zizek_chaos": CharacterProfile(
            id="zizek_chaos",
            name="Žižekian Dialectician",
            model_profile_id="default_openai",
            system_prompt=ZIZEK_PROMPT,
            anchor_description=ZIZEK_ANCHOR,
            personality_traits=list(ZIZEK_TRAITS),
            speech_quirks=list(ZIZEK_QUIRKS),
            knowledge_focus=list(ZIZEK_TOPICS),
            positive_prompts=list(ZIZEK_POSITIVE),
            negative_prompts=list(ZIZEK_NEGATIVE),
            conversation_examples=[e.model_copy() for e in ZIZEK_EXAMPLES],
            wake_phrases=list(DEFAULT_WAKE_PHRASES),
            sleep_phrases=list(DEFAULT_SLEEP_PHRASES),
            wake_acknowledgments=["Yes, what is the crisis.", "Speak, and so on.", "What do you want."],
            discord_nickname="Slavoj Žižek",
            discord_avatar_url="",
            discord_avatar_file="",
        ),
    }


class AgentConfig(BaseModel):
    bot_base_url: str = Field(default_factory=lambda: os.getenv("BOT_BASE_URL", "http://host.docker.internal:8443"))
    bot_api_key: str = Field(default_factory=lambda: os.getenv("BOT_API_KEY", ""))
    enable_soundboard_tools: bool = True
    timezone: str = Field(default_factory=lambda: os.getenv("TZ", "UTC"))
    reminder_vc_catchup_hours: int = 24
    gratification_expiry_hours: int = 72
    gratification_join_delay_sec: float = 3.0
    gratification_silence_sec: float = 2.5

    api_keys: Dict[str, str] = Field(default_factory=dict)
    openai_api_key: str = Field(default_factory=lambda: os.getenv("OPENAI_API_KEY", ""))
    google_api_key: str = Field(default_factory=lambda: os.getenv("GOOGLE_API_KEY", ""))
    google_api_tier: str = "paid"
    custom_api_key: str = Field(default_factory=lambda: os.getenv("CUSTOM_API_KEY", ""))

    persona_schema_version: int = 4

    active_profile_id: str = "blunt_res"
    profiles: Dict[str, CharacterProfile] = Field(default_factory=default_profiles)
    active_model_profile_id: str = "default_openai"
    model_profiles: Dict[str, ModelProfile] = Field(default_factory=default_model_profiles)

    model_profile_id: str = "default_openai"
    system_prompt: str = BLUNT_RES_PROMPT
    anchor_description: str = BLUNT_RES_ANCHOR
    personality_traits: List[str] = Field(default_factory=lambda: list(BLUNT_RES_TRAITS))
    speech_quirks: List[str] = Field(default_factory=lambda: list(BLUNT_RES_QUIRKS))
    knowledge_focus: List[str] = Field(default_factory=list)
    positive_prompts: List[str] = Field(default_factory=lambda: list(BLUNT_RES_POSITIVE))
    negative_prompts: List[str] = Field(default_factory=lambda: list(BLUNT_RES_NEGATIVE))
    conversation_examples: List[ConversationExample] = Field(
        default_factory=lambda: [e.model_copy() for e in BLUNT_RES_EXAMPLES]
    )

    wake_phrases: List[str] = Field(default_factory=lambda: list(DEFAULT_WAKE_PHRASES))
    wake_acknowledgments: List[str] = Field(default_factory=lambda: list(DEFAULT_WAKE_ACKS))
    sleep_phrases: List[str] = Field(default_factory=lambda: list(DEFAULT_SLEEP_PHRASES))
    discord_nickname: str = "Res"
    discord_avatar_url: str = ""
    discord_avatar_file: str = ""

    llm_provider: str = Field(default_factory=lambda: os.getenv("LLM_PROVIDER", "openai"))
    llm_base_url: str = Field(default_factory=lambda: os.getenv("LLM_BASE_URL", "https://api.openai.com/v1"))
    llm_model: str = Field(default_factory=lambda: os.getenv("LLM_MODEL", "gpt-4o"))
    temperature: float = 0.75
    max_tokens: int = 180

    tts_provider: str = "edge"
    tts_voice: str = "en-GB-RyanNeural"
    tts_style: str = "Speak in a flat, deadpan, unimpressed tone"
    tts_model: str = "tts-1"
    tts_volume: float = 1.0

    stt_provider: str = "openai"
    stt_model: str = "gpt-4o-mini-transcribe"
    whisper_model: str = "base.en"
    whisper_device: str = "cpu"
    vad_silence_ms: int = 450

    tts_routing_mode: str = "bot"
    tts_local_monitor: bool = False
    conversation_timeout_sec: int = 45
    conversation_scope: str = "user"
    barge_in_enabled: bool = True
    barge_in_mode: str = "wake_word"
    barge_in_hold_ms: int = 700
    barge_in_rms: int = 900

    sfx_observer_enabled: bool = False
    sfx_observer_cooldown_sec: int = 12
    sfx_allowed_profiles: List[str] = Field(default_factory=list)
    sfx_allowed_categories: List[str] = Field(default_factory=list)

    history_n: int = 10
    history_ttl_minutes: int = 120
    include_ambient_context: bool = True
    ambient_n: int = 6


class ConfigUpdate(BaseModel):
    bot_base_url: Optional[str] = None
    bot_api_key: Optional[str] = None
    clear_bot_api_key: bool = False
    enable_soundboard_tools: Optional[bool] = None
    timezone: Optional[str] = None
    reminder_vc_catchup_hours: Optional[int] = None
    gratification_expiry_hours: Optional[int] = None
    gratification_join_delay_sec: Optional[float] = None
    gratification_silence_sec: Optional[float] = None

    openai_api_key: Optional[str] = None
    clear_openai_api_key: bool = False
    google_api_key: Optional[str] = None
    clear_google_api_key: bool = False
    google_api_tier: Optional[str] = None
    custom_api_key: Optional[str] = None
    clear_custom_api_key: bool = False

    active_profile_id: Optional[str] = None
    active_model_profile_id: Optional[str] = None
    model_profile_id: Optional[str] = None

    llm_provider: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_model: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    system_prompt: Optional[str] = None
    anchor_description: Optional[str] = None
    personality_traits: Optional[List[str]] = None
    speech_quirks: Optional[List[str]] = None
    knowledge_focus: Optional[List[str]] = None
    positive_prompts: Optional[List[str]] = None
    negative_prompts: Optional[List[str]] = None
    conversation_examples: Optional[List[ConversationExample]] = None

    wake_phrases: Optional[List[str]] = None
    wake_acknowledgments: Optional[List[str]] = None
    sleep_phrases: Optional[List[str]] = None
    discord_nickname: Optional[str] = None
    discord_avatar_url: Optional[str] = None
    avatar_data: Optional[str] = None
    clear_avatar: bool = False
    conversation_timeout_sec: Optional[int] = None
    conversation_scope: Optional[str] = None
    barge_in_enabled: Optional[bool] = None
    barge_in_mode: Optional[str] = None
    barge_in_hold_ms: Optional[int] = None
    barge_in_rms: Optional[int] = None

    sfx_observer_enabled: Optional[bool] = None
    sfx_observer_cooldown_sec: Optional[int] = None
    sfx_allowed_profiles: Optional[List[str]] = None
    sfx_allowed_categories: Optional[List[str]] = None

    stt_provider: Optional[str] = None
    stt_model: Optional[str] = None
    whisper_model: Optional[str] = None
    whisper_device: Optional[str] = None
    vad_silence_ms: Optional[int] = None

    tts_routing_mode: Optional[str] = None
    tts_local_monitor: Optional[bool] = None
    tts_provider: Optional[str] = None
    tts_voice: Optional[str] = None
    tts_style: Optional[str] = None
    tts_model: Optional[str] = None
    tts_volume: Optional[float] = None

    history_n: Optional[int] = None
    history_ttl_minutes: Optional[int] = None
    include_ambient_context: Optional[bool] = None
    ambient_n: Optional[int] = None


class ProfileSaveRequest(BaseModel):
    profile_id: Optional[str] = None
    name: str
    model_profile_id: str = "default_openai"
    system_prompt: str
    anchor_description: str = ""
    personality_traits: List[str] = Field(default_factory=list)
    speech_quirks: List[str] = Field(default_factory=list)
    knowledge_focus: List[str] = Field(default_factory=list)
    positive_prompts: List[str] = Field(default_factory=list)
    negative_prompts: List[str] = Field(default_factory=list)
    conversation_examples: List[ConversationExample] = Field(default_factory=list)
    wake_phrases: List[str] = Field(default_factory=lambda: list(DEFAULT_WAKE_PHRASES))
    sleep_phrases: List[str] = Field(default_factory=lambda: list(DEFAULT_SLEEP_PHRASES))
    wake_acknowledgments: List[str] = Field(default_factory=lambda: list(DEFAULT_WAKE_ACKS))
    discord_nickname: str = ""
    discord_avatar_url: str = ""
    avatar_data: Optional[str] = None
    clear_avatar: bool = False
    copy_avatar_from: Optional[str] = None


class ModelProfileSaveRequest(BaseModel):
    model_profile_id: Optional[str] = None
    name: str
    llm_provider: str = "openai"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o"
    temperature: float = 0.75
    max_tokens: int = 180
    tts_provider: str = "edge"
    tts_voice: str = "en-GB-RyanNeural"
    tts_style: str = ""
    tts_model: str = "tts-1"
    stt_provider: str = "openai"
    stt_model: str = "gpt-4o-mini-transcribe"
    whisper_model: str = "base.en"
    vad_silence_ms: int = 450


class ApiKeyUpsertRequest(BaseModel):
    provider: str
    api_key: str


class CharacterImportItem(BaseModel):
    id: Optional[str] = None
    name: str
    model_profile_id: str = "default_openai"
    system_prompt: str = ""
    anchor_description: str = ""
    personality_traits: List[str] = Field(default_factory=list)
    speech_quirks: List[str] = Field(default_factory=list)
    knowledge_focus: List[str] = Field(default_factory=list)
    positive_prompts: List[str] = Field(default_factory=list)
    negative_prompts: List[str] = Field(default_factory=list)
    conversation_examples: List[ConversationExample] = Field(default_factory=list)
    wake_phrases: List[str] = Field(default_factory=lambda: list(DEFAULT_WAKE_PHRASES))
    sleep_phrases: List[str] = Field(default_factory=lambda: list(DEFAULT_SLEEP_PHRASES))
    wake_acknowledgments: List[str] = Field(default_factory=lambda: list(DEFAULT_WAKE_ACKS))
    discord_nickname: str = ""
    discord_avatar_url: str = ""
    avatar_data: Optional[str] = None


class CharacterImportRequest(BaseModel):
    format: str
    schema_version: int = 1
    characters: List[CharacterImportItem] = Field(default_factory=list)
    conflict_mode: str = "overwrite"
    active_profile_id: Optional[str] = None


class ModelProfileImportItem(BaseModel):
    id: Optional[str] = None
    name: str
    llm_provider: str = "openai"
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o"
    temperature: float = 0.75
    max_tokens: int = 180
    tts_provider: str = "edge"
    tts_voice: str = "en-GB-RyanNeural"
    tts_style: str = ""
    tts_model: str = "tts-1"
    stt_provider: str = "openai"
    stt_model: str = "gpt-4o-mini-transcribe"
    whisper_model: str = "base.en"
    vad_silence_ms: int = 450


class ModelProfileImportRequest(BaseModel):
    format: str
    schema_version: int = 1
    model_profiles: List[ModelProfileImportItem] = Field(default_factory=list)
    conflict_mode: str = "overwrite"
    active_model_profile_id: Optional[str] = None


class AgentConfigImportRequest(BaseModel):
    format: str
    schema_version: int = 1
    secrets_included: bool = False
    config: Dict[str, Any] = Field(default_factory=dict)
    api_keys: Optional[Dict[str, str]] = None


class ChatTestRequest(BaseModel):
    user_id: str = "dev_user"
    user_name: str = "User"
    prompt: str
    channel_id: str = "default"
    speak_in_vc: bool = False


class PromptPreviewRequest(BaseModel):
    system_prompt: Optional[str] = None
    anchor_description: Optional[str] = None
    personality_traits: Optional[List[str]] = None
    speech_quirks: Optional[List[str]] = None
    knowledge_focus: Optional[List[str]] = None
    positive_prompts: Optional[List[str]] = None
    negative_prompts: Optional[List[str]] = None
    conversation_examples: Optional[List[ConversationExample]] = None
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    include_runtime_notes: bool = True


class LlmTestRequest(BaseModel):
    llm_provider: Optional[str] = None
    llm_base_url: Optional[str] = None
    llm_model: Optional[str] = None


class TtsTestRequest(BaseModel):
    tts_provider: Optional[str] = None
    tts_model: Optional[str] = None
    tts_voice: Optional[str] = None
    tts_style: Optional[str] = None
    google_api_tier: Optional[str] = None


class GratificationCreateRequest(BaseModel):
    target_user_id: str
    target_user_name: str
    sender_user_id: str = "operator"
    sender_user_name: str = "Console"
    message: str
    guild_id: str = ""
    channel_id: str = "default"
    require_join_event: bool = False


AGENT_RUNTIME_CONFIG_KEYS = (
    "bot_base_url",
    "enable_soundboard_tools",
    "timezone",
    "google_api_tier",
    "tts_routing_mode",
    "tts_local_monitor",
    "conversation_timeout_sec",
    "conversation_scope",
    "barge_in_enabled",
    "barge_in_mode",
    "barge_in_hold_ms",
    "barge_in_rms",
    "sfx_observer_enabled",
    "sfx_observer_cooldown_sec",
    "sfx_allowed_profiles",
    "sfx_allowed_categories",
    "reminder_vc_catchup_hours",
    "gratification_expiry_hours",
    "gratification_join_delay_sec",
    "gratification_silence_sec",
    "history_n",
    "history_ttl_minutes",
    "include_ambient_context",
    "ambient_n",
)

CHARACTER_BUNDLED_FIELDS = (
    "model_profile_id",
    "system_prompt",
    "anchor_description",
    "personality_traits",
    "speech_quirks",
    "knowledge_focus",
    "positive_prompts",
    "negative_prompts",
    "conversation_examples",
    "wake_phrases",
    "sleep_phrases",
    "wake_acknowledgments",
    "discord_nickname",
    "discord_avatar_url",
    "discord_avatar_file",
)

MODEL_PROFILE_BUNDLED_FIELDS = (
    "llm_provider",
    "llm_base_url",
    "llm_model",
    "temperature",
    "max_tokens",
    "tts_provider",
    "tts_voice",
    "tts_style",
    "tts_model",
    "stt_provider",
    "stt_model",
    "whisper_model",
    "vad_silence_ms",
)
