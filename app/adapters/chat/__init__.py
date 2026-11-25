from typing import Any, Optional, cast

from app.adapters.chat.base import (
    BaseChatAdapter,
    CanonicalMessage,
    CanonicalRequest,
    StreamEvent,
)
from app.adapters.registry import registry


def get_chat_adapter(cfg: Any, provider_override: Optional[str] = None) -> BaseChatAdapter:
    return cast(BaseChatAdapter, registry.create("chat", cfg, provider_override=provider_override))


__all__ = [
    "BaseChatAdapter",
    "CanonicalMessage",
    "CanonicalRequest",
    "StreamEvent",
    "get_chat_adapter",
]
