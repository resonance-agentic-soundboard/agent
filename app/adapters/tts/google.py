import array
import asyncio
import base64
import json
import random
import re
import struct
import sys
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple
import httpx

from app.adapters.registry import register_adapter
from app.adapters.tts.base import BaseTTSAdapter, TTSVoice, compute_emotion_axes
from app.adapters.tts.speech import prepare_tts_text
from app.telemetry import telemetry
from app.utils import pcm16_to_wav_bytes, smooth_pcm16_tail

GEMINI_VOICES: List[TTSVoice] = [
    TTSVoice(id="Charon", name="Charon (Male)", description="Deep, grounded, informative (Best for deadpan/snark)"),
    TTSVoice(id="Fenrir", name="Fenrir (Male)", description="Excitable, punchy, expressive"),
    TTSVoice(id="Orus", name="Orus (Male)", description="Firm, dry, matter-of-fact"),
    TTSVoice(id="Enceladus", name="Enceladus (Male)", description="Breathy, low-energy, unimpressed"),
    TTSVoice(id="Puck", name="Puck (Male)", description="Upbeat, sarcastic banter"),
    TTSVoice(id="Kore", name="Kore (Female)", description="Firm, crisp, sharp"),
    TTSVoice(id="Aoede", name="Aoede (Female)", description="Breezy, conversational"),
    TTSVoice(id="Zephyr", name="Zephyr (Female)", description="Bright, expressive"),
    TTSVoice(id="Leda", name="Leda (Female)", description="Youthful, dry wit"),
]

VALID_VOICE_IDS = {v.id for v in GEMINI_VOICES}

GOOGLE_TTS_MODELS: List[Dict[str, str]] = [
    {"id": "gemini-2.5-flash-preview-tts", "label": "gemini-2.5-flash-preview-tts (Balanced Flash TTS)"},
    {"id": "gemini-2.5-pro-preview-tts", "label": "gemini-2.5-pro-preview-tts (Expressive Pro TTS)"},
    {"id": "gemini-3.8-flash-lite-tts", "label": "gemini-3.8-flash-lite-tts (Ultra-Low-Latency)"},
    {"id": "gemini-3.8-flash-tts", "label": "gemini-3.8-flash-tts (Next-Gen Flash TTS)"},
]
VALID_GOOGLE_MODEL_IDS = {m["id"] for m in GOOGLE_TTS_MODELS}
DEFAULT_GOOGLE_TTS_MODEL = "gemini-2.5-flash-preview-tts"


def _resolve_google_model_id(raw_model: Optional[str]) -> str:
    raw = (raw_model or "").strip()
    if raw in VALID_GOOGLE_MODEL_IDS or (raw.startswith("gemini-") and "tts" in raw):
        return raw
    return DEFAULT_GOOGLE_TTS_MODEL


def _is_gemini_38_tts_model(model_id: str) -> bool:
    low = (model_id or "").strip().lower()
    return low.startswith("gemini-3.") or "3.8" in low


_IMPERATIVE_STYLE_RE = re.compile(
    r"^\s*(?:say|speak|read|deliver|whisper|narrate|perform|talk|utter)\b",
    re.IGNORECASE,
)


def _parse_sample_rate(mime_type: str, default: int = 24000) -> int:
    rate_match = re.search(r"rate=(\d+)", mime_type or "")
    if rate_match:
        try:
            rate = int(rate_match.group(1))
            if 8000 <= rate <= 96000:
                return rate
        except ValueError:
            pass
    return default


