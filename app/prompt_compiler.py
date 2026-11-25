from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Sequence, Union
from pydantic import BaseModel, Field


class ConversationExample(BaseModel):
    user: str
    assistant: str


class DiscordUserContext(BaseModel):
    """Typed schema for long-term Discord user memory & relationship recall."""

    user_id: str
    display_name: str = ""
    nickname: str = ""
    relationship_summary: str = ""
    long_term_facts: List[str] = Field(default_factory=list)
    preferences: List[str] = Field(default_factory=list)
    recurring_topics: List[str] = Field(default_factory=list)
    custom_notes: str = ""


class BaseUserContextProvider(ABC):
    """Pluggable interface for long-term Discord user memory & relationship context."""

    @abstractmethod
    def get_user_context(
        self,
        user_id: str,
        *,
        display_name: str = "",
        guild_id: Optional[str] = None,
    ) -> Optional[DiscordUserContext]:
        return None


class NullUserContextProvider(BaseUserContextProvider):
    """Default no-op provider until persistent Discord user profiles are enabled."""

    def get_user_context(
        self,
        user_id: str,
        *,
        display_name: str = "",
        guild_id: Optional[str] = None,
    ) -> Optional[DiscordUserContext]:
        return None


def _clean_items(items: Optional[Sequence[Any]]) -> List[str]:
    out: List[str] = []
    seen = set()
    for raw in items or []:
        text = str(raw or "").strip()
        if not text:
            continue
        key = text.lower()
        if key not in seen:
            seen.add(key)
            out.append(text)
    return out


def _get_field(source: Union[Dict[str, Any], Any], name: str, default: Any = None) -> Any:
    if isinstance(source, dict):
        return source.get(name, default)
    return getattr(source, name, default)


def _format_user_context_block(ctx: Optional[DiscordUserContext]) -> str:
    if ctx is None:
        return ""
    lines: List[str] = []
    header = ctx.display_name or ctx.nickname or ctx.user_id
    if header:
        lines.append(f"- Speaker: {header}")
    if ctx.relationship_summary.strip():
        lines.append(f"- Relationship: {ctx.relationship_summary.strip()}")
    for fact in _clean_items(ctx.long_term_facts):
        lines.append(f"- Fact: {fact}")
    for pref in _clean_items(ctx.preferences):
        lines.append(f"- Preference: {pref}")
    topics = _clean_items(ctx.recurring_topics)
    if topics:
        lines.append(f"- Recurring topics: {', '.join(topics)}")
    if ctx.custom_notes.strip():
        lines.append(f"- Notes: {ctx.custom_notes.strip()}")
    if len(lines) <= 1 and not ctx.relationship_summary.strip() and not ctx.custom_notes.strip():
        return ""
    return "USER CONTEXT (LONG-TERM MEMORY):\n" + "\n".join(lines)


def compile_system_prompt(
    persona: Union[Dict[str, Any], Any],
    *,
    user_context: Optional[DiscordUserContext] = None,
    runtime_notes: Optional[Sequence[str]] = None,
) -> str:
    """Stitches core persona prose, character anchor, structured traits/rules/examples, user context, and runtime notes."""
    sections: List[str] = []

    core_prompt = str(_get_field(persona, "system_prompt", "") or "").strip()
    if core_prompt:
        sections.append(core_prompt)

    anchor = str(_get_field(persona, "anchor_description", "") or "").strip()
    if anchor:
        sections.append(f"CHARACTER ANCHOR:\n{anchor}")

    traits = _clean_items(_get_field(persona, "personality_traits", []))
    if traits:
        sections.append("PERSONALITY TRAITS:\n" + "\n".join(f"- {t}" for t in traits))

    quirks = _clean_items(_get_field(persona, "speech_quirks", []))
    if quirks:
        sections.append("SPEECH & DELIVERY NUANCES:\n" + "\n".join(f"- {q}" for q in quirks))

    topics = _clean_items(_get_field(persona, "knowledge_focus", []))
    if topics:
        sections.append("TOPICAL LEANINGS:\n" + "\n".join(f"- {t}" for t in topics))

    pos_rules = _clean_items(_get_field(persona, "positive_prompts", []))
    if pos_rules:
        sections.append("POSITIVE DIRECTIVES (ALWAYS):\n" + "\n".join(f"- {r}" for r in pos_rules))

    neg_rules = _clean_items(_get_field(persona, "negative_prompts", []))
    if neg_rules:
        sections.append("NEGATIVE DIRECTIVES (NEVER):\n" + "\n".join(f"- {r}" for r in neg_rules))

    raw_examples = _get_field(persona, "conversation_examples", []) or []
    example_blocks: List[str] = []
    for ex in raw_examples:
        if isinstance(ex, ConversationExample):
            u, a = ex.user.strip(), ex.assistant.strip()
        elif isinstance(ex, dict):
            u = str(ex.get("user", "")).strip()
            a = str(ex.get("assistant", "")).strip()
        else:
            continue
        if u and a:
            example_blocks.append(f"User: {u}\nAssistant: {a}")
    if example_blocks:
        sections.append("CONVERSATION EXAMPLES:\n" + "\n\n".join(example_blocks))

    user_block = _format_user_context_block(user_context)
    if user_block:
        sections.append(user_block)

    cleaned_notes = [str(n).strip() for n in (runtime_notes or []) if str(n or "").strip()]
    if cleaned_notes:
        sections.append("\n".join(cleaned_notes))

    return "\n\n".join(sections).strip()


user_context_provider: BaseUserContextProvider = NullUserContextProvider()