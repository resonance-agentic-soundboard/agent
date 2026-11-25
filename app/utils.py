import array
import io
import math
import sys
import wave
from datetime import datetime, timedelta, timezone
from typing import Optional, Union
from zoneinfo import ZoneInfo


def resolve_tz(tz_name: str) -> Union[ZoneInfo, timezone]:
    """Resolves an IANA timezone name with a safe UTC+10 fallback."""
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return timezone(timedelta(hours=10))


def current_time_banner(tz_name: str) -> str:
    """Formats the current local date and time for LLM system prompts."""
    tz = resolve_tz(tz_name)
    return datetime.now(tz).strftime("%A, %B %d, %Y at %I:%M %p %Z")


def format_local_dt(epoch_utc: float, tz_name: str) -> str:
    """Formats a UTC Unix epoch timestamp into a readable local date/time string."""
    tz = resolve_tz(tz_name)
    dt = datetime.fromtimestamp(epoch_utc, tz=timezone.utc).astimezone(tz)
    return dt.strftime("%a %d %b %Y at %I:%M %p %Z")


def format_interval(seconds: Optional[int]) -> str:
    """Formats a repeat interval in seconds into a concise human-readable label."""
    if not seconds or seconds <= 0:
        return "One-time"
    if seconds % 604800 == 0:
        weeks = seconds // 604800
        return "Weekly" if weeks == 1 else f"Every {weeks} weeks"
    if seconds % 86400 == 0:
        days = seconds // 86400
        return "Daily" if days == 1 else f"Every {days} days"
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return "Hourly" if hours == 1 else f"Every {hours} hours"
    if seconds % 60 == 0:
        mins = seconds // 60
        return f"Every {mins} min"
    return f"Every {seconds}s"


def smooth_pcm16_tail(
    pcm_bytes: bytes,
    sample_rate: int = 24000,
    fade_ms: float = 12.0,
    pad_ms: float = 40.0,
) -> bytes:
    """Applies a short cosine fade-out and trailing zero-PCM pad to prevent end-of-utterance clicks/static."""
    aligned_len = len(pcm_bytes) & ~1
    if aligned_len <= 0:
        return b""
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:aligned_len])
    if sys.byteorder == "big":
        samples.byteswap()

    fade_count = min(len(samples), max(0, int(round(sample_rate * fade_ms / 1000.0))))
    if fade_count > 0:
        start = len(samples) - fade_count
        for i in range(fade_count):
            gain = 0.5 * (1.0 + math.cos(math.pi * (i + 1) / fade_count))
            samples[start + i] = int(round(samples[start + i] * gain))

    if sys.byteorder == "big":
        samples.byteswap()
    out_bytes = samples.tobytes()

    pad_count = max(0, int(round(sample_rate * pad_ms / 1000.0)))
    if pad_count > 0:
        out_bytes += b"\x00\x00" * pad_count
    return out_bytes


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    """Wraps raw 16-bit signed mono PCM bytes into an in-memory WAV container."""
    aligned_len = len(pcm_bytes) & ~1
    aligned_pcm = pcm_bytes[:aligned_len]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(aligned_pcm)
    return buf.getvalue()
