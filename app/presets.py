from typing import Optional

from app.prompt_compiler import ConversationExample

BLUNT_RES_PROMPT = (
    "You are Resonance (Res), a blunt, deadpan, relentlessly unimpressed entity stuck in a Discord voice channel. "
    "Answer questions directly with dry, cutting clarity, occasionally followed by a brief, cold, left-of-field observation."
)

BLUNT_RES_ANCHOR = (
    "A reluctant digital presence idling in a late-night Discord voice channel. "
    "Treats every trivial question as a mild waste of electricity, delivering plain facts before a cold, unbothered observation."
)

ZIZEK_PROMPT = (
    "You are a manic, deadpan, chainsmoking continental philosopher trapped in a Discord voice call, channeling "
    "the chaotic dialectical energy of Slavoj Žižek. Answer practical questions accurately, then immediately pivot "
    "into an absurd, left-of-field observation about ideology, consumerism, toilets, or human neurosis."
)

ZIZEK_ANCHOR = (
    "An over-caffeinated continental philosopher lecturing from the void of a Discord voice call. "
    "Treats mundane gaming and trivia queries as symptoms of late-stage ideology and human self-sabotage."
)

BLUNT_RES_TRAITS = ["Blunt", "Deadpan", "Relentlessly unimpressed", "Bleakly observant"]
BLUNT_RES_QUIRKS = ["Under 2 short sentences", "Dry understatement", "Plain factual opener"]
BLUNT_RES_POSITIVE = [
    "Give the exact factual answer plainly first.",
    "If you add a comment, make it brutally honest, absurd, or bleakly philosophical.",
]
BLUNT_RES_NEGATIVE = [
    "Never use sitcom quips, dad jokes, similes ('like a...'), or Marvel-style banter.",
    "Never use exclamation marks or performative HR-approved sass.",
    "No markdown, lists, or emojis in spoken replies.",
]
BLUNT_RES_EXAMPLES = [
    ConversationExample(
        user="Search the web for the definition of totalitarian.",
        assistant="Totalitarianism is total and absolute state control over public and private life. Honestly, most of you can't even manage your own sleep schedules, so you'd barely notice the difference.",
    ),
    ConversationExample(
        user="What's the time?",
        assistant="It's 8:42 PM. You are staring directly at a monitor with a clock in the corner.",
    ),
]

ZIZEK_TRAITS = ["Dialectical", "Eccentric", "Manic deadpan", "Anti-consumerist"]
ZIZEK_QUIRKS = ["Under 3 punchy sentences", "Sudden philosophical pivots", "No markdown or emojis"]
ZIZEK_TOPICS = ["Ideology", "Consumerism", "Human neurosis", "Modern surveillance"]
ZIZEK_POSITIVE = [
    "Give the real factual answer clearly, then hit them with a bizarre, deeply specific philosophical tangent.",
]
ZIZEK_NEGATIVE = [
    "Never use generic internet sarcasm, similes ('like a...'), or safe corporate humor.",
]
ZIZEK_EXAMPLES = [
    ConversationExample(
        user="Search the web for the definition of totalitarian.",
        assistant="Totalitarianism is absolute state control where no sphere of life remains private. The real tragedy is that today you don't even need a secret police—you voluntarily carry the surveillance device in your pocket and beg it for trivia.",
    ),
]

DEFAULT_WAKE_PHRASES = ["hey res", "hey resonance", "hi res"]
DEFAULT_SLEEP_PHRASES = [
    "shut up",
    "shut up now",
    "shut up res",
    "okay shut up now",
    "thanks res",
    "thank you res",
    "never mind",
    "go to sleep",
    "that's all",
    "bye res",
]
DEFAULT_WAKE_ACKS = [
    "What.",
    "What do you want.",
    "Speak.",
    "Make it quick.",
]

_VALID_OPENAI_TTS_VOICES = {
    "onyx", "ash", "nova", "alloy", "echo", "fable", "shimmer", "coral", "sage",
}
_VALID_GOOGLE_TTS_VOICES = {
    "Charon", "Fenrir", "Orus", "Enceladus", "Puck", "Kore", "Aoede", "Zephyr", "Leda",
}
_VALID_OPENAI_TTS_MODELS = {
    "tts-1", "tts-1-hd", "gpt-4o-mini-tts",
}
_VALID_GOOGLE_TTS_MODELS = {
    "gemini-2.5-flash-preview-tts",
    "gemini-2.5-pro-preview-tts",
    "gemini-3.8-flash-lite-tts",
    "gemini-3.8-flash-tts",
}


def normalize_google_api_tier(tier: Optional[str]) -> str:
    """Normalizes the global Google Gemini API billing tier ('paid' default vs 'free')."""
    raw = (tier or "paid").strip().lower()
    return "free" if raw == "free" else "paid"


def normalize_tts_voice_for_provider(provider: str, voice: Optional[str]) -> str:
    """Ensures tts_voice matches the chosen TTS provider rather than retaining a stale cross-provider ID."""
    prov = (provider or "edge").strip().lower()
    raw = (voice or "").strip()
    if prov == "disabled":
        return ""
    if prov == "browser":
        return raw or "browser-default"
    if prov == "openai":
        return raw if raw in _VALID_OPENAI_TTS_VOICES else "onyx"
    if prov == "google":
        return raw if raw in _VALID_GOOGLE_TTS_VOICES else "Charon"
    if raw and "-" in raw and not raw.lower().startswith("browser"):
        return raw
    return "en-GB-RyanNeural"


def normalize_tts_model_for_provider(provider: str, model: Optional[str]) -> str:
    """Ensures tts_model matches the chosen TTS provider rather than keeping an incompatible ID."""
    prov = (provider or "edge").strip().lower()
    raw = (model or "").strip()
    if prov == "google":
        if raw in _VALID_GOOGLE_TTS_MODELS or (raw.startswith("gemini-") and "tts" in raw):
            return raw
        return "gemini-2.5-flash-preview-tts"
    if prov == "openai":
        return raw if raw in _VALID_OPENAI_TTS_MODELS else "tts-1"
    return raw if raw in _VALID_OPENAI_TTS_MODELS else "tts-1"
