from typing import Any, Optional, cast

from app.adapters.registry import registry
from app.adapters.tts.base import BaseTTSAdapter, TTSVoice
from app.adapters.tts.speech import (
    SentenceBuffer,
    coalesce_tts_chunks,
    dispatch_tts_text,
    is_google_free_tts_tier,
    plan_tts_chunks,
    prepare_tts_text,
    should_stream_tts_by_sentence,
    split_sentences,
    supports_inline_vocal_cues,
)


def get_tts_adapter(cfg: Any, provider_override: Optional[str] = None) -> BaseTTSAdapter:
    return cast(BaseTTSAdapter, registry.create("tts", cfg, provider_override=provider_override))


__all__ = [
    "BaseTTSAdapter",
    "SentenceBuffer",
    "TTSVoice",
    "coalesce_tts_chunks",
    "dispatch_tts_text",
    "get_tts_adapter",
    "is_google_free_tts_tier",
    "plan_tts_chunks",
    "prepare_tts_text",
    "should_stream_tts_by_sentence",
    "split_sentences",
    "supports_inline_vocal_cues",
]
