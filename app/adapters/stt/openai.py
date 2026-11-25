from typing import Any, Dict
import httpx

from app.adapters.registry import register_adapter
from app.adapters.stt.base import BaseSTTAdapter, pcm16_to_wav_bytes


@register_adapter("stt", "openai", default=True, fallback=True)
class OpenAISTTAdapter(BaseSTTAdapter):
    """Transcribes speech via OpenAI's /v1/audio/transcriptions endpoint."""

    provider_name = "openai"
    display_name = "OpenAI Whisper / Transcribe"

    @classmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "OpenAISTTAdapter":
        return cls(
            api_key=getattr(cfg, "openai_api_key", ""),
            model=getattr(cfg, "stt_model", "") or "gpt-4o-mini-transcribe",
            base_url="https://api.openai.com/v1",
        )

    async def transcribe(self, pcm_bytes: bytes, sample_rate: int = 16000) -> str:
        if not pcm_bytes:
            return ""
        if not self.api_key:
            raise RuntimeError("OpenAI STT requires your OpenAI API key.")

        base = self.base_url or "https://api.openai.com/v1"
        model_id = self.model or "gpt-4o-mini-transcribe"
        wav_bytes = pcm16_to_wav_bytes(pcm_bytes, sample_rate=sample_rate)

        form_data = {
            "model": model_id,
            "language": "en",
        }

        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{base}/audio/transcriptions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                data=form_data,
                files={"file": ("utterance.wav", wav_bytes, "audio/wav")},
            )

        if resp.status_code != 200:
            raise RuntimeError(f"OpenAI STT HTTP {resp.status_code}: {resp.text[:250]}")

        return (resp.json().get("text") or "").strip()

    async def health_check(self, *, probe: bool = False) -> Dict[str, Any]:
        return {
            "ok": bool(self.api_key),
            "mode": "passive",
            "service": self.service_type,
            "provider": self.provider_name,
            "error": None if self.api_key else "Missing OpenAI API key",
        }
