from abc import abstractmethod
import time
from typing import Any, AsyncIterator, Dict, List, Literal, Optional
from pydantic import BaseModel

from app.adapters.base import BaseAdapter


class CanonicalMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    name: Optional[str] = None
    tool_calls: Optional[List[Dict[str, Any]]] = None
    tool_call_id: Optional[str] = None


class CanonicalRequest(BaseModel):
    messages: List[CanonicalMessage]
    model: str
    temperature: float = 0.7
    max_tokens: int = 220
    tools: Optional[List[Dict[str, Any]]] = None


class StreamEvent(BaseModel):
    type: Literal["text", "tool_call", "done"]
    text: str = ""
    tool_name: Optional[str] = None
    tool_args: Optional[Dict[str, Any]] = None
    tool_call_id: Optional[str] = None


class BaseChatAdapter(BaseAdapter):
    """Abstract base class for conversational LLM / chat-completion providers."""

    service_type: str = "chat"
    provider_name: str = "base"
    requires_api_key: bool = True

    def __init__(self, base_url: str = "", api_key: str = "", model: str = "") -> None:
        super().__init__(api_key=api_key, base_url=base_url, model=model)

    def _needs_api_key(self) -> bool:
        return self.requires_api_key

    def passive_health(self) -> Dict[str, Any]:
        """Zero-network readiness validation for frequent health polls."""
        error: Optional[str] = None
        if not self.base_url:
            error = "Missing LLM base URL"
        elif self._needs_api_key() and not self.api_key:
            error = f"Missing API key for {self.provider_name}"
        elif not self.model:
            error = "No LLM model selected"
        return {
            "ok": error is None,
            "mode": "passive",
            "service": self.service_type,
            "provider": self.provider_name,
            "error": error,
        }

    @abstractmethod
    async def stream_chat(self, req: CanonicalRequest) -> AsyncIterator[StreamEvent]:
        """Yields normalized StreamEvent chunks."""
        yield StreamEvent(type="done")

    @abstractmethod
    async def list_models(self) -> List[str]:
        """Returns available model IDs from the target provider."""
        return []

    async def health_check(self, *, probe: bool = False) -> Dict[str, Any]:
        if not probe:
            return self.passive_health()

        if not self.base_url:
            return {
                "ok": False,
                "mode": "verified",
                "service": self.service_type,
                "provider": self.provider_name,
                "error": "Missing LLM base URL",
            }
        if self._needs_api_key() and not self.api_key:
            return {
                "ok": False,
                "mode": "verified",
                "service": self.service_type,
                "provider": self.provider_name,
                "error": f"Missing API key for {self.provider_name}",
            }

        started = time.monotonic()
        try:
            models = await self.list_models()
            latency_ms = int(round((time.monotonic() - started) * 1000))
            return {
                "ok": True,
                "mode": "verified",
                "service": self.service_type,
                "provider": self.provider_name,
                "modelCount": len(models),
                "latencyMs": latency_ms,
                "error": None,
            }
        except Exception as exc:
            latency_ms = int(round((time.monotonic() - started) * 1000))
            return {
                "ok": False,
                "mode": "verified",
                "service": self.service_type,
                "provider": self.provider_name,
                "latencyMs": latency_ms,
                "error": str(exc),
            }

