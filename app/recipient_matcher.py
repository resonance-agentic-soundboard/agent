import difflib
import re
import unicodedata
from typing import Any, Dict, List, Set, Tuple

GRATIFICATION_TOOL_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "queue_gratification",
        "description": (
            "Silently queue a DELAYED spoken message/greeting for another Discord user so Resonance delivers it out loud "
            "the NEXT TIME they join a voice channel (equivalent to /gratification). Use this when the user asks to leave "
            "a message for later or for when someone joins VC next — NOT for speaking immediately right now to someone already "
            "in VC (use send_vc_announcement for immediate live speech in the active voice channel). "
            "Only call this once you know BOTH who the recipient is AND what the message says; if either is missing, "
            "ask the user briefly first. Each sender can hold one pending message per recipient (calling again for "
            "the same recipient overwrites your previous pending message for them)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "target_name": {
                    "type": "string",
                    "description": "Spoken name, nickname, display name, or Discord username of the recipient.",
                },
                "message": {
                    "type": "string",
                    "description": "The message to deliver to them when they next join VC (max 400 characters).",
                },
            },
            "required": ["target_name", "message"],
        },
    },
}

VC_ANNOUNCEMENT_TOOL_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "send_vc_announcement",
        "description": (
            "Speak an immediate message out loud RIGHT NOW in Resonance's active Discord voice channel to someone "
            "currently sitting in VC (e.g. 'tell alex I'll be in in 5 mins' or 'tell sam in VC that they can talk to you'). "
            "Checks whether the recipient is currently in Resonance's voice channel, waits briefly for a pause in VC chatter, "
            "and speaks the message in your character voice. Use this instead of queue_gratification whenever the sender "
            "wants the message delivered now to someone already in VC."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "target_name": {
                    "type": "string",
                    "description": "Name, nickname, @mention, display name, or username of the person currently in VC.",
                },
                "message": {
                    "type": "string",
                    "description": "The exact message to speak out loud to them in VC right now (max 400 characters).",
                },
            },
            "required": ["target_name", "message"],
        },
    },
}

_LEET_MAP_I = str.maketrans({
    "0": "o",
    "1": "i",
    "3": "e",
    "4": "a",
    "5": "s",
    "6": "g",
    "7": "t",
    "8": "b",
    "9": "g",
    "@": "a",
    "$": "s",
    "!": "i",
    "|": "l",
})

_LEET_MAP_L = str.maketrans({
    "0": "o",
    "1": "l",
    "3": "e",
    "4": "a",
    "5": "s",
    "6": "g",
    "7": "t",
    "8": "b",
    "9": "g",
    "@": "a",
    "$": "s",
    "!": "i",
    "|": "l",
})


def fold_plain_name(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9@$|!\s]", " ", stripped.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def expand_name_variants(text: str) -> List[str]:
    """Produces normalized plain, leetspeak (1->i and 1->l), and digit-trimmed variants."""
    raw = str(text or "").strip().lstrip("@")
    plain_raw = fold_plain_name(raw)
    if not plain_raw:
        return []

    variants: Set[str] = set()
    plain_alpha = re.sub(r"[^a-z0-9\s]", " ", plain_raw)
    plain_alpha = re.sub(r"\s+", " ", plain_alpha).strip()
    if plain_alpha:
        variants.add(plain_alpha)
        variants.add(plain_alpha.replace(" ", ""))

    for table in (_LEET_MAP_I, _LEET_MAP_L):
        leet = plain_raw.translate(table)
        leet = re.sub(r"[^a-z0-9\s]", " ", leet)
        leet = re.sub(r"\s+", " ", leet).strip()
        if not leet:
            continue
        variants.add(leet)
        variants.add(leet.replace(" ", ""))
        # Strip trailing numeric discriminator/birth-year tags (e.g. alex99 -> alex, 4l3x42 -> alex)
        trimmed = re.sub(r"(?:\s*[0-9]+)+$", "", leet).strip()
        if len(trimmed) >= 2:
            variants.add(trimmed)
            variants.add(trimmed.replace(" ", ""))

    # Also strip trailing digits before leet conversion (handles 4l3x99 -> 4l3x -> alex)
    raw_no_tail_digits = re.sub(r"[0-9]+$", "", plain_raw).strip()
    if len(raw_no_tail_digits) >= 2 and raw_no_tail_digits != plain_raw:
        for table in (_LEET_MAP_I, _LEET_MAP_L):
            leet_tail = re.sub(r"[^a-z0-9\s]", " ", raw_no_tail_digits.translate(table))
            leet_tail = re.sub(r"\s+", " ", leet_tail).strip()
            if len(leet_tail) >= 2:
                variants.add(leet_tail)
                variants.add(leet_tail.replace(" ", ""))

    return sorted(v for v in variants if v)


def phonetic_skeleton(text: str) -> str:
    """Lightweight phonetic key to catch common STT homophones (e.g. shawn/sean, chris/kris)."""
    s = re.sub(r"[^a-z]", "", (text or "").lower())
    if not s:
        return ""
    s = s.replace("ph", "f").replace("ck", "k").replace("qu", "kw").replace("sh", "s").replace("ch", "c")
    s = re.sub(r"([a-z])\1+", r"\1", s)
    if len(s) <= 2:
        return s
    head, tail = s[0], re.sub(r"[aeiouyhw]", "", s[1:])
    return head + tail


