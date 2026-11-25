from typing import Any, Dict, List, Optional

from app.adapters.base import BaseAdapter
from app.adapters.chat import (
    BaseChatAdapter,
    CanonicalMessage,
    CanonicalRequest,
    StreamEvent,
    get_chat_adapter,
)
from app.adapters.registry import AdapterRegistry, register_adapter, registry
from app.adapters.stt import BaseSTTAdapter, get_stt_adapter
from app.adapters.tts import (
    BaseTTSAdapter,
    SentenceBuffer,
    TTSVoice,
    coalesce_tts_chunks,
    dispatch_tts_text,
    get_tts_adapter,
    is_google_free_tts_tier,
    plan_tts_chunks,
    prepare_tts_text,
    should_stream_tts_by_sentence,
    split_sentences,
    supports_inline_vocal_cues,
)


def get_adapter(
    service: str,
    cfg: Any,
    provider_override: Optional[str] = None,
) -> BaseAdapter:
    """Generic service adapter factory powered by auto-discovery & @register_adapter."""
    return registry.create(service, cfg, provider_override=provider_override)


def list_adapters(service: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Returns registered provider metadata grouped by service (chat, tts, stt, ...)."""
    return registry.list_providers(service)


__all__ = [
    "AdapterRegistry",
    "BaseAdapter",
    "BaseChatAdapter",
    "BaseSTTAdapter",
    "BaseTTSAdapter",
    "CanonicalMessage",
    "CanonicalRequest",
    "SentenceBuffer",
    "StreamEvent",
    "TTSVoice",
    "coalesce_tts_chunks",
    "dispatch_tts_text",
    "get_adapter",
    "get_chat_adapter",
    "get_stt_adapter",
    "get_tts_adapter",
    "is_google_free_tts_tier",
    "list_adapters",
    "plan_tts_chunks",
    "prepare_tts_text",
    "register_adapter",
    "registry",
    "should_stream_tts_by_sentence",
    "split_sentences",
    "supports_inline_vocal_cues",
]