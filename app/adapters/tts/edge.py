import asyncio
from typing import Any, Dict, List, Optional, Tuple

from app.adapters.registry import register_adapter
from app.adapters.tts.base import BaseTTSAdapter, TTSVoice, compute_emotion_axes
from app.adapters.tts.speech import prepare_tts_text

EDGE_VOICES: List[TTSVoice] = [
    TTSVoice(id="en-GB-RyanNeural", name="Ryan (UK Male)", description="Dry, deadpan British male (Great for snark)"),
    TTSVoice(id="en-AU-WilliamNeural", name="William (AU Male)", description="Grounded Australian male"),
    TTSVoice(id="en-US-ChristopherNeural", name="Christopher (US Male)", description="Deep, calm, unimpressed US male"),
    TTSVoice(id="en-US-GuyNeural", name="Guy (US Male)", description="Conversational US male"),
    TTSVoice(id="en-GB-SoniaNeural", name="Sonia (UK Female)", description="Sharp, dry British female"),
    TTSVoice(id="en-US-AriaNeural", name="Aria (US Female)", description="Expressive US female"),
]


@register_adapter("tts", "edge", default=True)
class EdgeTTSAdapter(BaseTTSAdapter):
    """Free, keyless neural TTS backed by Microsoft Edge's online speech service."""

    provider_name = "edge"
    display_name = "Microsoft Edge Neural TTS"
    speaks_server_side = True

    @classmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "EdgeTTSAdapter":
        return cls()

    def translate_emotion(
        self,
        emotion: Optional[Any],
        voice: str = "",
    ) -> Dict[str, Any]:
        clean_voice = (voice or "").strip()
        is_edge_voice = bool(clean_voice and "-" in clean_voice and not clean_voice.lower().startswith("browser"))
        voice_id = clean_voice if is_edge_voice else "en-GB-RyanNeural"
        axes = compute_emotion_axes(emotion)
        rate_pct = max(-14, min(12, int(round(-4 + axes["energy"] * 12))))
        pitch_hz = max(-8, min(6, int(round(-2 + axes["pitch_bias"] * 6))))
        return {
            "supported": True,
            "mode": "prosody",
            "provider": self.provider_name,
            "voice": voice_id,
            "rate": f"{rate_pct:+d}%",
            "pitch": f"{pitch_hz:+d}Hz",
            "energy": round(axes["energy"], 2),
            "pitchBias": round(axes["pitch_bias"], 2),
        }

    async def _collect_stream(self, text: str, voice: str, rate: str, pitch: str) -> bytes:
        import edge_tts

        communicate = edge_tts.Communicate(
            text=text,
            voice=voice,
            rate=rate,
            pitch=pitch,
        )
        chunks: List[bytes] = []
        async for packet in communicate.stream():
            if packet.get("type") == "audio" and packet.get("data"):
                chunks.append(packet["data"])
        return b"".join(chunks)

    async def synthesize(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
    ) -> Tuple[bytes, str]:
        clean_text = prepare_tts_text(text, provider_name=self.provider_name, model_name=self.model)
        if not clean_text:
            return b"", ""

        prosody = self.translate_emotion(emotion, voice=voice)
        try:
            audio_bytes = await asyncio.wait_for(
                self._collect_stream(clean_text, prosody["voice"], prosody["rate"], prosody["pitch"]),
                timeout=25.0,
            )
        except asyncio.TimeoutError as exc:
            raise RuntimeError("Edge TTS timed out after 25s") from exc

        if not audio_bytes:
            raise RuntimeError(f"Edge TTS returned empty audio for voice '{prosody['voice']}'")

        return audio_bytes, "mp3"

    async def list_voices(self) -> List[TTSVoice]:
        return EDGE_VOICES
