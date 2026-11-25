import asyncio
import re
from typing import Any, Awaitable, Callable, List, Optional, Tuple

SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n+")
_INLINE_VOCAL_CUE_RE = re.compile(
    r"<\s*(?:laugh|chuckle|snicker|gasp|breath|sigh|cough|throat[- ]clearing|tsk|whimper|yawn|groan|sniff|snort|short pause|long pause|pause)\s*>",
    re.IGNORECASE,
)


def supports_inline_vocal_cues(provider_name: str, model_name: Optional[str] = "") -> bool:
    """Returns True when the target TTS model natively performs angle-bracketed vocal cues (Gemini 3.8 TTS)."""
    prov = (provider_name or "").strip().lower()
    model = (model_name or "").strip().lower()
    return prov == "google" and (model.startswith("gemini-3.") or "3.8" in model)


def prepare_tts_text(
    text: str,
    *,
    provider_name: str,
    model_name: Optional[str] = "",
) -> str:
    """Preserves inline vocal cues on Gemini 3.8 TTS and strips them cleanly on all other TTS providers/models."""
    raw = (text or "").strip()
    if not raw:
        return ""
    if supports_inline_vocal_cues(provider_name, model_name):
        return raw
    cleaned = _INLINE_VOCAL_CUE_RE.sub(" ", raw)
    cleaned = re.sub(r"\s+([,.!?;:])", r"\1", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


class SentenceBuffer:
    def __init__(self) -> None:
        self._buf = ""

    def push(self, token: str) -> List[str]:
        self._buf += token
        parts = SENTENCE_BOUNDARY.split(self._buf)
        if len(parts) <= 1:
            return []
        self._buf = parts[-1]
        return [p.strip() for p in parts[:-1] if p.strip()]

    def flush(self) -> List[str]:
        rem = self._buf.strip()
        self._buf = ""
        return [rem] if rem else []


def split_sentences(text: str) -> List[str]:
    """Statelessly splits complete text into trimmed non-empty sentences without dropping earlier parts."""
    clean = (text or "").strip()
    if not clean:
        return []
    return [part.strip() for part in SENTENCE_BOUNDARY.split(clean) if part and part.strip()]


def _split_long_segment(segment: str, max_chars: int) -> List[str]:
    words = segment.split()
    if not words:
        return []
    pieces: List[str] = []
    cur = ""
    for word in words:
        candidate = f"{cur} {word}" if cur else word
        if len(candidate) <= max_chars:
            cur = candidate
        else:
            if cur:
                pieces.append(cur)
            if len(word) <= max_chars:
                cur = word
            else:
                # Extreme single-token fallback so nothing is ever lost
                for i in range(0, len(word), max_chars):
                    chunk = word[i : i + max_chars]
                    if len(chunk) == max_chars:
                        pieces.append(chunk)
                    else:
                        cur = chunk
                if len(word) % max_chars == 0:
                    cur = ""
    if cur:
        pieces.append(cur)
    return pieces


def coalesce_tts_chunks(text: str, max_chars: int = 900) -> List[str]:
    """Keeps short/normal paragraphs in 1 batch and splits oversized monologues cleanly at sentence boundaries."""
    clean = (text or "").strip()
    if not clean:
        return []
    if max_chars <= 0 or len(clean) <= max_chars:
        return [clean]

    chunks: List[str] = []
    current = ""
    for sentence in split_sentences(clean):
        if len(sentence) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_long_segment(sentence, max_chars))
            continue

        candidate = f"{current} {sentence}" if current else sentence
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = sentence

    if current:
        chunks.append(current)
    return chunks


def is_google_free_tts_tier(provider_name: str, google_api_tier: Optional[str]) -> bool:
    """Returns True when TTS uses Google Gemini on the Free API tier (requires batched pacing)."""
    return (provider_name or "").strip().lower() == "google" and (
        (google_api_tier or "paid").strip().lower() != "paid"
    )


def should_stream_tts_by_sentence(
    provider_name: str,
    google_api_tier: Optional[str] = "paid",
) -> bool:
    """Returns True when an adapter should dispatch each LLM sentence immediately during streaming.

    Google Gemini TTS uses coalesced single-reply dispatch on both tiers (Paid streams audio chunks
    internally over SSE; Free batches unary calls with inter-chunk pacing) to prevent multi-sentence
    RPM bursts on preview TTS quotas.
    """
    _ = google_api_tier
    return (provider_name or "").strip().lower() != "google"


def plan_tts_chunks(
    text: str,
    *,
    provider_name: str,
    google_api_tier: Optional[str] = "paid",
    max_chars: int = 900,
) -> Tuple[List[str], float]:
    """Returns (chunks, inter_chunk_delay_sec) honoring Google single-reply coalescing vs sentence splits."""
    if (provider_name or "").strip().lower() == "google":
        delay = 0.5 if is_google_free_tts_tier(provider_name, google_api_tier) else 0.0
        return coalesce_tts_chunks(text, max_chars=max_chars), delay
    return split_sentences(text), 0.0


async def dispatch_tts_text(
    text: str,
    *,
    tts_adapter: Any,
    voice: str,
    volume: float,
    forward_tts_fn: Callable[[bytes, str, float], Awaitable[Tuple[bool, str]]],
    google_api_tier: Optional[str] = "paid",
    max_chars: int = 900,
) -> bool:
    """Chunks/batches text per provider & tier, sanitizes vocal cues, streams synthesis, and forwards audio to Bot VC."""
    provider_name = getattr(tts_adapter, "provider_name", "")
    model_name = getattr(tts_adapter, "model", "")
    chunks, inter_delay = plan_tts_chunks(
        text,
        provider_name=provider_name,
        google_api_tier=google_api_tier,
        max_chars=max_chars,
    )
    any_ok = False
    for idx, chunk in enumerate(chunks):
        spoken = prepare_tts_text(chunk, provider_name=provider_name, model_name=model_name)
        if not spoken:
            continue
        if idx > 0 and inter_delay > 0:
            await asyncio.sleep(inter_delay)
        async for audio_bytes, ext in tts_adapter.synthesize_stream(spoken, voice):
            if audio_bytes:
                ok, _ = await forward_tts_fn(audio_bytes, ext, volume)
                if ok:
                    any_ok = True
    return any_ok
