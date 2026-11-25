from typing import Any, Dict, List, Optional, Tuple

from app.adapters.registry import register_adapter
from app.adapters.tts.base import BaseTTSAdapter, TTSVoice, compute_emotion_axes


@register_adapter("tts", "browser")
class BrowserTTSAdapter(BaseTTSAdapter):
    """Delegates synthesis to the browser's native window.speechSynthesis API."""

    provider_name = "browser"
    display_name = "Browser SpeechSynthesis"
    speaks_server_side = False

    @classmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "BrowserTTSAdapter":
        return cls()

    def translate_emotion(
        self,
        emotion: Optional[Any],
        voice: str = "",
    ) -> Dict[str, Any]:
        axes = compute_emotion_axes(emotion)
        return {
            "supported": True,
            "mode": "browser_hints",
            "provider": self.provider_name,
            "voice": voice or "browser-default",
            "rate": round(max(0.85, min(1.20, 1.0 + axes["energy"] * 0.12)), 2),
            "pitch": round(max(0.85, min(1.18, 1.0 + axes["pitch_bias"] * 0.12)), 2),
        }

    async def synthesize(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
    ) -> Tuple[bytes, str]:
        return b"", ""

    async def list_voices(self) -> List[TTSVoice]:
        return [
            TTSVoice(
                id="browser-default",
                name="Browser / OS Default Voice",
                description="Populated dynamically from your browser's speechSynthesis engine",
            )
        ]


@register_adapter("tts", "disabled")
class DisabledTTSAdapter(BaseTTSAdapter):
    """No-op TTS adapter when speech synthesis is disabled."""

    provider_name = "disabled"
    display_name = "Disabled (Silent)"
    speaks_server_side = False

    @classmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "DisabledTTSAdapter":
        return cls()

    async def synthesize(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
    ) -> Tuple[bytes, str]:
        return b"", ""

    async def list_voices(self) -> List[TTSVoice]:
        return []
