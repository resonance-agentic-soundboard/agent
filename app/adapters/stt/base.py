from abc import abstractmethod

from app.adapters.base import BaseAdapter
from app.utils import pcm16_to_wav_bytes

__all__ = ["BaseSTTAdapter", "pcm16_to_wav_bytes"]


class BaseSTTAdapter(BaseAdapter):
    """Abstract base class for Speech-to-Text providers."""

    service_type: str = "stt"
    provider_name: str = "base"

    @abstractmethod
    async def transcribe(self, pcm_bytes: bytes, sample_rate: int = 16000) -> str:
        """Transcribes 16-bit mono PCM audio into text."""
        return ""
