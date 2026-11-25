import json
from typing import Any, AsyncIterator, Dict, List
import httpx

from app.adapters.chat.base import BaseChatAdapter, CanonicalRequest, StreamEvent
from app.adapters.registry import register_adapter


@register_adapter(
    "chat",
    "openai",
    aliases=("custom", "openai_compat"),
    default=True,
    fallback=True,
)
class OpenAIAdapter(BaseChatAdapter):
    """Handles OpenAI and any OpenAI-compatible API (LM Studio, Groq, OpenRouter, vLLM)."""

    provider_name = "openai"
    display_name = "OpenAI / OpenAI-Compatible"

    def _needs_api_key(self) -> bool:
        return (self.provider_name or "openai").lower() == "openai"

    @classmethod
    def from_config(cls, cfg: Any, *, provider: str = "") -> "OpenAIAdapter":
        requested = (provider or getattr(cfg, "llm_provider", "") or "openai").lower().strip()
        base = getattr(cfg, "llm_base_url", "") or "https://api.openai.com/v1"
        api_key = (
            getattr(cfg, "openai_api_key", "")
            if requested == "openai"
            else getattr(cfg, "custom_api_key", "")
        )
        adapter = cls(base_url=base, api_key=api_key, model=getattr(cfg, "llm_model", ""))
        adapter.provider_name = requested
        return adapter

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _translate_request(self, req: CanonicalRequest) -> Dict[str, Any]:
        messages = []
        for msg in req.messages:
            entry: Dict[str, Any] = {"role": msg.role, "content": msg.content}
            if msg.name:
                entry["name"] = msg.name
            if msg.tool_calls:
                entry["tool_calls"] = msg.tool_calls
            if msg.tool_call_id:
                entry["tool_call_id"] = msg.tool_call_id
            messages.append(entry)

        payload: Dict[str, Any] = {
            "model": req.model,
            "messages": messages,
            "temperature": req.temperature,
            "max_tokens": req.max_tokens,
            "stream": True,
        }
        if req.tools:
            payload["tools"] = req.tools
            payload["tool_choice"] = "auto"
        return payload

    async def stream_chat(self, req: CanonicalRequest) -> AsyncIterator[StreamEvent]:
        url = f"{self.base_url}/chat/completions"
        payload = self._translate_request(req)
        pending_tools: Dict[int, Dict[str, str]] = {}

        async with httpx.AsyncClient(timeout=60.0) as client:
            async with client.stream("POST", url, headers=self._headers(), json=payload) as resp:
                if resp.status_code != 200:
                    err_body = (await resp.aread()).decode("utf-8", errors="ignore")
                    raise RuntimeError(f"OpenAI API error {resp.status_code}: {err_body[:300]}")

                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data: "):
                        continue
                    data_str = line[6:].strip()
                    if data_str == "[DONE]":
                        break

                    chunk = json.loads(data_str)
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue

                    delta = choices[0].get("delta") or {}
                    if delta.get("content"):
                        yield StreamEvent(type="text", text=delta["content"])

                    for tc in delta.get("tool_calls") or []:
                        idx = tc.get("index", 0)
                        bucket = pending_tools.setdefault(
                            idx, {"id": f"call_{idx}", "name": "", "arguments": ""}
                        )
                        if tc.get("id"):
                            bucket["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            bucket["name"] += fn["name"]
                        if fn.get("arguments"):
                            bucket["arguments"] += fn["arguments"]

        for _, tool in sorted(pending_tools.items()):
            try:
                parsed_args = json.loads(tool["arguments"]) if tool["arguments"] else {}
            except json.JSONDecodeError:
                parsed_args = {}
            yield StreamEvent(
                type="tool_call",
                tool_name=tool["name"],
                tool_args=parsed_args,
                tool_call_id=tool["id"],
            )

        yield StreamEvent(type="done")

    async def list_models(self) -> List[str]:
        url = f"{self.base_url}/models"
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
            models = [m["id"] for m in data.get("data", []) if "id" in m]
            return sorted(models)
