import re
from typing import List, Tuple

_IGNORABLE_OVERLAP_FILLERS = {
    "yeah", "yea", "yep", "yup", "nah", "nope", "no", "yes",
    "ok", "okay", "k", "alright", "aight", "sure", "fine",
    "haha", "hahaha", "hahahaha", "lol", "lmao", "rofl", "heh", "hehe",
    "nice", "cool", "sick", "neat", "wild", "crazy", "fair", "true", "right", "word",
    "oh", "ooh", "ah", "ahh", "uh", "um", "hmm", "hm", "huh", "wow", "whoa", "woah",
    "uh huh", "mm hmm", "mhm", "mm", "bro", "bruh", "dude", "man", "damn", "dang",
    "wait", "hold on", "what", "nice one", "oh nice", "oh okay", "yeah okay",
    "fair enough", "all good", "no worries", "my bad", "oh really", "really",
    "i see", "gotcha", "got it", "makes sense", "for sure", "of course",
}

TRAILING_ADDRESS_RE = re.compile(
    r"(?:,\s*(?:hey\s+|hej\s+)?(?:res|rez|ress|resonance|rezonans|residents)|(?:\s+(?:hey|hej))?\s+(?:resonance|rezonans))[.!?\s]*$",
    re.IGNORECASE,
)


def normalize_phrase(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def is_ignorable_overlap_filler(text: str) -> bool:
    norm = normalize_phrase(text)
    if not norm:
        return True
    if norm in _IGNORABLE_OVERLAP_FILLERS:
        return True
    words = norm.split()
    if all(re.fullmatch(r"(?:ha|he|hi|ho|lo|lm|a|o|u|m|h)+", w) for w in words):
        return True
    if len(words) <= 2 and all(w in _IGNORABLE_OVERLAP_FILLERS for w in words):
        return True
    return False


def expand_variants(phrases: List[str]) -> List[str]:
    candidates = set()
    for p in phrases:
        np_str = normalize_phrase(p)
        if not np_str:
            continue
        candidates.add(np_str)

        variants = {np_str}
        if np_str.startswith("hey "):
            variants.add("hej " + np_str[4:])
            variants.add("hi " + np_str[4:])

        for v in list(variants):
            if v.endswith(" res"):
                prefix = v[:-4]
                variants.update({f"{prefix} rez", f"{prefix} ress", f"{prefix} rest"})
            if v.endswith(" resonance"):
                prefix = v[:-10]
                variants.update({f"{prefix} rezonans", f"{prefix} residents", f"{prefix} resonants"})
            if " res " in f" {v} ":
                variants.add(v.replace("res", "rez"))

        candidates.update(variants)
    return sorted(candidates, key=len, reverse=True)


def match_wake_phrase(transcript: str, configured_phrases: List[str]) -> Tuple[bool, str]:
    """Returns (matched, stripped_prompt)."""
    text = transcript.strip()
    if not text:
        return False, ""

    sorted_phrases = expand_variants(configured_phrases)
    matched_leading = False

    while True:
        norm_text = normalize_phrase(text)
        if not norm_text:
            break
        hit = False
        for phrase in sorted_phrases:
            if norm_text == phrase:
                matched_leading = True
                text = ""
                hit = True
                break
            if norm_text.startswith(phrase + " "):
                matched_leading = True
                word_count = len(phrase.split())
                orig_words = text.split()
                text = " ".join(orig_words[word_count:]).lstrip(" ,.!?:;-")
                hit = True
                break
        if not hit:
            break

    if matched_leading:
        return True, text.strip()

    if TRAILING_ADDRESS_RE.search(text):
        cleaned = TRAILING_ADDRESS_RE.sub("", text).strip(" ,.!?:;-")
        if normalize_phrase(cleaned) in {"", "res", "rez", "ress", "resonance", "rezonans", "residents"}:
            return False, text
        return True, text

    return False, text


def match_sleep_phrase(transcript: str, configured_phrases: List[str]) -> bool:
    """Returns True if the user uttered a sleep/dismissal phrase."""
    norm_text = normalize_phrase(transcript)
    if not norm_text:
        return False

    for phrase in expand_variants(configured_phrases):
        if re.search(rf"\b{re.escape(phrase)}\b", norm_text):
            return True
    return False
