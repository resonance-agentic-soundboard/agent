import asyncio
import os
from typing import Any, Optional, Tuple

from app.adapters.registry import register_adapter
from app.adapters.stt.base import BaseSTTAdapter
from app.telemetry import telemetry

# Prevent silent multi-minute hangs if huggingface.co is blocked by DNS/firewall
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "15")

_cached_model = None
_cached_key: Optional[Tuple[str, str]] = None


@register_adapter("stt", "local", aliases=("whisper", "faster-whisper"))
class LocalWhisperSTTAdapter(BaseSTTAdapter):
    """Runs faster-whisper locally inside the container."""

    provider_name = "local"
    display_name = "Local Faster-Whisper"

    def __init__(self, model: str = "base.en", device: str = "cpu") -> None:
        super().__init__(model=model or "base.en")
        self.device = (device or "cpu").strip()

    @classmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "LocalWhisperSTTAdapter":
        return cls(
            model=getattr(cfg, "whisper_model", "") or "base.en",
            device=getattr(cfg, "whisper_device", "") or "cpu",
        )

    def _get_or_load_model(self):
        global _cached_model, _cached_key
        key = (self.model, self.device)
        if _cached_model is not None and _cached_key == key:
            return _cached_model

        from faster_whisper import WhisperModel

        compute_type = "float16" if self.device == "cuda" else "int8"
        telemetry.emit(
            "STT",
            f"Loading local faster-whisper '{self.model}' on {self.device} ({compute_type})...",
            "INFO",
        )
        _cached_model = WhisperModel(self.model, device=self.device, compute_type=compute_type)
        _cached_key = key
        telemetry.emit("STT", f"Local Whisper '{self.model}' ready", "INFO")
        return _cached_model

    def _transcribe_sync(self, pcm_bytes: bytes) -> str:
        import numpy as np

        model = self._get_or_load_model()
        audio_f32 = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = model.transcribe(
            audio_f32,
            language="en",
            beam_size=1,
            best_of=1,
            condition_on_previous_text=False,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 300},
        )
        return " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()

    async def transcribe(self, pcm_bytes: bytes, sample_rate: int = 16000) -> str:
        if not pcm_bytes:
            return ""
        return await asyncio.to_thread(self._transcribe_sync, pcm_bytes)