def _normalize_pcm_bytes(
    raw_pcm: bytes,
    *,
    audio_format: int = 1,
    num_channels: int = 1,
    bits_per_sample: int = 16,
    big_endian: bool = False,
) -> bytes:
    """Normalizes decoded audio payload into 16-bit signed little-endian mono PCM."""
    if not raw_pcm:
        return b""

    if audio_format == 3 and bits_per_sample == 32:
        frame_bytes = 4 * max(1, num_channels)
        usable = len(raw_pcm) - (len(raw_pcm) % frame_bytes)
        if usable <= 0:
            return b""
        fmt_char = ">" if big_endian else "<"
        floats = struct.unpack(f"{fmt_char}{usable // 4}f", raw_pcm[:usable])
        out = array.array("h")
        if num_channels >= 2:
            for i in range(0, len(floats), num_channels):
                mono = sum(floats[i : i + num_channels]) / float(num_channels)
                clamped = max(-1.0, min(1.0, mono))
                out.append(int(round(clamped * 32767.0)))
        else:
            for f_val in floats:
                clamped = max(-1.0, min(1.0, f_val))
                out.append(int(round(clamped * 32767.0)))
        if sys.byteorder == "big":
            out.byteswap()
        return out.tobytes()

    if bits_per_sample == 16:
        sample_width = 2
        frame_bytes = sample_width * max(1, num_channels)
        usable = len(raw_pcm) - (len(raw_pcm) % frame_bytes)
        if usable <= 0:
            return b""
        pcm = raw_pcm[:usable]
        if big_endian or num_channels >= 2:
            samples = array.array("h")
            samples.frombytes(pcm)
            # Interpret incoming bytes according to source endianness
            if (sys.byteorder == "little" and big_endian) or (sys.byteorder == "big" and not big_endian):
                samples.byteswap()
            if num_channels >= 2:
                mono = array.array("h")
                for i in range(0, len(samples), num_channels):
                    avg = sum(samples[i : i + num_channels]) // num_channels
                    mono.append(max(-32768, min(32767, avg)))
                samples = mono
            if sys.byteorder == "big":
                samples.byteswap()
            return samples.tobytes()
        return pcm

    # Fallback: enforce 16-bit frame boundary
    return raw_pcm[: (len(raw_pcm) & ~1)]


def _strip_wav_header(raw_bytes: bytes, fallback_rate: int = 24000, mime_type: str = "") -> Tuple[bytes, int]:
    """Extracts strictly bounded 16-bit mono PCM + sample rate from RIFF/WAVE or raw PCM blobs."""
    low_mime = (mime_type or "").lower()
    is_big_endian = "endian=big" in low_mime

    if len(raw_bytes) >= 44 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WAVE":
        rate = fallback_rate
        audio_format = 1
        num_channels = 1
        bits_per_sample = 16
        pos = 12
        total = len(raw_bytes)
        while pos + 8 <= total:
            chunk_id = raw_bytes[pos : pos + 4]
            chunk_size = int.from_bytes(raw_bytes[pos + 4 : pos + 8], "little")
            data_start = pos + 8
            if chunk_id == b"fmt " and data_start + 16 <= total:
                audio_format = int.from_bytes(raw_bytes[data_start : data_start + 2], "little")
                num_channels = max(1, int.from_bytes(raw_bytes[data_start + 2 : data_start + 4], "little"))
                hdr_rate = int.from_bytes(raw_bytes[data_start + 4 : data_start + 8], "little")
                if 8000 <= hdr_rate <= 96000:
                    rate = hdr_rate
                bits_per_sample = int.from_bytes(raw_bytes[data_start + 14 : data_start + 16], "little") or 16
            elif chunk_id == b"data":
                if 0 < chunk_size < 0xFFFFFFFF and data_start + chunk_size <= total:
                    data_end = data_start + chunk_size
                    trailing = total - data_end
                    if trailing > 1:
                        telemetry.emit(
                            "TTS",
                            f"Trimmed {trailing}B trailing non-audio RIFF bytes after WAV data chunk",
                            "DEBUG",
                        )
                else:
                    data_end = total
                pcm_slice = raw_bytes[data_start:data_end]
                return (
                    _normalize_pcm_bytes(
                        pcm_slice,
                        audio_format=audio_format,
                        num_channels=num_channels,
                        bits_per_sample=bits_per_sample,
                        big_endian=False,
                    ),
                    rate,
                )
            advance = chunk_size + (chunk_size % 2)
            if advance < 0 or data_start + advance > total:
                break
            pos = data_start + advance

        hdr_rate = int.from_bytes(raw_bytes[24:28], "little")
        rate = hdr_rate if 8000 <= hdr_rate <= 96000 else fallback_rate
        return _normalize_pcm_bytes(raw_bytes[44:], big_endian=False), rate

    return _normalize_pcm_bytes(raw_bytes, big_endian=is_big_endian), fallback_rate


