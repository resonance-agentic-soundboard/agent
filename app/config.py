import os
from pathlib import Path

from app.avatars import EXT_TO_MIME, MAX_AVATAR_BYTES
from app.config_store import ConfigStore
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
    ApiKeyUpsertRequest,
    CharacterImportItem,
    CharacterImportRequest,
    CharacterProfile,
    ConfigUpdate,
    ModelProfile,
    ModelProfileImportItem,
    ModelProfileImportRequest,
    ModelProfileSaveRequest,
    ProfileSaveRequest,
    default_model_profiles,
    default_profiles,
)

DATA_DIR = Path(os.getenv("DATA_DIR", "./data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
AVATARS_DIR = DATA_DIR / "avatars"
AVATARS_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_PATH = DATA_DIR / "agent_config.json"

config_store = ConfigStore(CONFIG_PATH)

__all__ = [
    "DATA_DIR",
    "AVATARS_DIR",
    "CONFIG_PATH",
    "MAX_AVATAR_BYTES",
    "EXT_TO_MIME",
    "ConfigStore",
    "config_store",
    "AgentConfig",
    "ConfigUpdate",
    "CharacterProfile",
    "ModelProfile",
    "ProfileSaveRequest",
    "ModelProfileSaveRequest",
    "ApiKeyUpsertRequest",
    "CharacterImportItem",
    "CharacterImportRequest",
    "ModelProfileImportItem",
    "ModelProfileImportRequest",
    "AgentConfigImportRequest",
    "AGENT_RUNTIME_CONFIG_KEYS",
    "CHARACTER_BUNDLED_FIELDS",
    "MODEL_PROFILE_BUNDLED_FIELDS",
    "BLUNT_RES_PROMPT",
    "BLUNT_RES_ANCHOR",
    "ZIZEK_PROMPT",
    "ZIZEK_ANCHOR",
    "DEFAULT_WAKE_PHRASES",
    "DEFAULT_SLEEP_PHRASES",
    "DEFAULT_WAKE_ACKS",
    "default_model_profiles",
    "default_profiles",
    "normalize_google_api_tier",
    "normalize_tts_voice_for_provider",
    "normalize_tts_model_for_provider",
]