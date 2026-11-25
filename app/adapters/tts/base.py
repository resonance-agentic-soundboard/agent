from abc import abstractmethod
import re
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple
from pydantic import BaseModel

from app.adapters.base import BaseAdapter

_HIGH_ENERGY_TERMS = {
    "excitement", "excited", "hype", "hyped", "energy", "energetic", "manic",
    "chaos", "chaotic", "anger", "angry", "rage", "fury", "irritation", "irritated",
    "annoyance", "annoyed", "frustration", "frustrated", "urgency", "urgent",
    "panic", "enthusiasm", "enthusiastic", "playful", "playfulness", "amusement",
    "amused", "cheerful", "happy", "joy", "elated", "intensity", "intense",
    "passionate", "ecstatic", "frantic", "hyper", "animated",
}

_LOW_ENERGY_TERMS = {
    "deadpan", "dry", "tired", "bored", "boredom", "apathy", "apathetic", "calm",
    "chill", "relaxed", "melancholy", "sad", "sadness", "gloomy", "weary",
    "exhausted", "flat", "monotone", "stoic", "unimpressed", "disdain", "cynical",
    "cynicism", "sarcasm", "sarcastic", "snark", "snarky", "skepticism", "skeptical",
    "aloof", "brooding", "serious", "somber", "sleepy", "detached", "indifferent",
}

_HIGH_PITCH_TERMS = {
    "excitement", "excited", "hype", "hyped", "cheerful", "happy", "joy",
    "playful", "playfulness", "amusement", "amused", "curiosity", "curious",
    "surprise", "surprised", "warmth", "warm", "friendly", "enthusiasm",
    "enthusiastic", "manic", "chaotic", "chaos", "panic", "teasing", "mischief",
    "mischievous", "bright", "upbeat", "wonder",
}

_LOW_PITCH_TERMS = {
    "deadpan", "brooding", "serious", "somber", "tired", "bored", "boredom",
    "weary", "exhausted", "annoyance", "annoyed", "irritation", "irritated",
    "anger", "angry", "disdain", "unimpressed", "stoic", "calm", "gloomy", "sad",
    "sadness", "menacing", "grim", "cynical", "cynicism", "dry", "sarcasm",
    "sarcastic", "snark", "snarky", "grumpy", "flat", "monotone",
}


def _extract_vectors(emotion: Optional[Any]) -> List[Tuple[str, int]]:
    if emotion is None:
        return []
    raw_list = getattr(emotion, "vectors", None)
    if raw_list is None and isinstance(emotion, (list, tuple)):
        raw_list = emotion
    if not raw_list:
        return []
    out: List[Tuple[str, int]] = []
    for item in raw_list:
        if isinstance(item, dict):
            name = str(item.get("name", "")).strip()
            intensity = int(item.get("intensity", 0) or 0)
        else:
            name = str(getattr(item, "name", "") or "").strip()
            intensity = int(getattr(item, "intensity", 0) or 0)
        if name and intensity > 0:
            out.append((name, max(0, min(100, intensity))))
    return out


def compute_emotion_axes(emotion: Optional[Any]) -> Dict[str, Any]:
    """Translates arbitrary named emotional vectors into normalized vocal axes.

    Returns:
        {
            "active": [(name, intensity), ...],
            "dominant": (name, intensity) | None,
            "energy": float in [-1.0, 1.0],
            "pitch_bias": float in [-1.0, 1.0],
            "style_hint": str,
        }
    """
    active = [(n, i) for n, i in _extract_vectors(emotion) if i >= 15]
    style_hint = ""
    if emotion is not None and hasattr(emotion, "to_style_hint"):
        try:
            style_hint = str(emotion.to_style_hint() or "").strip()
        except Exception:
            style_hint = ""
    elif active:
        top = sorted(active, key=lambda pair: pair[1], reverse=True)[:3]
        style_hint = "Emotional delivery: " + ", ".join(
            f"{name.lower()} ({val}%)" for name, val in top
        )

    if not active:
        return {
            "active": [],
            "dominant": None,
            "energy": 0.0,
            "pitch_bias": 0.0,
            "style_hint": style_hint,
        }

    energy_num = 0.0
    energy_den = 0.0
    pitch_num = 0.0
    pitch_den = 0.0

    for name, intensity in active:
        weight = intensity / 100.0
        tokens = set(re.findall(r"[a-z]+", name.lower()))
        if tokens & _HIGH_ENERGY_TERMS:
            energy_num += weight
            energy_den += weight
        if tokens & _LOW_ENERGY_TERMS:
            energy_num -= weight
            energy_den += weight
        if tokens & _HIGH_PITCH_TERMS:
            pitch_num += weight
            pitch_den += weight
        if tokens & _LOW_PITCH_TERMS:
            pitch_num -= weight
            pitch_den += weight

    energy = max(-1.0, min(1.0, (energy_num / energy_den) if energy_den > 0 else 0.0))
    pitch_bias = max(-1.0, min(1.0, (pitch_num / pitch_den) if pitch_den > 0 else 0.0))
    # Scale subtle vectors proportionally by the max intensity contributing to the axis
    max_weight = max(i for _, i in active) / 100.0
    energy = max(-1.0, min(1.0, energy * max_weight))
    pitch_bias = max(-1.0, min(1.0, pitch_bias * max_weight))

    dominant = max(active, key=lambda pair: pair[1])
    return {
        "active": active,
        "dominant": dominant,
        "energy": energy,
        "pitch_bias": pitch_bias,
        "style_hint": style_hint,
    }


class TTSVoice(BaseModel):
    id: str
    name: str
    description: Optional[str] = None


class BaseTTSAdapter(BaseAdapter):
    """Abstract base class for Text-to-Speech providers."""

    service_type: str = "tts"
    provider_name: str = "base"
    speaks_server_side: bool = True

    def translate_emotion(
        self,
        emotion: Optional[Any],
        voice: str = "",
    ) -> Dict[str, Any]:
        """Maps Resonance's tracked EmotionSnapshot into controls supported by this TTS backend."""
        return {
            "supported": False,
            "mode": "none",
            "provider": self.provider_name,
            "voice": voice,
        }

    @abstractmethod
    async def synthesize(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
    ) -> Tuple[bytes, str]:
        """Synthesizes text into audio bytes. Returns (audio_bytes, file_ext)."""
        return b"", ""

    async def synthesize_stream(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
    ) -> AsyncIterator[Tuple[bytes, str]]:
        """Yields playable (audio_bytes, file_ext) packets as they become available."""
        audio_bytes, ext = await self.synthesize(text, voice, emotion=emotion)
        if audio_bytes:
            yield audio_bytes, ext

    @abstractmethod
    async def list_voices(self) -> List[TTSVoice]:
        """Returns available voices for this TTS provider."""
        return []