def _extract_audio_parts(payload_obj: Dict[str, Any]) -> List[Tuple[bytes, int]]:
    """Extracts all decoded (pcm_bytes, sample_rate) audio fragments from a Gemini candidate payload."""
    out: List[Tuple[bytes, int]] = []
    for cand in payload_obj.get("candidates") or []:
        content = cand.get("content") or {}
        for part in content.get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if not isinstance(inline, dict):
                continue
            b64_data = inline.get("data")
            if not b64_data:
                continue
            mime_type = str(inline.get("mimeType") or inline.get("mime_type") or "audio/L16;codec=pcm;rate=24000")
            raw_bytes = base64.b64decode(b64_data)
            if not raw_bytes:
                continue
            fallback_rate = _parse_sample_rate(mime_type, default=24000)
            pcm_bytes, sample_rate = _strip_wav_header(raw_bytes, fallback_rate=fallback_rate, mime_type=mime_type)
            if pcm_bytes:
                out.append((pcm_bytes, sample_rate))
    return out


def _decode_audio_blob(b64_data: Any, mime_type: str = "audio/l16;rate=24000") -> Optional[Tuple[bytes, int]]:
    if not b64_data or not isinstance(b64_data, str):
        return None
    raw_bytes = base64.b64decode(b64_data)
    if not raw_bytes:
        return None
    fallback_rate = _parse_sample_rate(mime_type or "", default=24000)
    pcm_bytes, sample_rate = _strip_wav_header(raw_bytes, fallback_rate=fallback_rate, mime_type=mime_type or "")
    if not pcm_bytes:
        return None
    return pcm_bytes, sample_rate


def _extract_interaction_audio_parts(
    payload_obj: Dict[str, Any],
    *,
    streaming: bool = False,
) -> List[Tuple[bytes, int]]:
    """Extracts decoded (pcm_bytes, sample_rate) from Interactions SSE deltas/outputs or generateContent candidates."""
    out: List[Tuple[bytes, int]] = []
    if not isinstance(payload_obj, dict):
        return out

    event_type = payload_obj.get("event_type")

    # 1. Interactions SSE streaming delta (event_type == "step.delta", delta.type == "audio")
    if event_type == "step.delta":
        delta = payload_obj.get("delta") or {}
        if isinstance(delta, dict) and delta.get("type") == "audio":
            decoded = _decode_audio_blob(
                delta.get("data"),
                str(delta.get("mime_type") or delta.get("mimeType") or "audio/l16;rate=24000"),
            )
            if decoded:
                out.append(decoded)
        return out

    # During SSE streaming, ignore non-delta Interactions lifecycle events (e.g. step.stop, interaction.completed)
    # so terminal summary payloads never append duplicate or trailing metadata bytes after streamed deltas.
    if streaming and event_type is not None:
        return out

    # 2. Interactions unary output_audio helper field
    out_audio = payload_obj.get("output_audio")
    if isinstance(out_audio, dict):
        decoded = _decode_audio_blob(
            out_audio.get("data"),
            str(out_audio.get("mime_type") or out_audio.get("mimeType") or "audio/wav"),
        )
        if decoded:
            out.append(decoded)

    # 3. Interactions unary outputs list
    for item in payload_obj.get("outputs") or []:
        if isinstance(item, dict) and item.get("type") == "audio":
            decoded = _decode_audio_blob(
                item.get("data"),
                str(item.get("mime_type") or item.get("mimeType") or "audio/wav"),
            )
            if decoded:
                out.append(decoded)

    # 4. Interactions unary steps[].content blocks
    for step in payload_obj.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for block in step.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "audio":
                decoded = _decode_audio_blob(
                    block.get("data"),
                    str(block.get("mime_type") or block.get("mimeType") or "audio/wav"),
                )
                if decoded:
                    out.append(decoded)

    if out:
        return out

    # 5. Standard generateContent candidate parts fallback
    return _extract_audio_parts(payload_obj)


