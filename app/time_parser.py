import json
import re
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from app.utils import format_local_dt, resolve_tz

_WORD_NUMBERS = {
    "a": 1,
    "an": 1,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "forty-five": 45,
    "sixty": 60,
}

_WEEKDAYS = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_PART_OF_DAY_HOURS = {
    "morning": (9, 0),
    "noon": (12, 0),
    "midday": (12, 0),
    "lunch": (12, 0),
    "afternoon": (14, 0),
    "evening": (18, 0),
    "tonight": (20, 0),
    "night": (20, 0),
    "midnight": (0, 0),
}


def _parse_number_token(token: str) -> Optional[float]:
    cleaned = token.strip().lower()
    if cleaned in _WORD_NUMBERS:
        return float(_WORD_NUMBERS[cleaned])
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_clock_fragment(text: str) -> Optional[Tuple[int, int]]:
    s = text.strip().lower()
    if not s:
        return None
    s = re.sub(r"^(?:at|around|by|for)\s+", "", s).strip()
    if s in _PART_OF_DAY_HOURS:
        return _PART_OF_DAY_HOURS[s]

    m12 = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)", s)
    if m12:
        hour = int(m12.group(1))
        minute = int(m12.group(2) or 0)
        ampm = m12.group(3)
        if not (1 <= hour <= 12 and 0 <= minute <= 59):
            return None
        if ampm == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
        return hour, minute

    m24 = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if m24:
        hour = int(m24.group(1))
        minute = int(m24.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour, minute

    return None


def parse_natural_time_deterministic(
    raw_text: str,
    tz_name: str,
    now_utc: float,
) -> Optional[float]:
    """
    Fast deterministic parser for common relative and calendar reminder times.
    Returns UTC epoch seconds if parsed and in the future, else None.
    """
    text = re.sub(r"\s+", " ", (raw_text or "").strip())
    if not text:
        return None

    tz = resolve_tz(tz_name)
    now_local = datetime.fromtimestamp(now_utc, tz=timezone.utc).astimezone(tz)
    lower = text.lower().strip(".,!? ")

    # 1. Explicit ISO-8601 datetime / date
    iso_candidate = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        ts = dt.astimezone(timezone.utc).timestamp()
        if ts > now_utc - 10:
            return ts
    except ValueError:
        pass

    # 2. Special colloquial phrases
    if re.fullmatch(r"(?:in\s+)?(?:a\s+)?day\s+or\s+two(?:\s+from\s+now)?", lower):
        return (now_local + timedelta(hours=36)).astimezone(timezone.utc).timestamp()

    if re.fullmatch(r"(?:in\s+)?(?:a\s+)?couple(?:\s+of)?\s+days(?:\s+from\s+now)?", lower):
        return (now_local + timedelta(days=2)).astimezone(timezone.utc).timestamp()

    if re.fullmatch(r"(?:in\s+)?(?:half\s+an?\s+hour|half\s+hour)", lower):
        return (now_local + timedelta(minutes=30)).astimezone(timezone.utc).timestamp()

    if re.fullmatch(r"(?:in\s+)?(?:this\s+|the\s+)?weekend", lower):
        days_until_sat = (5 - now_local.weekday()) % 7
        if days_until_sat == 0 and now_local.hour >= 12:
            days_until_sat = 7
        target = (now_local + timedelta(days=days_until_sat)).replace(hour=12, minute=0, second=0, microsecond=0)
        return target.astimezone(timezone.utc).timestamp()

    # 3. Relative durations like "in 2 days", "2d 4h", "in 90 mins", "in 2 days at 7pm"
    rel_time_split = re.split(r"\s+(?:at|around)\s+", lower, maxsplit=1)
    rel_head = rel_time_split[0].strip()
    rel_clock = _parse_clock_fragment(rel_time_split[1]) if len(rel_time_split) > 1 else None
    if len(rel_time_split) > 1 and rel_clock is None:
        rel_head = lower

    stripped_rel = re.sub(r"^(?:in|after)\s+", "", rel_head).strip()
    stripped_rel = re.sub(r"\s+from\s+now$", "", stripped_rel).strip()
    unit_pattern = re.compile(
        r"(\d+(?:\.\d+)?|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty|forty-five|sixty)\s*"
        r"(weeks?|wks?|w|days?|d|hours?|hrs?|hr|h|minutes?|mins?|min|m|seconds?|secs?|sec|s)\b"
    )
    matches = list(unit_pattern.finditer(stripped_rel))
    if matches:
        remainder = unit_pattern.sub("", stripped_rel)
        remainder = re.sub(r"[\s,+&and]+", "", remainder)
        if not remainder:
            total_sec = 0.0
            has_days_or_weeks = False
            for m in matches:
                num = _parse_number_token(m.group(1))
                if num is None or num <= 0:
                    total_sec = 0.0
                    break
                unit = m.group(2)
                if unit.startswith("w"):
                    total_sec += num * 7 * 86400
                    has_days_or_weeks = True
                elif unit.startswith("d"):
                    total_sec += num * 86400
                    has_days_or_weeks = True
                elif unit.startswith("h"):
                    total_sec += num * 3600
                elif unit.startswith("m"):
                    total_sec += num * 60
                elif unit.startswith("s"):
                    total_sec += num
            if total_sec > 0:
                target_dt = now_local + timedelta(seconds=total_sec)
                if rel_clock is not None and has_days_or_weeks:
                    target_dt = target_dt.replace(
                        hour=rel_clock[0], minute=rel_clock[1], second=0, microsecond=0
                    )
                return target_dt.astimezone(timezone.utc).timestamp()

    # 4. "next week" / "next month"
    if lower == "next week":
        return (now_local + timedelta(days=7)).astimezone(timezone.utc).timestamp()

    # 5. "today ..." / "tonight ..." / "tomorrow ..." / "day after tomorrow ..."
    day_offset: Optional[int] = None
    rest = ""
    if lower.startswith("day after tomorrow"):
        day_offset = 2
        rest = lower[len("day after tomorrow") :].strip()
    elif lower.startswith("tomorrow"):
        day_offset = 1
        rest = lower[len("tomorrow") :].strip()
    elif lower.startswith("tmr"):
        day_offset = 1
        rest = lower[len("tmr") :].strip()
    elif lower.startswith("today"):
        day_offset = 0
        rest = lower[len("today") :].strip()
    elif lower.startswith("tonight"):
        day_offset = 0
        rest = lower[len("tonight") :].strip() or "tonight"

    if day_offset is not None:
        base_day = now_local + timedelta(days=day_offset)
        if not rest:
            target_dt = base_day.replace(second=0, microsecond=0)
            if day_offset == 0 and target_dt.timestamp() <= now_utc:
                return None
            return target_dt.astimezone(timezone.utc).timestamp()
        clock = _parse_clock_fragment(rest)
        if clock is not None:
            target_dt = base_day.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
            if day_offset == 0 and target_dt.timestamp() <= now_utc:
                if rest == "tonight" and now_local.hour >= 20:
                    target_dt = now_local + timedelta(hours=1)
                else:
                    return None
            return target_dt.astimezone(timezone.utc).timestamp()

    # 6. Weekday phrases: "friday", "next friday at 8pm", "on monday 19:30"
    wd_match = re.match(
        r"^(?:(this|next|on)\s+)?(" + "|".join(_WEEKDAYS.keys()) + r")(?:\s+(.*))?$",
        lower,
    )
    if wd_match:
        modifier = (wd_match.group(1) or "").strip()
        wd_name = wd_match.group(2)
        tail = (wd_match.group(3) or "").strip()
        target_wd = _WEEKDAYS[wd_name]
        days_ahead = (target_wd - now_local.weekday()) % 7
        clock = _parse_clock_fragment(tail) if tail else (now_local.hour, now_local.minute)
        if tail and clock is None:
            clock = None
        if clock is not None:
            if days_ahead == 0:
                candidate_today = now_local.replace(
                    hour=clock[0], minute=clock[1], second=0, microsecond=0
                )
                if modifier == "next" or candidate_today.timestamp() <= now_utc + 30:
                    days_ahead = 7
            elif modifier == "next" and days_ahead <= 2:
                days_ahead += 7
            target_dt = (now_local + timedelta(days=days_ahead)).replace(
                hour=clock[0], minute=clock[1], second=0, microsecond=0
            )
            return target_dt.astimezone(timezone.utc).timestamp()

    # 7. Month-day phrases: "Nov 25 at 7pm", "25 Nov 8:30pm"
    month_pat = "|".join(_MONTHS.keys())
    m_md = re.match(
        rf"^({month_pat})\s+(\d{{1,2}})(?:,?\s+(\d{{4}}))?(?:\s+(.*))?$",
        lower,
    )
    m_dm = re.match(
        rf"^(\d{{1,2}})\s+({month_pat})(?:,?\s+(\d{{4}}))?(?:\s+(.*))?$",
        lower,
    )
    if m_md or m_dm:
        if m_md:
            month = _MONTHS[m_md.group(1)]
            day = int(m_md.group(2))
            year = int(m_md.group(3)) if m_md.group(3) else now_local.year
            tail = (m_md.group(4) or "").strip()
        else:
            day = int(m_dm.group(1))
            month = _MONTHS[m_dm.group(2)]
            year = int(m_dm.group(3)) if m_dm.group(3) else now_local.year
            tail = (m_dm.group(4) or "").strip()
        clock = _parse_clock_fragment(tail) if tail else (9, 0)
        if not tail or clock is not None:
            try:
                target_dt = datetime(
                    year, month, day, clock[0], clock[1], 0, tzinfo=tz
                )
                if (m_md and not m_md.group(3)) or (m_dm and not m_dm.group(3)):
                    if target_dt.timestamp() <= now_utc:
                        target_dt = datetime(
                            year + 1, month, day, clock[0], clock[1], 0, tzinfo=tz
                        )
                return target_dt.astimezone(timezone.utc).timestamp()
            except ValueError:
                pass

    # 8. Bare clock time: "at 8pm", "19:30"
    bare_clock = _parse_clock_fragment(lower)
    if bare_clock is not None:
        target_dt = now_local.replace(
            hour=bare_clock[0], minute=bare_clock[1], second=0, microsecond=0
        )
        if target_dt.timestamp() <= now_utc + 15:
            target_dt = target_dt + timedelta(days=1)
        return target_dt.astimezone(timezone.utc).timestamp()

    return None


async def parse_reminder_time_with_fallback(
    when_text: str,
    *,
    cfg: object,
    now_utc: float,
) -> Tuple[Optional[float], Optional[str]]:
    """
    Resolves `when_text` to a future UTC timestamp.
    Uses fast deterministic parsing first, then falls back to the configured chat LLM.
    Returns (due_utc, error_message).
    """
    tz_name = str(getattr(cfg, "timezone", "UTC") or "UTC")
    cleaned = (when_text or "").strip()
    if not cleaned:
        return None, "Enter when you want Resonance to remind the channel (e.g. `in 2 days` or `tomorrow at 7pm`)."

    det_utc = parse_natural_time_deterministic(cleaned, tz_name, now_utc)
    if det_utc is not None:
        if det_utc <= now_utc + 5:
            return None, (
                f"Target time **{format_local_dt(det_utc, tz_name)}** is in the past "
                f"(current time: {format_local_dt(now_utc, tz_name)})."
            )
        return det_utc, None

    # LLM fallback for complex natural phrasing
    try:
        from app.adapters import CanonicalMessage, CanonicalRequest, get_chat_adapter

        tz = resolve_tz(tz_name)
        now_local = datetime.fromtimestamp(now_utc, tz=timezone.utc).astimezone(tz)
        adapter = get_chat_adapter(cfg)
        system_prompt = (
            "You convert natural-language reminder timing expressions into an exact ISO-8601 timestamp. "
            "Output ONLY valid JSON with a single key \"trigger_iso\" (or {\"error\": \"reason\"} if impossible). "
            "Do not include markdown fences or extra commentary."
        )
        user_prompt = (
            f"Current local time: {now_local.isoformat()} (timezone: {tz_name})\n"
            f"User timing expression: {cleaned}\n"
            'Respond with JSON: {"trigger_iso": "YYYY-MM-DDTHH:MM:SS+HH:MM"}'
        )
        req = CanonicalRequest(
            messages=[
                CanonicalMessage(role="system", content=system_prompt),
                CanonicalMessage(role="user", content=user_prompt),
            ],
            model=str(getattr(cfg, "llm_model", "gpt-4o")),
            temperature=0.0,
            max_tokens=90,
        )
        parts = []
        async for ev in adapter.stream_chat(req):
            if ev.type == "text" and ev.text:
                parts.append(ev.text)
        raw_reply = "".join(parts).strip()
        # Strip accidental markdown code fences
        raw_reply = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_reply, flags=re.IGNORECASE).strip()
        parsed = json.loads(raw_reply)
        trigger_iso = str(parsed.get("trigger_iso") or "").strip()
        if trigger_iso:
            dt = datetime.fromisoformat(trigger_iso.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz)
            llm_utc = dt.astimezone(timezone.utc).timestamp()
            if llm_utc <= now_utc + 5:
                return None, f"Parsed time ({format_local_dt(llm_utc, tz_name)}) is not in the future."
            return llm_utc, None
    except Exception:
        pass

    return None, (
        f"Couldn't understand the time **`{cleaned[:80]}`**. "
        "Try something like `in 2 days`, `tomorrow at 7pm`, `Friday 8pm`, or `36h`."
    )
