from typing import Any, Dict, List, Optional, Tuple
import httpx

from app.adapters.registry import register_adapter
from app.adapters.tts.base import BaseTTSAdapter, TTSVoice, compute_emotion_axes
from app.adapters.tts.speech import prepare_tts_text

OPENAI_VOICES: List[TTSVoice] = [
    TTSVoice(id="onyx", name="Onyx", description="Deep, raspy male (Great for deadpan/snark)"),
    TTSVoice(id="ash", name="Ash", description="Dry, grounded male"),
    TTSVoice(id="nova", name="Nova", description="Energetic, bright female"),
    TTSVoice(id="alloy", name="Alloy", description="Neutral, balanced"),
    TTSVoice(id="echo", name="Echo", description="Warm, conversational male"),
    TTSVoice(id="fable", name="Fable", description="Expressive, British-leaning storyteller"),
    TTSVoice(id="shimmer", name="Shimmer", description="Clear, crisp female"),
    TTSVoice(id="coral", name="Coral", description="Warm, expressive female"),
    TTSVoice(id="sage", name="Sage", description="Calm, measured"),
]

VALID_OPENAI_VOICES = {v.id for v in OPENAI_VOICES}


@register_adapter("tts", "openai", fallback=True)
class OpenAITTSAdapter(BaseTTSAdapter):
    """OpenAI /v1/audio/speech neural TTS provider."""

    provider_name = "openai"
    display_name = "OpenAI TTS"
    speaks_server_side = True

    @classmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "OpenAITTSAdapter":
        return cls(
            api_key=getattr(cfg, "openai_api_key", ""),
            base_url="https://api.openai.com/v1",
            model=getattr(cfg, "tts_model", "") or "tts-1",
        )

    def translate_emotion(
        self,
        emotion: Optional[Any],
        voice: str = "",
    ) -> Dict[str, Any]:
        model = self.model or "tts-1"
        axes = compute_emotion_axes(emotion)
        speed = round(max(0.90, min(1.12, 1.0 + axes["energy"] * 0.10)), 2)
        supports_instructions = "gpt-4o" in model.lower() or "instruct" in model.lower()
        instructions = axes["style_hint"] if (supports_instructions and axes["style_hint"]) else ""
        clean_voice = (voice or "").strip()
        resolved_voice = clean_voice if clean_voice in VALID_OPENAI_VOICES else "onyx"
        return {
            "supported": True,
            "mode": "instructions+speed" if instructions else "speed",
            "provider": self.provider_name,
            "voice": resolved_voice,
            "model": model,
            "speed": speed,
            "instructions": instructions,
        }

    async def synthesize(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
    ) -> Tuple[bytes, str]:
        clean_text = prepare_tts_text(text, provider_name=self.provider_name, model_name=self.model)
        if not clean_text:
            return b"", ""
        if not self.api_key:
            raise RuntimeError("OpenAI TTS requires an API key (set TTS API Key or LLM API Key).")

        base = self.base_url or "https://api.openai.com/v1"
        translated = self.translate_emotion(emotion, voice=voice or "onyx")
        payload: Dict[str, Any] = {
            "model": translated["model"],
            "voice": translated["voice"],
            "input": clean_text,
            "response_format": "wav",
        }
        if translated["speed"] != 1.0:
            payload["speed"] = translated["speed"]
        if translated["instructions"]:
            payload["instructions"] = translated["instructions"]

        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{base}/audio/speech",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"OpenAI TTS HTTP {resp.status_code}: {resp.text[:200]}")
            return resp.content, "wav"

    async def list_voices(self) -> List[TTSVoice]:
        return OPENAI_VOICES

    async def health_check(self, *, probe: bool = False) -> Dict[str, Any]:
        return {
            "ok": bool(self.api_key),
            "mode": "passive",
            "service": self.service_type,
            "provider": self.provider_name,
            "error": None if self.api_key else "Missing API key",
        }