def score_name_match(query: str, candidate: Dict[str, Any]) -> float:
    q_variants = expand_name_variants(query)
    if not q_variants:
        return 0.0
    q_plain = fold_plain_name(str(query or "").lstrip("@"))
    q_compact = q_plain.replace(" ", "")
    q_skel = phonetic_skeleton(q_variants[0])

    raw_fields = [
        str(candidate.get("displayName") or ""),
        str(candidate.get("nickname") or ""),
        str(candidate.get("globalName") or ""),
        str(candidate.get("username") or ""),
    ]
    best = 0.0

    for field in raw_fields:
        if not field.strip():
            continue
        f_plain = fold_plain_name(field)
        f_compact = f_plain.replace(" ", "")
        f_variants = expand_name_variants(field)

        # 1. Exact plain match
        if q_plain and (q_plain == f_plain or (q_compact and q_compact == f_compact)):
            best = max(best, 1.0)
            continue

        # 2. Exact match after leetspeak / trailing-digit normalization
        if any(qv == fv for qv in q_variants for fv in f_variants):
            best = max(best, 0.97)
            continue

        # 3. Token-level exact / leet match (e.g. "alex" in "Alex Mercer" or "4l3x" in "4l3x_dev")
        field_tokens: List[str] = []
        for fv in f_variants:
            field_tokens.extend(fv.split())
        if any(qv == tok for qv in q_variants for tok in field_tokens if len(tok) >= 2):
            best = max(best, 0.93)

        # 4. Prefix match across normalized variants
        for qv in q_variants:
            if len(qv) < 2:
                continue
            for fv in f_variants:
                if fv.startswith(qv) or qv.startswith(fv):
                    ratio = min(len(qv), len(fv)) / max(len(qv), len(fv), 1)
                    best = max(best, 0.84 + 0.08 * ratio)

        # 5. Substring match
        for qv in q_variants:
            if len(qv) < 3:
                continue
            for fv in f_variants:
                if qv in fv or fv in qv:
                    ratio = min(len(qv), len(fv)) / max(len(qv), len(fv), 1)
                    best = max(best, 0.78 + 0.08 * ratio)

        # 6. Fuzzy sequence similarity + phonetic skeleton boost
        for qv in q_variants:
            for fv in f_variants:
                seq_ratio = difflib.SequenceMatcher(None, qv, fv).ratio()
                if q_skel:
                    f_skel = phonetic_skeleton(fv)
                    if f_skel and q_skel == f_skel and abs(len(qv) - len(fv)) <= 3:
                        seq_ratio = max(seq_ratio, 0.84)
                best = max(best, seq_ratio * 0.92)

    return min(1.0, best)


def rank_recipient_candidates(
    query: str,
    candidates: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Scores and ranks candidate Discord users for a spoken recipient name.
    Returns status in {'matched', 'ambiguous', 'not_found'}.
    """
    clean_query = str(query or "").strip()
    if not clean_query or not candidates:
        return {"status": "not_found", "query": clean_query, "candidates": []}

    scored: List[Tuple[float, float, Dict[str, Any]]] = []
    for cand in candidates:
        uid = str(cand.get("userId") or "").strip()
        if not uid or cand.get("bot"):
            continue
        base_score = score_name_match(clean_query, cand)
        if base_score < 0.62:
            continue

        priority = str(cand.get("sourcePriority") or "")
        in_vc = bool(cand.get("inSameVc"))
        bonus = 0.0
        if in_vc:
            bonus += 0.03
        if priority == "mention":
            bonus += 0.045
        elif priority == "vc_live":
            bonus += 0.02
        elif priority in ("vc_cache", "agent_memory"):
            bonus += 0.015
        elif priority == "guild_member":
            bonus += 0.005

        scored.append((base_score + bonus, base_score, cand))

    if not scored:
        return {"status": "not_found", "query": clean_query, "candidates": []}

    scored.sort(key=lambda item: (-item[0], -item[1], str(item[2].get("displayName") or "").lower()))

    top_total, top_base, top_cand = scored[0]
    top_is_mention = str(top_cand.get("sourcePriority") or "") == "mention"
    close_competitors: List[Dict[str, Any]] = [top_cand]
    seen_ids: Set[str] = {str(top_cand.get("userId"))}

    for total_s, base_s, cand in scored[1:]:
        uid = str(cand.get("userId"))
        if uid in seen_ids:
            continue
        if top_is_mention and str(cand.get("sourcePriority") or "") != "mention":
            continue
        if base_s >= 0.72 and ((top_total - total_s) <= 0.055 or (top_base >= 0.96 and base_s >= 0.96)):
            seen_ids.add(uid)
            close_competitors.append(cand)
            if len(close_competitors) >= 4:
                break

    if len(close_competitors) > 1:
        return {
            "status": "ambiguous",
            "query": clean_query,
            "candidates": close_competitors,
        }

    return {
        "status": "matched",
        "query": clean_query,
        "match": top_cand,
        "score": round(top_base, 3),
    }
