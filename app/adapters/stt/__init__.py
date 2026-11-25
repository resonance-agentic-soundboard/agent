from typing import Any, Optional, cast

from app.adapters.registry import registry
from app.adapters.stt.base import BaseSTTAdapter, pcm16_to_wav_bytes


def get_stt_adapter(cfg: Any, provider_override: Optional[str] = None) -> BaseSTTAdapter:
    return cast(BaseSTTAdapter, registry.create("stt", cfg, provider_override=provider_override))


__all__ = [
    "BaseSTTAdapter",
    "get_stt_adapter",
    "pcm16_to_wav_bytes",
]
