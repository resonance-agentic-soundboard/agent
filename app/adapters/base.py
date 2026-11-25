from abc import ABC, abstractmethod
from typing import Any, Dict


class BaseAdapter(ABC):
    """Universal root abstract base class for all Resonance service adapters.

    Hierarchy:
        BaseAdapter (universal lifecycle, config normalization, health & metadata)
          └── Base<Service>Adapter (typed contract per service: chat, tts, stt, ...)
                └── ConcreteProviderAdapter (self-registered via @register_adapter)
    """

    service_type: str = "base"
    provider_name: str = "base"
    display_name: str = ""

    def __init__(self, api_key: str = "", base_url: str = "", model: str = "") -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or "").strip().rstrip("/")
        self.model = (model or "").strip()

    @classmethod
    @abstractmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "BaseAdapter":
        """Constructs this adapter from the active AgentConfig."""
        raise NotImplementedError

    async def health_check(self, *, probe: bool = False) -> Dict[str, Any]:
        """Lightweight readiness check; subclasses perform outbound probes only when probe=True."""
        return {
            "ok": True,
            "mode": "verified" if probe else "passive",
            "service": self.service_type,
            "provider": self.provider_name,
        }

    @classmethod
    def describe(cls) -> Dict[str, Any]:
        """Returns static metadata describing this adapter for inspection/UI."""
        return {
            "service": cls.service_type,
            "provider": cls.provider_name,
            "displayName": cls.display_name or cls.provider_name.title(),
            "className": cls.__name__,
        }