@register_adapter("tts", "google")
class GoogleTTSAdapter(BaseTTSAdapter):
    """Uses Gemini TTS via Google AI Studio API key (x-goog-api-key)."""

    provider_name = "google"
    display_name = "Google Gemini TTS"
    speaks_server_side = True

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        model: str = DEFAULT_GOOGLE_TTS_MODEL,
        style: str = "",
        api_tier: str = "paid",
    ) -> None:
        resolved_model = _resolve_google_model_id(model)
        super().__init__(api_key=api_key, base_url=base_url, model=resolved_model)
        self.style = (style or "").strip()
        self.api_tier = "free" if (api_tier or "paid").strip().lower() == "free" else "paid"

    @classmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "GoogleTTSAdapter":
        return cls(
            api_key=getattr(cfg, "google_api_key", ""),
            model=_resolve_google_model_id(getattr(cfg, "tts_model", "")),
            style=getattr(cfg, "tts_style", ""),
            api_tier=getattr(cfg, "google_api_tier", "paid"),
        )

    def translate_emotion(
        self,
        emotion: Optional[Any],
        voice: str = "",
    ) -> Dict[str, Any]:
        voice_id = voice if voice in VALID_VOICE_IDS else "Charon"
        axes = compute_emotion_axes(emotion)
        hint = axes["style_hint"]
        if self.style and hint:
            combined = f"{self.style.rstrip('.')}. {hint}"
        else:
            combined = self.style or hint
        return {
            "supported": True,
            "mode": "style_prompt",
            "provider": self.provider_name,
            "voice": voice_id,
            "stylePrompt": combined,
            "activeVectors": len(axes["active"]),
        }

    def _build_payload(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        """Builds a Gemini 2.5 generateContent/streamGenerateContent TTS payload with imperative stage framing."""
        translated = self.translate_emotion(emotion, voice=voice)
        voice_id = translated["voice"]
        model_id = _resolve_google_model_id(self.model)
        style_prompt = (translated.get("stylePrompt") or self.style or "").strip()
        if style_prompt:
            if _IMPERATIVE_STYLE_RE.match(style_prompt):
                spoken_prompt = f"{style_prompt.rstrip(':.')}:\n{text}"
            else:
                spoken_prompt = f"Say the following in this exact delivery style ({style_prompt.rstrip('.')}):\n{text}"
        else:
            spoken_prompt = text
        payload = {
            "contents": [{"parts": [{"text": spoken_prompt}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {
                            "voiceName": voice_id,
                        }
                    }
                },
            },
        }
        return model_id, payload

    def _build_interactions_payload(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
        *,
        stream: bool = False,
    ) -> Tuple[str, Dict[str, Any]]:
        """Builds a Gemini 3.8 Interactions API TTS payload keeping text verbatim and style in speech_metadata."""
        translated = self.translate_emotion(emotion, voice=voice)
        voice_id = translated["voice"]
        model_id = _resolve_google_model_id(self.model)
        style_prompt = (translated.get("stylePrompt") or self.style or "").strip()
        text_block: Dict[str, Any] = {
            "type": "text",
            "text": text,
        }
        if style_prompt:
            text_block["annotations"] = [
                {
                    "type": "speech_metadata",
                    "style": style_prompt,
                }
            ]
        payload: Dict[str, Any] = {
            "model": model_id,
            "input": [text_block],
            "response_format": {"type": "audio"},
            "generation_config": {
                "speech_config": [
                    {
                        "voice": voice_id,
                    }
                ]
            },
            "stream": stream,
        }
        return model_id, payload

    @staticmethod
    def _parse_retry_delay_sec(raw: Any) -> Optional[float]:
        if raw is None:
            return None
        text = str(raw).strip().rstrip("sS")
        try:
            val = float(text)
            return val if val >= 0 else None
        except ValueError:
            return None

    @classmethod
    def _parse_google_error_details(cls, body: str) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "message": "",
            "status": "",
            "reason": "",
            "quota_ids": [],
            "quota_metrics": [],
            "quota_values": [],
            "retry_delay_sec": None,
            "zero_quota": False,
        }
        raw = (body or "").strip()
        if not raw:
            return info
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            info["message"] = re.sub(r"\s+", " ", raw)[:500]
            info["zero_quota"] = "limit: 0" in raw.lower()
            return info

        err = parsed.get("error") if isinstance(parsed, dict) else None
        if not isinstance(err, dict):
            info["message"] = re.sub(r"\s+", " ", raw)[:500]
            return info

        msg = re.sub(r"\s+", " ", str(err.get("message") or "")).strip()
        info["message"] = msg[:600]
        info["status"] = str(err.get("status") or "").strip()
        if "limit: 0" in msg.lower():
            info["zero_quota"] = True

        for detail in err.get("details") or []:
            if not isinstance(detail, dict):
                continue
            d_type = str(detail.get("@type") or "")
            if "QuotaFailure" in d_type or "violations" in detail:
                for v in detail.get("violations") or []:
                    if not isinstance(v, dict):
                        continue
                    qid = str(v.get("quotaId") or "").strip()
                    qmetric = str(v.get("quotaMetric") or "").strip()
                    qval = str(v.get("quotaValue") or "").strip()
                    if qid and qid not in info["quota_ids"]:
                        info["quota_ids"].append(qid)
                    if qmetric:
                        short_metric = qmetric.rsplit("/", 1)[-1]
                        if short_metric not in info["quota_metrics"]:
                            info["quota_metrics"].append(short_metric)
                    if qval and qval not in info["quota_values"]:
                        info["quota_values"].append(qval)
                    if qval == "0" or "freetier" in qid.lower():
                        info["zero_quota"] = True
            if "RetryInfo" in d_type or "retryDelay" in detail:
                sec = cls._parse_retry_delay_sec(detail.get("retryDelay"))
                if sec is not None:
                    info["retry_delay_sec"] = sec
            if "ErrorInfo" in d_type and detail.get("reason") and not info["reason"]:
                info["reason"] = str(detail.get("reason")).strip()
        return info

    def _format_http_error(self, code: Any, body: str, retry_after: Optional[str] = None) -> str:
        parsed = self._parse_google_error_details(body)
        retry_sec = parsed["retry_delay_sec"]
        if retry_sec is None and retry_after:
            retry_sec = self._parse_retry_delay_sec(retry_after)

        tags: List[str] = []
        if parsed["reason"]:
            tags.append(f"reason={parsed['reason']}")
        if parsed["quota_ids"]:
            tags.append(f"quota={','.join(parsed['quota_ids'])}")
        elif parsed["quota_metrics"]:
            tags.append(f"metric={','.join(parsed['quota_metrics'])}")
        if parsed["quota_values"]:
            tags.append(f"limit={','.join(parsed['quota_values'])}")
        if retry_sec is not None:
            tags.append(f"retry={retry_sec:.1f}s")

        tag_str = f" [{' | '.join(tags)}]" if tags else ""
        msg = parsed["message"] or re.sub(r"\s+", " ", (body or "").strip())[:500]

        if code == 429:
            if parsed["zero_quota"]:
                prefix = (
                    f"Gemini TTS HTTP 429 (model={self.model}, tier={self.api_tier}; "
                    f"zero/free-tier quota on this API key's Cloud project — enable billing on that project "
                    f"for this model or switch Google API Tier to Free in API Keys)"
                )
            elif self.api_tier == "paid":
                prefix = (
                    f"Gemini TTS HTTP 429 (model={self.model}, tier=paid; rate/quota exceeded — "
                    f"check RPM/RPD in AI Studio or switch to Free tier if key is unbilled)"
                )
            else:
                prefix = f"Gemini TTS HTTP 429 (model={self.model}, tier=free; free-tier quota exceeded)"
            return f"{prefix}{tag_str}: {msg}"

        return f"Gemini TTS HTTP {code} (model={self.model}){tag_str}: {msg}"

    async def synthesize(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
    ) -> Tuple[bytes, str]:
        model_id = _resolve_google_model_id(self.model)
        clean_text = prepare_tts_text(text, provider_name=self.provider_name, model_name=model_id)
        if not clean_text:
            return b"", ""
        if not self.api_key:
            raise RuntimeError("Google Gemini TTS requires your Google AI Studio API key (AIza...).")

        if _is_gemini_38_tts_model(model_id):
            model_id, payload = self._build_interactions_payload(
                clean_text,
                voice,
                emotion=emotion,
                stream=False,
            )
            url = f"{self.base_url}/interactions"
        else:
            model_id, payload = self._build_payload(clean_text, voice, emotion=emotion)
            url = f"{self.base_url}/models/{model_id}:generateContent"

        max_retries = 2
        resp: Optional[httpx.Response] = None
        async with httpx.AsyncClient(timeout=45.0) as client:
            for attempt in range(max_retries + 1):
                try:
                    resp = await client.post(
                        url,
                        headers={
                            "Content-Type": "application/json",
                            "x-goog-api-key": self.api_key,
                        },
                        json=payload,
                    )
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if attempt >= max_retries:
                        raise RuntimeError(f"Gemini TTS network error after {attempt + 1} attempts: {exc}") from exc
                    delay = round(1.5 * (2 ** attempt) + random.uniform(0.1, 0.4), 2)
                    telemetry.emit(
                        "TTS",
                        f"Google Gemini TTS transient error ({exc}); retrying in {delay}s ({attempt + 1}/{max_retries + 1})",
                        "WARN",
                    )
                    await asyncio.sleep(delay)
                    continue

                if resp.status_code in (429, 503) and attempt < max_retries:
                    raw_err = resp.text[:4000]
                    if resp.status_code == 429:
                        err_info = self._parse_google_error_details(raw_err)
                        explicit_retry = err_info["retry_delay_sec"] or self._parse_retry_delay_sec(
                            resp.headers.get("retry-after")
                        )
                        if err_info["zero_quota"] or (explicit_retry is not None and explicit_retry > 8.0):
                            break
                        delay = round(
                            max(1.0, min(6.0, explicit_retry))
                            if explicit_retry is not None
                            else 1.5 * (2 ** attempt) + random.uniform(0.1, 0.4),
                            2,
                        )
                    else:
                        delay = round(1.5 * (2 ** attempt) + random.uniform(0.1, 0.4), 2)
                    telemetry.emit(
                        "TTS",
                        f"Google Gemini TTS hit HTTP {resp.status_code}; retrying in {delay}s ({attempt + 1}/{max_retries + 1})",
                        "WARN",
                    )
                    await asyncio.sleep(delay)
                    continue
                break

        if resp is None or resp.status_code != 200:
            code = resp.status_code if resp is not None else "unknown"
            body = resp.text[:4000] if resp is not None else "no response"
            retry_after = resp.headers.get("retry-after") if resp is not None else None
            raise RuntimeError(self._format_http_error(code, body, retry_after=retry_after))

        data = resp.json()
        parts = _extract_interaction_audio_parts(data)
        if not parts:
            raise RuntimeError(f"Gemini TTS returned no audio payload: {str(data)[:200]}")

        sample_rate = parts[0][1]
        combined_pcm = b"".join(pcm for pcm, _ in parts)
        smoothed_pcm = smooth_pcm16_tail(combined_pcm, sample_rate=sample_rate, fade_ms=12.0, pad_ms=40.0)
        if not smoothed_pcm:
            raise RuntimeError(f"Gemini TTS returned empty aligned PCM audio for model '{self.model}'")
        return pcm16_to_wav_bytes(smoothed_pcm, sample_rate=sample_rate), "wav"

    async def synthesize_stream(
        self,
        text: str,
        voice: str,
        emotion: Optional[Any] = None,
    ) -> AsyncIterator[Tuple[bytes, str]]:
        """Streams WAV packet frames over SSE (Interactions for 3.8, streamGenerateContent for 2.5) on Paid tier."""
        model_id = _resolve_google_model_id(self.model)
        clean_text = prepare_tts_text(text, provider_name=self.provider_name, model_name=model_id)
        if not clean_text:
            return
        if not self.api_key:
            raise RuntimeError("Google Gemini TTS requires your Google AI Studio API key (AIza...).")

        if self.api_tier == "free":
            audio_bytes, ext = await self.synthesize(clean_text, voice, emotion=emotion)
            if audio_bytes:
                yield audio_bytes, ext
            return

        if _is_gemini_38_tts_model(model_id):
            model_id, payload = self._build_interactions_payload(
                clean_text,
                voice,
                emotion=emotion,
                stream=True,
            )
            url = f"{self.base_url}/interactions"
        else:
            model_id, payload = self._build_payload(clean_text, voice, emotion=emotion)
            url = f"{self.base_url}/models/{model_id}:streamGenerateContent?alt=sse"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }

        pcm_buf = bytearray()
        detected_rate = 24000
        emitted_any = False

        def drain_ready_packets(force_all: bool = False) -> List[bytes]:
            nonlocal emitted_any
            lead_threshold = max(4096, int(detected_rate * 2 * 0.40))
            lead_threshold -= lead_threshold % 2
            chunk_threshold = max(8192, int(detected_rate * 2 * 1.20))
            chunk_threshold -= chunk_threshold % 2

            packets: List[bytes] = []
            while True:
                thresh = chunk_threshold if emitted_any else lead_threshold
                avail = len(pcm_buf) - (len(pcm_buf) % 2)
                if force_all:
                    if avail <= 0:
                        if len(pcm_buf) == 1:
                            telemetry.emit("TTS", "Discarded 1 trailing unaligned PCM byte at end of stream", "DEBUG")
                            pcm_buf.clear()
                        break
                    take = min(avail, chunk_threshold) if avail > chunk_threshold * 1.5 else avail
                else:
                    if avail < thresh:
                        break
                    take = min(avail, chunk_threshold) if emitted_any else avail
                take -= take % 2
                if take <= 0:
                    break
                pcm_slice = bytes(pcm_buf[:take])
                del pcm_buf[:take]
                is_final_tail = force_all and (len(pcm_buf) < 2)
                if is_final_tail:
                    if len(pcm_buf) == 1:
                        telemetry.emit("TTS", "Discarded 1 trailing unaligned PCM byte at end of stream", "DEBUG")
                        pcm_buf.clear()
                    pcm_slice = smooth_pcm16_tail(pcm_slice, sample_rate=detected_rate, fade_ms=12.0, pad_ms=40.0)
                packets.append(pcm16_to_wav_bytes(pcm_slice, sample_rate=detected_rate))
                emitted_any = True
            return packets

        sse_error: Optional[str] = None
        fatal_error: Optional[str] = None
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=15.0)) as client:
            for attempt in range(2):
                pcm_buf.clear()
                sse_error = None
                fatal_error = None
                try:
                    async with client.stream("POST", url, headers=headers, json=payload) as resp:
                        if resp.status_code != 200:
                            body = (await resp.aread()).decode("utf-8", errors="replace")[:4000]
                            retry_after = resp.headers.get("retry-after")
                            if resp.status_code == 429:
                                err_info = self._parse_google_error_details(body)
                                explicit_retry = err_info["retry_delay_sec"] or self._parse_retry_delay_sec(retry_after)
                                can_retry_sse = (
                                    attempt == 0
                                    and not emitted_any
                                    and not err_info["zero_quota"]
                                    and (explicit_retry is None or explicit_retry <= 5.0)
                                )
                                if can_retry_sse:
                                    delay = round(
                                        max(1.0, min(5.0, explicit_retry))
                                        if explicit_retry is not None
                                        else 1.0 + random.uniform(0.1, 0.4),
                                        2,
                                    )
                                    telemetry.emit(
                                        "TTS",
                                        f"Google Gemini SSE hit HTTP 429; retrying once in {delay}s",
                                        "WARN",
                                    )
                                    await asyncio.sleep(delay)
                                    continue
                                fatal_error = self._format_http_error(429, body, retry_after=retry_after)
                                break

                            if resp.status_code in (400, 401, 403, 404):
                                fatal_error = self._format_http_error(resp.status_code, body, retry_after=retry_after)
                                break

                            if resp.status_code == 503 and attempt == 0 and not emitted_any:
                                delay = round(1.0 + random.uniform(0.1, 0.4), 2)
                                telemetry.emit(
                                    "TTS",
                                    f"Google Gemini SSE hit HTTP 503; retrying in {delay}s",
                                    "WARN",
                                )
                                await asyncio.sleep(delay)
                                continue

                            sse_error = self._format_http_error(resp.status_code, body, retry_after=retry_after)
                            break

                        data_lines: List[str] = []

                        def handle_event_text(raw_json: str) -> List[bytes]:
                            nonlocal detected_rate, sse_error
                            if not raw_json or raw_json == "[DONE]":
                                return []
                            try:
                                event_obj = json.loads(raw_json)
                            except json.JSONDecodeError:
                                return []
                            if isinstance(event_obj, dict) and (
                                event_obj.get("event_type") in ("error", "interaction.failed")
                                or isinstance(event_obj.get("error"), dict)
                            ):
                                sse_error = self._format_http_error("stream", raw_json)
                                return []
                            for pcm_bytes, rate in _extract_interaction_audio_parts(event_obj, streaming=True):
                                detected_rate = rate
                                pcm_buf.extend(pcm_bytes)
                            return drain_ready_packets(force_all=False)

                        async for line in resp.aiter_lines():
                            if line.startswith("data:"):
                                chunk_str = line[5:].lstrip()
                                if chunk_str == "[DONE]":
                                    continue
                                if data_lines:
                                    joined = "\n".join(data_lines).strip()
                                    try:
                                        json.loads(joined)
                                        data_lines.clear()
                                        for pkt in handle_event_text(joined):
                                            yield pkt, "wav"
                                    except json.JSONDecodeError:
                                        pass
                                data_lines.append(chunk_str)
                            elif line == "" and data_lines:
                                joined = "\n".join(data_lines).strip()
                                data_lines.clear()
                                for pkt in handle_event_text(joined):
                                    yield pkt, "wav"

                        if data_lines:
                            joined = "\n".join(data_lines).strip()
                            data_lines.clear()
                            for pkt in handle_event_text(joined):
                                yield pkt, "wav"

                        for pkt in drain_ready_packets(force_all=True):
                            yield pkt, "wav"
                        break

                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if not emitted_any and attempt == 0:
                        delay = round(1.0 + random.uniform(0.1, 0.4), 2)
                        telemetry.emit(
                            "TTS",
                            f"Google Gemini SSE transient error ({exc}); retrying in {delay}s",
                            "WARN",
                        )
                        await asyncio.sleep(delay)
                        continue
                    sse_error = f"Gemini TTS SSE network error: {exc}"
                    break

        if not emitted_any:
            if fatal_error:
                raise RuntimeError(fatal_error)
            if sse_error:
                telemetry.emit(
                    "TTS",
                    f"Google Gemini SSE failed before first audio chunk ({sse_error}); falling back to unary generateContent",
                    "WARN",
                )
            else:
                telemetry.emit(
                    "TTS",
                    "Google Gemini SSE completed with zero audio chunks; falling back to unary generateContent",
                    "WARN",
                )
            audio_bytes, ext = await self.synthesize(clean_text, voice, emotion=emotion)
            if audio_bytes:
                yield audio_bytes, ext
        elif sse_error or fatal_error:
            telemetry.emit(
                "TTS",
                f"Google Gemini SSE ended early after partial playback ({fatal_error or sse_error})",
                "WARN",
            )

    async def list_voices(self) -> List[TTSVoice]:
        return GEMINI_VOICES

    async def list_models(self) -> List[Dict[str, str]]:
        return GOOGLE_TTS_MODELS

    async def health_check(self, *, probe: bool = False) -> Dict[str, Any]:
        if not probe:
            return {
                "ok": bool(self.api_key),
                "mode": "passive",
                "service": self.service_type,
                "provider": self.provider_name,
                "model": self.model,
                "tier": self.api_tier,
                "error": None if self.api_key else "Missing Google API key",
            }
        if not self.api_key:
            return {
                "ok": False,
                "mode": "verified",
                "service": self.service_type,
                "provider": self.provider_name,
                "model": self.model,
                "tier": self.api_tier,
                "latencyMs": 0,
                "audioBytes": 0,
                "error": "Missing Google API key (add a 'google' key in API Keys Vault)",
            }
        started = time.perf_counter()
        total_bytes = 0
        try:
            async for chunk, _ext in self.synthesize_stream("Hi.", "Charon"):
                if chunk:
                    total_bytes += len(chunk)
            latency_ms = int(round((time.perf_counter() - started) * 1000))
            if total_bytes <= 0:
                return {
                    "ok": False,
                    "mode": "verified",
                    "service": self.service_type,
                    "provider": self.provider_name,
                    "model": self.model,
                    "tier": self.api_tier,
                    "latencyMs": latency_ms,
                    "audioBytes": 0,
                    "error": f"Google Gemini TTS returned empty audio for model '{self.model}'",
                }
            return {
                "ok": True,
                "mode": "verified",
                "service": self.service_type,
                "provider": self.provider_name,
                "model": self.model,
                "tier": self.api_tier,
                "latencyMs": latency_ms,
                "audioBytes": total_bytes,
                "error": None,
            }
        except Exception as exc:
            latency_ms = int(round((time.perf_counter() - started) * 1000))
            return {
                "ok": False,
                "mode": "verified",
                "service": self.service_type,
                "provider": self.provider_name,
                "model": self.model,
                "tier": self.api_tier,
                "latencyMs": latency_ms,
                "audioBytes": total_bytes,
                "error": str(exc),
            }

