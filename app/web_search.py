import asyncio
import re
from typing import List
import httpx

from app.config import config_store


async def _search_openai_web(query: str, api_key: str) -> str:
    """Runs live web search via api.openai.com (already whitelisted in firewall)."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": "gpt-4o-mini-search-preview",
                "web_search_options": {},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Return concise, accurate factual search findings with exact numbers and details. "
                            "Do not include URLs, markdown links, or conversational filler."
                        ),
                    },
                    {"role": "user", "content": query},
                ],
                "max_tokens": 220,
            },
        )
    if resp.status_code != 200:
        raise RuntimeError(f"OpenAI Web Search HTTP {resp.status_code}: {resp.text[:200]}")

    data = resp.json()
    return (data["choices"][0]["message"].get("content") or "").strip()


def _search_ddg_and_wiki_sync(query: str, max_results: int = 4) -> str:
    results: List[str] = []

    try:
        from ddgs import DDGS

        with DDGS(timeout=8) as ddgs:
            raw = ddgs.text(
                query,
                max_results=max_results,
                backend="duckduckgo,brave,wikipedia",
            )
            for idx, item in enumerate(raw, start=1):
                title = (item.get("title") or "").strip()
                body = (item.get("body") or "").strip()
                if title or body:
                    results.append(f"{idx}. {title}: {body}")
    except Exception:
        pass

    if results:
        return "\n".join(results)

    # Direct Wikipedia API fallback
    try:
        resp = httpx.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": max_results,
                "format": "json",
            },
            headers={"User-Agent": "ResonanceAgent/1.0"},
            timeout=8.0,
        )
        if resp.status_code == 200:
            hits = resp.json().get("query", {}).get("search", [])
            for idx, h in enumerate(hits, start=1):
                title = h.get("title", "")
                snippet = re.sub(r"<[^>]+>", "", h.get("snippet", "")).strip()
                if title or snippet:
                    results.append(f"{idx}. {title}: {snippet}")
    except Exception:
        pass

    return "\n".join(results)


async def run_web_search(query: str, max_results: int = 4) -> str:
    q = query.strip()
    if not q:
        return "Empty search query."

    cfg = config_store.get()
    if cfg.openai_api_key:
        try:
            answer = await _search_openai_web(q, cfg.openai_api_key)
            if answer:
                return answer
        except Exception:
            pass

    fallback = await asyncio.to_thread(_search_ddg_and_wiki_sync, q, max_results)
    return fallback or "No live search results returned; answer from your own knowledge if possible."