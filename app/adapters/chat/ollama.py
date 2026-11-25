import json
from typing import Any, AsyncIterator, Dict, List
import httpx

from app.adapters.chat.base import BaseChatAdapter, CanonicalRequest, StreamEvent
from app.adapters.registry import register_adapter


@register_adapter("chat", "ollama")
class OllamaAdapter(BaseChatAdapter):
    """Translates CanonicalRequest into native Ollama /api/chat requests."""

    provider_name = "ollama"
    display_name = "Ollama (Local)"
    requires_api_key = False

    @classmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "OllamaAdapter":
        base = getattr(cfg, "llm_base_url", "") or "http://host.docker.internal:11434"
        return cls(base_url=base, api_key="", model=getattr(cfg, "llm_model", ""))

    def _native_base(self) -> str:
        base = self.base_url.rstrip("/")
        return base[:-3] if base.endswith("/v1") else base

    def _translate_request(self, req: CanonicalRequest) -> Dict[str, Any]:
        messages = []
        for msg in req.messages:
            entry: Dict[str, Any] = {"role": msg.role, "content": msg.content}
            if msg.tool_calls:
                entry["tool_calls"] = msg.tool_calls
            messages.append(entry)

        payload: Dict[str, Any] = {
            "model": req.model,
            "messages": messages,
            "stream": True,
            "options": {
                "temperature": req.temperature,
                "num_predict": req.max_tokens,
            },
        }
        if req.tools:
            payload["tools"] = req.tools
        return payload

    async def stream_chat(self, req: CanonicalRequest) -> AsyncIterator[StreamEvent]:
        url = f"{self._native_base()}/api/chat"
        payload = self._translate_request(req)

        async with httpx.AsyncClient(timeout=90.0) as client:
            async with client.stream("POST", url, json=payload) as resp:
                if resp.status_code != 200:
                    err_body = (await resp.aread()).decode("utf-8", errors="ignore")
                    raise RuntimeError(f"Ollama API error {resp.status_code}: {err_body[:300]}")

                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    msg = data.get("message") or {}

                    if msg.get("content"):
                        yield StreamEvent(type="text", text=msg["content"])

                    for idx, tc in enumerate(msg.get("tool_calls") or []):
                        fn = tc.get("function") or {}
                        args = fn.get("arguments") or {}
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except json.JSONDecodeError:
                                args = {}
                        yield StreamEvent(
                            type="tool_call",
                            tool_name=fn.get("name", ""),
                            tool_args=args,
                            tool_call_id=f"ollama_call_{idx}",
                        )

                    if data.get("done"):
                        break

        yield StreamEvent(type="done")

    async def list_models(self) -> List[str]:
        url = f"{self._native_base()}/api/tags"
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
            return sorted(m["name"] for m in data.get("models", []) if "name" in m)
