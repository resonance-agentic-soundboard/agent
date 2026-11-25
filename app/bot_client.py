import base64
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.config import config_store
from app.telemetry import telemetry


class BotBridgeClient:
    """Centralized HTTP bridge for all Agent -> Bot Gateway (:8443) interactions."""

    def base_url(self) -> str:
        return (config_store.get().bot_base_url or "").rstrip("/")

    def headers(self, include_json: bool = True) -> Dict[str, str]:
        cfg = config_store.get()
        hdrs: Dict[str, str] = {}
        if include_json:
            hdrs["Content-Type"] = "application/json"
        if cfg.bot_api_key and cfg.bot_api_key.strip():
            hdrs["X-API-Key"] = cfg.bot_api_key.strip()
        return hdrs

    async def get_health(self, timeout: float = 4.0) -> Dict[str, Any]:
        base = self.base_url()
        if not base:
            return {"ok": False, "error": "Bot base URL not configured"}
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(
                    f"{base}/api/health",
                    headers=self.headers(include_json=False),
                )
                if resp.status_code == 200:
                    return {"ok": True, **resp.json()}
                return {"ok": False, "status_code": resp.status_code}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def is_in_vc(self, timeout: float = 3.0) -> bool:
        health = await self.get_health(timeout=timeout)
        return bool(health.get("ok") and health.get("botReady") and health.get("vcConnected"))

    async def is_vc_connected(self, timeout: float = 3.0) -> bool:
        health = await self.get_health(timeout=timeout)
        return bool(health.get("ok") and health.get("vcConnected"))

    async def is_tts_speaking(
        self,
        client: Optional[httpx.AsyncClient] = None,
        timeout: float = 2.0,
    ) -> Optional[bool]:
        base = self.base_url()
        if not base:
            return None
        try:
            if client is not None:
                resp = await client.get(
                    f"{base}/api/health",
                    headers=self.headers(include_json=False),
                )
            else:
                async with httpx.AsyncClient(timeout=timeout) as temp_client:
                    resp = await temp_client.get(
                        f"{base}/api/health",
                        headers=self.headers(include_json=False),
                    )
            if resp.status_code == 200:
                return bool(resp.json().get("ttsSpeaking", False))
        except Exception:
            return None
        return None

    async def reset_voice_listener(self, timeout: float = 3.0) -> Tuple[bool, int]:
        base = self.base_url()
        if not base:
            return False, 0
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{base}/api/voice/reset-listener",
                    headers=self.headers(include_json=False),
                )
                return resp.status_code == 200, resp.status_code
        except Exception:
            return False, 0

    async def fetch_manifest(self, timeout: float = 5.0) -> List[Dict[str, Any]]:
        base = self.base_url()
        if not base:
            return []
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(
                    f"{base}/api/manifest",
                    headers=self.headers(include_json=True),
                )
                if resp.status_code == 200:
                    sounds = resp.json().get("sounds", [])
                    telemetry.emit("SFX", f"Loaded soundboard catalog ({len(sounds)} sounds)", "DEBUG")
                    return sounds
                telemetry.emit("SFX", f"Soundboard catalog fetch returned HTTP {resp.status_code}", "WARN")
        except Exception as exc:
            telemetry.emit("SFX", f"Soundboard catalog fetch failed: {exc}", "WARN")
        return []

    async def list_members(
        self,
        guild_id: Optional[str] = None,
        timeout: float = 4.0,
    ) -> Dict[str, Any]:
        base = self.base_url()
        if not base:
            return {"ok": False, "members": [], "error": "Bot base URL not configured"}
        params: Dict[str, str] = {}
        if guild_id and str(guild_id).strip():
            params["guild_id"] = str(guild_id).strip()
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(
                    f"{base}/api/members",
                    headers=self.headers(include_json=False),
                    params=params or None,
                )
                if resp.status_code == 200:
                    body = resp.json()
                    return {"ok": True, **body}
                return {"ok": False, "members": [], "status_code": resp.status_code}
        except Exception as exc:
            return {"ok": False, "members": [], "error": str(exc)}

    async def play_sound(
        self,
        sound_id: str,
        stack_mode: bool = True,
        timeout: float = 5.0,
    ) -> Dict[str, Any]:
        base = self.base_url()
        if not base:
            return {"status_code": 0, "error": "Bot base URL not configured"}
        telemetry.emit("SFX", f"Requested SFX '{sound_id}'", "INFO", {"soundId": sound_id})
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{base}/api/play",
                    headers=self.headers(include_json=True),
                    json={"soundId": sound_id, "stackMode": stack_mode},
                )
                body = resp.json()
                level = "INFO" if resp.status_code == 200 else "WARN"
                telemetry.emit("SFX", f"SFX '{sound_id}' -> HTTP {resp.status_code}", level, body)
                return {"status_code": resp.status_code, "body": body}
        except Exception as exc:
            telemetry.emit("SFX", f"SFX '{sound_id}' failed: {exc}", "ERROR")
            return {"status_code": 0, "error": str(exc)}

    async def stream_tts_chunk(
        self,
        audio_bytes: bytes,
        ext: str,
        volume: float,
        timeout: float = 10.0,
    ) -> Tuple[bool, str]:
        if not audio_bytes:
            return False, "Empty audio"
        base = self.base_url()
        if not base:
            return False, "Bot base URL not configured"
        b64 = base64.b64encode(audio_bytes).decode("ascii")
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{base}/api/tts/stream",
                    headers=self.headers(include_json=True),
                    json={"audioData": f"data:audio/{ext};base64,{b64}", "volume": volume},
                )
                if resp.status_code == 200:
                    telemetry.emit(
                        "TTS",
                        f"Dispatched {len(audio_bytes)}B ({ext}) audio chunk to VC output",
                        "INFO",
                        resp.json(),
                    )
                    return True, "ok"
                detail = resp.json().get("detail", f"HTTP {resp.status_code}")
                telemetry.emit("TTS", f"VC audio output rejected chunk: {detail}", "WARN")
                return False, detail
        except Exception as exc:
            telemetry.emit("TTS", f"VC audio output error: {exc}", "ERROR")
            return False, str(exc)

    async def interrupt_tts(self, timeout: float = 3.0) -> bool:
        base = self.base_url()
        if not base:
            return False
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{base}/api/tts/interrupt",
                    headers=self.headers(include_json=True),
                )
                return resp.status_code == 200
        except Exception:
            return False

    async def post_notify(
        self,
        payload: Dict[str, Any],
        client: Optional[httpx.AsyncClient] = None,
        timeout: float = 6.0,
    ) -> Optional[httpx.Response]:
        base = self.base_url()
        if not base:
            return None
        headers = self.headers(include_json=True)
        if client is not None:
            return await client.post(f"{base}/api/notify", headers=headers, json=payload)
        async with httpx.AsyncClient(timeout=timeout) as temp_client:
            return await temp_client.post(f"{base}/api/notify", headers=headers, json=payload)

    async def sync_bot_identity(
        self,
        *,
        profile_id: str,
        profile_name: str,
        nickname: str = "",
        avatar_data: Optional[str] = None,
        avatar_url: Optional[str] = None,
        reset_avatar: bool = False,
        timeout: float = 12.0,
    ) -> Dict[str, Any]:
        base = self.base_url()
        if not base:
            return {"ok": False, "status": "bot_unconfigured", "error": "Bot base URL not configured"}

        payload: Dict[str, Any] = {
            "profileId": profile_id,
            "profileName": profile_name,
            "nickname": (nickname or "").strip()[:32],
            "avatarData": avatar_data,
            "avatarUrl": (avatar_url or "").strip() if not avatar_data else None,
            "resetAvatar": bool(reset_avatar),
        }
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{base}/api/bot/identity",
                    headers=self.headers(include_json=True),
                    json=payload,
                )
            if resp.status_code == 200:
                body = resp.json()
                return {"ok": bool(body.get("synced", True)), **body}
            detail = ""
            try:
                detail = str(resp.json().get("detail") or "")
            except Exception:
                detail = resp.text[:120]
            return {
                "ok": False,
                "status": "bot_error",
                "status_code": resp.status_code,
                "error": detail or f"HTTP {resp.status_code}",
            }
        except Exception as exc:
            return {"ok": False, "status": "bot_offline", "error": str(exc)}


bot_client = BotBridgeClient()
