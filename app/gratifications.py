import asyncio
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from app.adapters import (
    CanonicalMessage,
    CanonicalRequest,
    dispatch_tts_text,
    get_chat_adapter,
    get_tts_adapter,
)
from app.bot_client import bot_client
from app.config import config_store
from app.db import DB_PATH, connect_db
from app.memory import memory_store
from app.prompt_compiler import compile_system_prompt, user_context_provider
from app.recipient_matcher import (
    GRATIFICATION_TOOL_SCHEMA,
    VC_ANNOUNCEMENT_TOOL_SCHEMA,
    rank_recipient_candidates,
)
from app.reminders import NtpClock, ntp_clock
from app.telemetry import ear_state, telemetry

logger = logging.getLogger("resonance-agent.gratifications")

MAX_MESSAGE_LENGTH = 400
MAX_SILENCE_WAIT_SEC = 90.0

_REFUSAL_PATTERNS = (
    re.compile(r"^\s*i(?:'m|\s+am)\s+sorry[,\s]+(?:but\s+)?i\s+(?:can't|cannot)\b", re.IGNORECASE),
    re.compile(r"^\s*i\s+(?:can't|cannot)\s+(?:fulfill|assist|comply|repeat|say|deliver|use)\b", re.IGNORECASE),
    re.compile(r"^\s*as\s+an\s+ai\b", re.IGNORECASE),
)


async def resolve_recipient(
    query: str,
    *,
    guild_id: Optional[str] = None,
    extra_candidates: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Collects candidate recipients from Bot (/api/members), recent voice speakers (user_turns),
    past gratifications, and explicit Discord message mentions, then runs leetspeak-aware fuzzy matching.
    """
    by_id: Dict[str, Dict[str, Any]] = {}
    vc_channel_id = "default"
    vc_guild_id = ""

    def _merge(item: Dict[str, Any], default_priority: str) -> None:
        uid = str(item.get("userId") or item.get("user_id") or "").strip()
        if not uid:
            return
        display_name = str(
            item.get("displayName")
            or item.get("display_name")
            or item.get("user_name")
            or item.get("target_user_name")
            or uid
        ).strip()
        priority = str(item.get("sourcePriority") or default_priority)
        rank_map = {"mention": 5, "vc_live": 4, "guild_member": 3, "vc_cache": 2, "agent_memory": 1}
        new_rank = rank_map.get(priority, 0)
        existing = by_id.get(uid)
        if existing is not None:
            existing["inSameVc"] = bool(existing.get("inSameVc") or item.get("inSameVc"))
            if not existing.get("username") and item.get("username"):
                existing["username"] = str(item["username"])
            if not existing.get("globalName") and item.get("globalName"):
                existing["globalName"] = str(item["globalName"])
            if not existing.get("nickname") and item.get("nickname"):
                existing["nickname"] = str(item["nickname"])
            if not existing.get("guildId") and (item.get("guildId") or item.get("guild_id")):
                existing["guildId"] = str(item.get("guildId") or item.get("guild_id") or "")
            if new_rank <= existing.get("_rank", 0):
                return

        by_id[uid] = {
            "userId": uid,
            "displayName": display_name,
            "username": str(item.get("username") or "").strip(),
            "globalName": str(item.get("globalName") or "").strip(),
            "nickname": str(item.get("nickname") or "").strip(),
            "guildId": str(item.get("guildId") or item.get("guild_id") or vc_guild_id or "").strip(),
            "guildName": str(item.get("guildName") or "").strip(),
            "inSameVc": bool(item.get("inSameVc", False)),
            "sourcePriority": priority,
            "_rank": new_rank,
        }

    bot_resp = await bot_client.list_members(guild_id=guild_id)
    if bot_resp.get("ok"):
        vc_channel_id = str(bot_resp.get("channelId") or "default")
        vc_guild_id = str(bot_resp.get("guildId") or "")
        for member in bot_resp.get("members") or []:
            if isinstance(member, dict):
                _merge(member, "guild_member")

    if extra_candidates:
        for cand in extra_candidates:
            if isinstance(cand, dict) and not cand.get("bot"):
                enriched = dict(cand)
                enriched["sourcePriority"] = "mention"
                _merge(enriched, "mention")

    for user_row in memory_store.list_users():
        uid = str(user_row.get("user_id") or "").strip()
        uname = str(user_row.get("user_name") or "").strip()
        if uid and uname and uid not in {"console_user", "default", "System"}:
            _merge({"userId": uid, "displayName": uname}, "agent_memory")

    for grat_row in gratification_store.list_all(limit=200):
        t_id = str(grat_row.get("target_user_id") or "").strip()
        t_name = str(grat_row.get("target_user_name") or "").strip()
        if t_id and t_name:
            _merge(
                {
                    "userId": t_id,
                    "displayName": t_name,
                    "guildId": grat_row.get("guild_id") or "",
                },
                "agent_memory",
            )
        s_id = str(grat_row.get("sender_user_id") or "").strip()
        s_name = str(grat_row.get("sender_user_name") or "").strip()
        if s_id and s_name:
            _merge(
                {
                    "userId": s_id,
                    "displayName": s_name,
                    "guildId": grat_row.get("guild_id") or "",
                },
                "agent_memory",
            )

    candidates = []
    for entry in by_id.values():
        cleaned = dict(entry)
        cleaned.pop("_rank", None)
        candidates.append(cleaned)

    mention_id_match = re.fullmatch(r"<@!?(\d{15,22})>", str(query or "").strip())
    if mention_id_match:
        target_uid = mention_id_match.group(1)
        exact_by_id = next((c for c in candidates if str(c.get("userId")) == target_uid), None)
        if exact_by_id is not None:
            return {
                "status": "matched",
                "query": query,
                "match": exact_by_id,
                "score": 1.0,
                "channelId": vc_channel_id,
                "botOnline": bool(bot_resp.get("ok")),
            }

    result = rank_recipient_candidates(query, candidates)
    result["channelId"] = vc_channel_id
    result["botOnline"] = bool(bot_resp.get("ok"))
    return result


class GratificationStore:
    """
    SQLite-backed silent join-greeting queue sharing agent_memory.db.
    Enforces at most one pending message per (sender_user_id, target_user_id) pair
    so repeat submissions from the same sender overwrite cleanly without spam.
    """

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = db_path or DB_PATH
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return connect_db(self.db_path)

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS gratifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    target_user_id TEXT NOT NULL,
                    target_user_name TEXT NOT NULL,
                    sender_user_id TEXT NOT NULL,
                    sender_user_name TEXT NOT NULL,
                    message TEXT NOT NULL,
                    guild_id TEXT NOT NULL DEFAULT '',
                    channel_id TEXT NOT NULL DEFAULT 'default',
                    require_join_event INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at_utc REAL NOT NULL,
                    expires_at_utc REAL NOT NULL,
                    delivered_at_utc REAL,
                    spoken_text TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_grat_status_target ON gratifications(status, target_user_id, expires_at_utc)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_grat_sender_target ON gratifications(status, sender_user_id, target_user_id)"
            )

    def _expire_stale_conn(self, conn: sqlite3.Connection, now_utc: float) -> int:
        cur = conn.execute(
            """
            UPDATE gratifications
            SET status = 'expired'
            WHERE status = 'pending' AND expires_at_utc <= ?
            """,
            (float(now_utc),),
        )
        return cur.rowcount or 0

    def recover_stuck_delivering(self) -> int:
        """Reverts any rows left in 'delivering' across an unexpected restart back to 'pending'."""
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE gratifications SET status = 'pending' WHERE status = 'delivering'"
            )
            return cur.rowcount or 0

    def upsert_pending(
        self,
        *,
        target_user_id: str,
        target_user_name: str,
        sender_user_id: str,
        sender_user_name: str,
        message: str,
        guild_id: str = "",
        channel_id: str = "default",
        require_join_event: bool = False,
        now_utc: Optional[float] = None,
        expiry_hours: int = 72,
    ) -> Tuple[Dict[str, Any], bool]:
        """
        Queues a gratification for (sender -> target).
        If the same sender already has a pending message for the same target,
        overwrites it in place (returns replaced=True).
        """
        now = float(now_utc if now_utc is not None else time.time())
        hours = max(1, min(int(expiry_hours), 720))
        expires_at = now + (hours * 3600.0)
        clean_msg = message.strip()
        req_join = 1 if require_join_event else 0

        with self._lock, self._connect() as conn:
            self._expire_stale_conn(conn, now)

            existing = conn.execute(
                """
                SELECT id FROM gratifications
                WHERE status = 'pending' AND sender_user_id = ? AND target_user_id = ?
                ORDER BY created_at_utc DESC
                LIMIT 1
                """,
                (str(sender_user_id), str(target_user_id)),
            ).fetchone()

            if existing:
                gid = existing["id"]
                conn.execute(
                    """
                    UPDATE gratifications
                    SET target_user_name = ?,
                        sender_user_name = ?,
                        message = ?,
                        guild_id = ?,
                        channel_id = ?,
                        require_join_event = ?,
                        created_at_utc = ?,
                        expires_at_utc = ?
                    WHERE id = ?
                    """,
                    (
                        target_user_name,
                        sender_user_name,
                        clean_msg,
                        str(guild_id or ""),
                        str(channel_id or "default"),
                        req_join,
                        now,
                        expires_at,
                        gid,
                    ),
                )
                # Ensure no stray duplicates for the same (sender, target)
                conn.execute(
                    """
                    UPDATE gratifications
                    SET status = 'cancelled'
                    WHERE status = 'pending' AND sender_user_id = ? AND target_user_id = ? AND id != ?
                    """,
                    (str(sender_user_id), str(target_user_id), gid),
                )
                row = conn.execute("SELECT * FROM gratifications WHERE id = ?", (gid,)).fetchone()
                return dict(row), True

            cur = conn.execute(
                """
                INSERT INTO gratifications (
                    target_user_id, target_user_name, sender_user_id, sender_user_name,
                    message, guild_id, channel_id, require_join_event,
                    status, created_at_utc, expires_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    str(target_user_id),
                    target_user_name,
                    str(sender_user_id),
                    sender_user_name,
                    clean_msg,
                    str(guild_id or ""),
                    str(channel_id or "default"),
                    req_join,
                    now,
                    expires_at,
                ),
            )
            gid = cur.lastrowid
            row = conn.execute("SELECT * FROM gratifications WHERE id = ?", (gid,)).fetchone()
            return dict(row), False

    def claim_for_target(
        self,
        target_user_id: str,
        now_utc: float,
        *,
        from_join_event: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Atomically claims all non-expired pending gratifications for a target user.
        If from_join_event=False (e.g. bot itself joined a VC), items queued while the
        target was already sitting in VC (require_join_event=1) stay pending until their
        next actual join.
        """
        with self._lock, self._connect() as conn:
            self._expire_stale_conn(conn, now_utc)
            if from_join_event:
                rows = conn.execute(
                    """
                    SELECT * FROM gratifications
                    WHERE status = 'pending' AND target_user_id = ?
                    ORDER BY created_at_utc ASC
                    """,
                    (str(target_user_id),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM gratifications
                    WHERE status = 'pending' AND target_user_id = ? AND require_join_event = 0
                    ORDER BY created_at_utc ASC
                    """,
                    (str(target_user_id),),
                ).fetchall()

            claimed: List[Dict[str, Any]] = []
            for r in rows:
                conn.execute(
                    "UPDATE gratifications SET status = 'delivering' WHERE id = ?",
                    (r["id"],),
                )
                claimed.append(dict(r))
            return claimed

    def mark_delivered(
        self,
        gratification_ids: List[int],
        spoken_text: str,
        delivered_at_utc: Optional[float] = None,
    ) -> None:
        if not gratification_ids:
            return
        ts = float(delivered_at_utc if delivered_at_utc is not None else time.time())
        placeholders = ",".join("?" for _ in gratification_ids)
        with self._lock, self._connect() as conn:
            conn.execute(
                f"""
                UPDATE gratifications
                SET status = 'delivered', delivered_at_utc = ?, spoken_text = ?
                WHERE id IN ({placeholders}) AND status = 'delivering'
                """,
                [ts, spoken_text, *gratification_ids],
            )

    def revert_to_pending(self, gratification_ids: List[int]) -> None:
        if not gratification_ids:
            return
        placeholders = ",".join("?" for _ in gratification_ids)
        with self._lock, self._connect() as conn:
            conn.execute(
                f"""
                UPDATE gratifications
                SET status = 'pending'
                WHERE id IN ({placeholders}) AND status = 'delivering'
                """,
                list(gratification_ids),
            )

    def list_active(self, now_utc: Optional[float] = None) -> List[Dict[str, Any]]:
        now = float(now_utc if now_utc is not None else time.time())
        with self._lock, self._connect() as conn:
            self._expire_stale_conn(conn, now)
            rows = conn.execute(
                """
                SELECT * FROM gratifications
                WHERE status IN ('pending', 'delivering')
                ORDER BY created_at_utc DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def list_all(self, limit: int = 200, now_utc: Optional[float] = None) -> List[Dict[str, Any]]:
        now = float(now_utc if now_utc is not None else time.time())
        with self._lock, self._connect() as conn:
            self._expire_stale_conn(conn, now)
            rows = conn.execute(
                "SELECT * FROM gratifications ORDER BY created_at_utc DESC LIMIT ?",
                (max(1, min(int(limit), 1000)),),
            ).fetchall()
        return [dict(r) for r in rows]

    def filter_delivering(self, gratification_ids: List[int]) -> List[Dict[str, Any]]:
        """Returns only those rows from gratification_ids still actively in 'delivering' status."""
        if not gratification_ids:
            return []
        placeholders = ",".join("?" for _ in gratification_ids)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM gratifications
                WHERE id IN ({placeholders}) AND status = 'delivering'
                ORDER BY created_at_utc ASC
                """,
                list(gratification_ids),
            ).fetchall()
        return [dict(r) for r in rows]

    def cancel(self, gratification_id: int) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM gratifications WHERE id = ? AND status IN ('pending', 'delivering')",
                (int(gratification_id),),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE gratifications SET status = 'cancelled' WHERE id = ?",
                (int(gratification_id),),
            )
            return dict(row)


def _is_llm_refusal(text: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    return any(pat.search(cleaned) for pat in _REFUSAL_PATTERNS)


def _fallback_greeting_text(target_name: str, items: List[Dict[str, Any]]) -> str:
    if len(items) == 1:
        item = items[0]
        sender = item.get("sender_user_name", "Someone")
        msg = item.get("message", "")
        return f"Hey {target_name}, {sender} says: {msg}."

    parts = [
        f"{item.get('sender_user_name', 'Someone')} says: {item.get('message', '')}."
        for item in items
    ]
    return f"Hey {target_name}, a few messages waiting for you. " + " ".join(parts)


def _fallback_urgent_text(target_name: str, sender_name: str, message: str) -> str:
    return f"Hey {target_name}, {sender_name} says: {message}."


class GratificationManager:
    """
    Coordinates silent /gratification queueing and VC join-triggered spoken delivery.
    Waits for both a join settle delay and channel voice silence so Resonance never
    talks over ongoing VC conversations.
    """

    def __init__(
        self,
        store: GratificationStore,
        clock: NtpClock,
        forward_tts_fn: Callable[[bytes, str, float], Awaitable[Tuple[bool, str]]],
    ) -> None:
        self.store = store
        self.clock = clock
        self.forward_tts_fn = forward_tts_fn
        self._active_targets: Set[str] = set()
        self._tasks: Set[asyncio.Task] = set()
        self._delivery_lock = asyncio.Lock()

    def queue_gratification(
        self,
        *,
        target_user_id: str,
        target_user_name: str,
        sender_user_id: str,
        sender_user_name: str,
        message: str,
        guild_id: str = "",
        channel_id: str = "default",
        require_join_event: bool = False,
    ) -> Dict[str, Any]:
        clean_msg = (message or "").strip()
        if not clean_msg:
            raise ValueError("Message cannot be empty.")
        if len(clean_msg) > MAX_MESSAGE_LENGTH:
            raise ValueError(f"Message must be {MAX_MESSAGE_LENGTH} characters or fewer.")

        cfg = config_store.get()
        expiry_hours = max(1, min(int(getattr(cfg, "gratification_expiry_hours", 72) or 72), 720))
        now_utc = self.clock.now_utc()

        row, replaced = self.store.upsert_pending(
            target_user_id=str(target_user_id),
            target_user_name=target_user_name.strip() or str(target_user_id),
            sender_user_id=str(sender_user_id),
            sender_user_name=sender_user_name.strip() or str(sender_user_id),
            message=clean_msg,
            guild_id=guild_id,
            channel_id=channel_id,
            require_join_event=require_join_event,
            now_utc=now_utc,
            expiry_hours=expiry_hours,
        )

        action_word = "Updated" if replaced else "Queued"
        telemetry.emit(
            "GRATIFICATION",
            f"{action_word} silent greeting #{row['id']} from {row['sender_user_name']} for {row['target_user_name']} (expires in {expiry_hours}h)",
            "INFO",
            {
                "id": row["id"],
                "replaced": replaced,
                "targetUserId": row["target_user_id"],
                "senderUserId": row["sender_user_id"],
                "requireJoinEvent": bool(row["require_join_event"]),
            },
        )
        return {
            "id": row["id"],
            "replaced": replaced,
            "targetUserId": row["target_user_id"],
            "targetUserName": row["target_user_name"],
            "senderUserName": row["sender_user_name"],
            "expiresAtUtc": row["expires_at_utc"],
            "expiryHours": expiry_hours,
        }

    async def execute_voice_tool(
        self,
        args: Dict[str, Any],
        *,
        sender_user_id: str,
        sender_user_name: str,
        channel_id: str = "default",
        guild_id: Optional[str] = None,
        mentioned_users: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        target_name = str((args or {}).get("target_name") or "").strip()
        raw_message = str((args or {}).get("message") or "").strip()

        if not target_name:
            return {
                "ok": False,
                "status": "missing_target",
                "note": "No recipient name was provided. Ask the user who the message is for.",
            }
        if not raw_message:
            return {
                "ok": False,
                "status": "missing_message",
                "note": f"No message text was provided for {target_name}. Ask the user what they want to say.",
            }
        if len(raw_message) > MAX_MESSAGE_LENGTH:
            return {
                "ok": False,
                "status": "too_long",
                "note": (
                    f"Message is {len(raw_message)} characters, which exceeds the {MAX_MESSAGE_LENGTH}-character limit. "
                    "Ask the user for a shorter version."
                ),
            }

        resolution = await resolve_recipient(
            target_name,
            guild_id=guild_id,
            extra_candidates=mentioned_users,
        )
        status = resolution.get("status")

        if status == "not_found":
            hint = (
                "The Discord bot bridge is currently offline and no matching recent voice user was found."
                if not resolution.get("botOnline")
                else "No matching Discord member or recent voice user was found."
            )
            return {
                "ok": False,
                "status": "not_found",
                "note": (
                    f"Could not find anyone matching '{target_name}'. {hint} "
                    "Let the user know you couldn't find that person and ask them to clarify or spell the name."
                ),
            }

        if status == "ambiguous":
            cands = resolution.get("candidates") or []
            labels = []
            for c in cands:
                dname = str(c.get("displayName") or c.get("userId") or "")
                uname = str(c.get("username") or "").strip()
                if uname and uname.lower() != dname.lower():
                    labels.append(f"{dname} (username: {uname})")
                else:
                    labels.append(dname)
            return {
                "ok": False,
                "status": "ambiguous",
                "candidates": cands,
                "note": (
                    f"Multiple Discord users matched '{target_name}': {', '.join(labels)}. "
                    "Ask the user briefly which one they meant before queueing."
                ),
            }

        match = resolution["match"]
        resolved_channel = str(channel_id or resolution.get("channelId") or "default")
        in_same_vc = bool(match.get("inSameVc", False))
        try:
            queued = self.queue_gratification(
                target_user_id=str(match["userId"]),
                target_user_name=str(match["displayName"]),
                sender_user_id=str(sender_user_id),
                sender_user_name=str(sender_user_name),
                message=raw_message,
                guild_id=str(match.get("guildId") or guild_id or ""),
                channel_id=resolved_channel,
                require_join_event=in_same_vc,
            )
        except ValueError as exc:
            return {
                "ok": False,
                "status": "invalid",
                "note": f"Could not queue gratification: {exc}",
            }

        replaced = bool(queued.get("replaced"))
        target_label = str(queued.get("targetUserName") or match["displayName"])
        expiry_hours = int(queued.get("expiryHours") or 72)
        if replaced:
            action_phrase = f"Updated your existing pending message for {target_label}"
        else:
            action_phrase = f"Queued a message for {target_label}"
        timing_phrase = (
            "since they're in voice right now, it will be delivered the next time they join VC"
            if in_same_vc
            else "it will be spoken out loud the next time they join VC"
        )
        return {
            "ok": True,
            "status": "updated" if replaced else "queued",
            "replaced": replaced,
            "inSameVc": in_same_vc,
            "targetUserId": queued["targetUserId"],
            "targetUserName": target_label,
            "note": (
                f"{action_phrase} ({timing_phrase}, expires in {expiry_hours}h). "
                "Confirm this briefly in 1 natural spoken sentence."
            ),
        }

    def handle_member_join(
        self,
        *,
        user_id: str,
        user_name: str,
        channel_id: str = "default",
        channel_name: str = "",
        from_join_event: bool = True,
    ) -> int:
        """
        Called when a human member joins Resonance's VC (or when Resonance joins a VC
        where members are already seated). Claims matching pending gratifications and
        schedules spoken delivery. Returns the number of claimed items.
        """
        uid = str(user_id or "").strip()
        if not uid or uid in self._active_targets:
            return 0

        now_utc = self.clock.now_utc()
        claimed = self.store.claim_for_target(uid, now_utc, from_join_event=from_join_event)
        if not claimed:
            return 0

        self._active_targets.add(uid)
        task = asyncio.create_task(
            self._deliver_batch(
                target_user_id=uid,
                target_user_name=(user_name or claimed[0].get("target_user_name") or uid),
                channel_id=str(channel_id or "default"),
                channel_name=channel_name,
                items=claimed,
            ),
            name=f"resonance-gratification-{uid}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return len(claimed)

    async def stop(self) -> None:
        pending_tasks = list(self._tasks)
        for task in pending_tasks:
            task.cancel()
        for task in pending_tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.clear()
        self._active_targets.clear()

    async def _wait_for_channel_silence(
        self,
        target_user_id: str,
        join_delay_sec: float,
        silence_sec: float,
        max_wait_sec: float = MAX_SILENCE_WAIT_SEC,
        *,
        min_initial_delay_sec: float = 0.5,
        require_quiet_on_timeout: bool = True,
    ) -> Tuple[bool, str]:
        """
        1. Waits `join_delay_sec` so a newly joined user's Discord voice stream settles.
        2. Waits until Resonance is not speaking TTS AND nobody in VC has spoken for at least
           `silence_sec` seconds (avoiding talking over active VC chatter).
        3. Confirms Bot is still in VC and target user hasn't already disconnected.
        """
        delay = max(float(min_initial_delay_sec), min(float(join_delay_sec), 15.0))
        quiet_threshold = max(0.3, min(float(silence_sec), 10.0))

        if delay > 0:
            await asyncio.sleep(delay)

        deadline = time.time() + max(0.5, float(max_wait_sec))
        last_health_check = 0.0
        bot_tts_busy = False

        while time.time() < deadline:
            now = time.time()

            # Periodically verify Bot is in VC, mixer TTS status, and target presence
            if (now - last_health_check) >= 1.5 or last_health_check == 0.0:
                last_health_check = now
                if bot_client.base_url():
                    health = await bot_client.get_health(timeout=2.5)
                    if not (health.get("ok") and health.get("vcConnected")):
                        return False, "bot not in VC"
                    vc_members = health.get("vcMembers")
                    if isinstance(vc_members, list) and str(target_user_id) not in {str(m) for m in vc_members}:
                        return False, "target left VC before delivery"
                    bot_tts_busy = bool(health.get("ttsSpeaking"))

            with ear_state._lock:
                tts_busy = ear_state.speaking_tts or bot_tts_busy
                last_voice_ts = ear_state.last_vc_voice_ts

            quiet_for = now - last_voice_ts if last_voice_ts > 0 else quiet_threshold
            if (not tts_busy) and quiet_for >= quiet_threshold:
                if bot_client.base_url():
                    health = await bot_client.get_health(timeout=2.5)
                    if not (health.get("ok") and health.get("vcConnected")):
                        return False, "bot left VC"
                    vc_members = health.get("vcMembers")
                    if isinstance(vc_members, list) and str(target_user_id) not in {str(m) for m in vc_members}:
                        return False, "target left VC"
                    if health.get("ttsSpeaking"):
                        bot_tts_busy = True
                        last_health_check = now
                        await asyncio.sleep(0.25)
                        continue
                return True, "clear"

            await asyncio.sleep(0.2)

        if not require_quiet_on_timeout:
            if bot_client.base_url():
                health = await bot_client.get_health(timeout=2.5)
                if not (health.get("ok") and health.get("vcConnected")):
                    return False, "bot left VC"
                vc_members = health.get("vcMembers")
                if isinstance(vc_members, list) and str(target_user_id) not in {str(m) for m in vc_members}:
                    return False, "target left VC"
                if health.get("ttsSpeaking"):
                    return False, "TTS stayed busy in VC"
            with ear_state._lock:
                if ear_state.speaking_tts:
                    return False, "TTS stayed busy in VC"
            return True, "timeout_proceed"

        return False, "channel stayed busy past silence wait timeout"

    async def _compose_live_announcement(
        self,
        *,
        target_user_id: str,
        target_name: str,
        sender_name: str,
        message: str,
    ) -> str:
        cfg = config_store.get()
        prompt = (
            f"[{target_name}] is right here in the Discord voice channel. "
            f"[{sender_name}] sent an urgent text relay for you to read out loud right now:\n"
            f'From {sender_name}: "{message}"\n\n'
            f"Address {target_name} directly by name, clearly credit {sender_name}, and pass along the exact message "
            f"in 1 short natural spoken sentence in your usual persona without censoring friendly banter. "
            f"Plain spoken text only — never use markdown, @ symbols, bullet points, emojis, or URLs."
        )
        user_ctx = user_context_provider.get_user_context(target_user_id, display_name=target_name)
        compiled_system = compile_system_prompt(cfg, user_context=user_ctx)

        spoken_text = ""
        try:
            adapter = get_chat_adapter(cfg)
            req = CanonicalRequest(
                messages=[
                    CanonicalMessage(role="system", content=compiled_system),
                    CanonicalMessage(role="user", content=prompt),
                ],
                model=cfg.llm_model,
                temperature=cfg.temperature,
                max_tokens=160,
            )
            parts: List[str] = []
            async for ev in adapter.stream_chat(req):
                if ev.type == "text" and ev.text:
                    parts.append(ev.text)
            spoken_text = "".join(parts).strip()
        except Exception as exc:
            telemetry.emit("LLM", f"Live VC announcement phrasing fallback used: {exc}", "WARN")

        if _is_llm_refusal(spoken_text):
            if spoken_text:
                telemetry.emit("URGENT", "LLM declined banter phrasing; using direct spoken fallback", "DEBUG")
            spoken_text = _fallback_urgent_text(target_name, sender_name, message)

        return spoken_text

    async def deliver_live_vc_announcement(
        self,
        args: Dict[str, Any],
        *,
        sender_user_id: str,
        sender_user_name: str,
        guild_id: Optional[str] = None,
        mentioned_users: Optional[List[Dict[str, Any]]] = None,
        vc_connected_hint: Optional[bool] = None,
        vc_channel_name_hint: str = "",
        live_vc_members: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Immediately validates that Resonance is in VC and the target user is sitting in
        Resonance's active VC, waits briefly for a conversational lull, speaks the message
        in-character via TTS, and returns a structured result for the caller.
        """
        target_name = str((args or {}).get("target_name") or "").strip()
        raw_message = str((args or {}).get("message") or "").strip()

        if not target_name:
            return {
                "ok": False,
                "status": "missing_target",
                "note": "No recipient name was provided. Ask who in VC the message is for.",
            }
        if not raw_message:
            return {
                "ok": False,
                "status": "missing_message",
                "note": f"No message text was provided for {target_name}. Ask what they want to tell them.",
            }
        if len(raw_message) > MAX_MESSAGE_LENGTH:
            return {
                "ok": False,
                "status": "too_long",
                "note": (
                    f"Message is {len(raw_message)} characters, exceeding the {MAX_MESSAGE_LENGTH}-character limit. "
                    "Ask for a shorter version."
                ),
            }

        # 1. Build authoritative snapshot of Resonance's current VC & human members inside it
        vc_connected = bool(vc_connected_hint) if vc_connected_hint is not None else False
        vc_channel_name = vc_channel_name_hint
        vc_channel_id = "default"
        live_by_id: Dict[str, Dict[str, Any]] = {}

        if isinstance(live_vc_members, list):
            for m in live_vc_members:
                if not isinstance(m, dict) or m.get("bot"):
                    continue
                uid = str(m.get("userId") or m.get("id") or "").strip()
                if not uid:
                    continue
                live_by_id[uid] = {
                    "userId": uid,
                    "displayName": str(m.get("displayName") or m.get("globalName") or m.get("username") or uid).strip(),
                    "username": str(m.get("username") or "").strip(),
                    "globalName": str(m.get("globalName") or "").strip(),
                    "nickname": str(m.get("nickname") or "").strip(),
                    "inSameVc": True,
                    "sourcePriority": "vc_live",
                }

        if bot_client.base_url():
            health = await bot_client.get_health(timeout=2.5)
            if health.get("ok"):
                vc_connected = bool(health.get("vcConnected"))
                vc_channel_name = str(health.get("channelName") or vc_channel_name or "")
                vc_channel_id = str(health.get("channelId") or vc_channel_id or "default")
                if vc_connected:
                    members_resp = await bot_client.list_members(guild_id=guild_id, timeout=3.0)
                    if members_resp.get("ok"):
                        vc_channel_id = str(members_resp.get("channelId") or vc_channel_id or "default")
                        for m in members_resp.get("members") or []:
                            if not isinstance(m, dict) or m.get("bot") or not m.get("inSameVc"):
                                continue
                            uid = str(m.get("userId") or "").strip()
                            if uid:
                                live_by_id[uid] = {
                                    "userId": uid,
                                    "displayName": str(m.get("displayName") or m.get("globalName") or m.get("username") or uid).strip(),
                                    "username": str(m.get("username") or "").strip(),
                                    "globalName": str(m.get("globalName") or "").strip(),
                                    "nickname": str(m.get("nickname") or "").strip(),
                                    "inSameVc": True,
                                    "sourcePriority": "vc_live",
                                }
                    elif isinstance(health.get("vcMembers"), list):
                        health_ids = {str(x) for x in health["vcMembers"]}
                        live_by_id = {k: v for k, v in live_by_id.items() if k in health_ids}
                        for uid in health_ids:
                            if uid not in live_by_id:
                                live_by_id[uid] = {
                                    "userId": uid,
                                    "displayName": uid,
                                    "username": "",
                                    "globalName": "",
                                    "nickname": "",
                                    "inSameVc": True,
                                    "sourcePriority": "vc_live",
                                }
                else:
                    live_by_id.clear()
            elif vc_connected_hint is None:
                return {
                    "ok": False,
                    "status": "bot_offline",
                    "note": "The Discord bot bridge is currently unreachable, so VC membership cannot be verified.",
                }

        if not vc_connected:
            return {
                "ok": False,
                "status": "not_in_vc",
                "targetName": target_name,
                "note": (
                    "Resonance is not connected to any Discord voice channel right now, "
                    f"so {target_name} cannot be reached in VC."
                ),
            }

        # Boost explicitly Discord-mentioned users ONLY if they are actually present in Resonance's VC
        if mentioned_users:
            for mu in mentioned_users:
                if not isinstance(mu, dict):
                    continue
                mu_id = str(mu.get("userId") or "").strip()
                if mu_id and mu_id in live_by_id:
                    live_by_id[mu_id]["sourcePriority"] = "mention"

        vc_candidates = list(live_by_id.values())
        if not vc_candidates:
            return {
                "ok": False,
                "status": "target_not_in_vc",
                "targetName": target_name,
                "vcChannelName": vc_channel_name,
                "note": (
                    f"{target_name} is not in the voice channel ({vc_channel_name or 'VC'} is currently empty)."
                ),
            }

        mention_id_match = re.fullmatch(r"<@!?(\d{15,22})>", target_name)
        if mention_id_match:
            target_uid = mention_id_match.group(1)
            exact_cand = live_by_id.get(target_uid)
            if exact_cand is not None:
                resolution = {"status": "matched", "match": exact_cand, "score": 1.0}
            else:
                resolution = {"status": "not_found", "candidates": []}
        else:
            resolution = rank_recipient_candidates(target_name, vc_candidates)

        if resolution.get("status") == "not_found":
            return {
                "ok": False,
                "status": "target_not_in_vc",
                "targetName": target_name,
                "vcChannelName": vc_channel_name,
                "note": (
                    f"{target_name} isn't in the voice channel ({vc_channel_name or 'VC'}) right now."
                ),
            }

        if resolution.get("status") == "ambiguous":
            cands = resolution.get("candidates") or []
            labels = [str(c.get("displayName") or c.get("userId") or "") for c in cands]
            return {
                "ok": False,
                "status": "ambiguous",
                "candidates": cands,
                "note": (
                    f"Multiple members in VC matched '{target_name}': {', '.join(labels)}. "
                    "Ask briefly which one they meant."
                ),
            }

        match = resolution["match"]
        target_uid = str(match["userId"])
        target_label = str(match.get("displayName") or target_name)

        # 2. Verify server-side TTS can actually speak into VC before waiting
        cfg = config_store.get()
        tts_adapter = get_tts_adapter(cfg)
        if not tts_adapter.speaks_server_side or tts_adapter.provider_name == "disabled":
            return {
                "ok": False,
                "status": "tts_disabled",
                "targetUserId": target_uid,
                "targetUserName": target_label,
                "note": "Server-side TTS is currently disabled, so I can't speak out loud in VC.",
            }

        telemetry.emit(
            "URGENT",
            f"Preparing live VC announcement for {target_label} in #{vc_channel_name or 'VC'} from {sender_user_name}",
            "INFO",
            {"targetUserId": target_uid, "senderUserId": str(sender_user_id)},
        )

        # 3. Brief pause check + serialized TTS speech under _delivery_lock
        async with self._delivery_lock:
            clear, reason = await self._wait_for_channel_silence(
                target_user_id=target_uid,
                join_delay_sec=0.0,
                silence_sec=1.2,
                max_wait_sec=6.0,
                min_initial_delay_sec=0.0,
                require_quiet_on_timeout=False,
            )
            if not clear:
                telemetry.emit(
                    "URGENT",
                    f"Aborted live VC announcement to {target_label}: {reason}",
                    "WARN",
                )
                status_code = "target_not_in_vc" if "target left VC" in reason else (
                    "not_in_vc" if "VC" in reason else "vc_busy"
                )
                return {
                    "ok": False,
                    "status": status_code,
                    "targetUserId": target_uid,
                    "targetUserName": target_label,
                    "vcChannelName": vc_channel_name,
                    "note": (
                        f"{target_label} left the voice channel before I could speak the message."
                        if status_code == "target_not_in_vc"
                        else (
                            "Voice channel playback stayed busy or unavailable — try again in a moment."
                            if status_code == "vc_busy"
                            else "Lost connection to the voice channel before speaking."
                        )
                    ),
                }

            spoken_text = await self._compose_live_announcement(
                target_user_id=target_uid,
                target_name=target_label,
                sender_name=sender_user_name,
                message=raw_message,
            )

            with ear_state._lock:
                ear_state.speaking_tts = True

            any_ok = False
            try:
                live_cfg = config_store.get()
                live_tts = get_tts_adapter(live_cfg)
                telemetry.emit(
                    "URGENT",
                    f"Speaking urgent VC relay to {target_label}: \"{spoken_text}\"",
                    "INFO",
                )
                any_ok = await dispatch_tts_text(
                    spoken_text,
                    tts_adapter=live_tts,
                    voice=live_cfg.tts_voice,
                    volume=live_cfg.tts_volume,
                    forward_tts_fn=self.forward_tts_fn,
                    google_api_tier=getattr(live_cfg, "google_api_tier", "paid"),
                )

                if any_ok and bot_client.base_url():
                    await asyncio.sleep(0.25)
                    drain_deadline = time.time() + 12.0
                    while time.time() < drain_deadline:
                        speaking = await bot_client.is_tts_speaking()
                        if speaking is not True:
                            break
                        await asyncio.sleep(0.2)
            except Exception as exc:
                telemetry.emit("TTS", f"Live VC announcement TTS failed: {exc}", "ERROR")
                any_ok = False
            finally:
                with ear_state._lock:
                    ear_state.speaking_tts = False

        if not any_ok:
            return {
                "ok": False,
                "status": "tts_failed",
                "targetUserId": target_uid,
                "targetUserName": target_label,
                "note": f"Tried to speak the message to {target_label} in VC, but TTS audio delivery failed.",
            }

        memory_store.add_turn(
            target_uid,
            "Resonance",
            "assistant",
            spoken_text,
            vc_channel_id or "default",
        )
        return {
            "ok": True,
            "status": "delivered",
            "targetUserId": target_uid,
            "targetUserName": target_label,
            "vcChannelName": vc_channel_name,
            "spokenText": spoken_text,
            "note": f"Spoke the message out loud to {target_label} in VC ({vc_channel_name or 'VC'}). Confirm briefly.",
        }

    async def _compose_spoken_greeting(
        self,
        target_user_id: str,
        target_name: str,
        items: List[Dict[str, Any]],
    ) -> str:
        cfg = config_store.get()

        if len(items) == 1:
            item = items[0]
            sender = item.get("sender_user_name", "Someone")
            msg = item.get("message", "")
            note_block = f'From {sender}: "{msg}"'
            multi_hint = "Deliver this message faithfully in 1 to 2 short spoken sentences."
        else:
            lines = [
                f'- From {item.get("sender_user_name", "Someone")}: "{item.get("message", "")}"'
                for item in items
            ]
            note_block = "\n".join(lines)
            multi_hint = "Combine all of these notes smoothly into 2 to 3 short spoken sentences, crediting each sender."

        prompt = (
            f"[{target_name}] just joined the Discord voice channel. "
            f"You have a queued voice greeting from their friends to relay out loud:\n"
            f"{note_block}\n\n"
            f"Greet {target_name} by name, clearly state who sent the message, relay their exact message faithfully "
            f"without lecturing or censoring friendly banter, and wrap up in your usual persona. "
            f"{multi_hint} Plain spoken text only — never use markdown, @ symbols, bullet points, emojis, or URLs."
        )

        user_ctx = user_context_provider.get_user_context(target_user_id, display_name=target_name)
        compiled_system = compile_system_prompt(cfg, user_context=user_ctx)

        spoken_text = ""
        try:
            adapter = get_chat_adapter(cfg)
            req = CanonicalRequest(
                messages=[
                    CanonicalMessage(role="system", content=compiled_system),
                    CanonicalMessage(role="user", content=prompt),
                ],
                model=cfg.llm_model,
                temperature=cfg.temperature,
                max_tokens=180,
            )
            parts: List[str] = []
            async for ev in adapter.stream_chat(req):
                if ev.type == "text" and ev.text:
                    parts.append(ev.text)
            spoken_text = "".join(parts).strip()
        except Exception as exc:
            telemetry.emit("LLM", f"Gratification phrasing fallback used: {exc}", "WARN")

        if _is_llm_refusal(spoken_text):
            if spoken_text:
                telemetry.emit("GRATIFICATION", "LLM declined banter phrasing; using direct spoken fallback", "DEBUG")
            spoken_text = _fallback_greeting_text(target_name, items)

        return spoken_text

    async def _deliver_batch(
        self,
        *,
        target_user_id: str,
        target_user_name: str,
        channel_id: str,
        channel_name: str,
        items: List[Dict[str, Any]],
    ) -> None:
        item_ids = [int(i["id"]) for i in items]
        try:
            cfg = config_store.get()
            tts_adapter = get_tts_adapter(cfg)
            if not tts_adapter.speaks_server_side or tts_adapter.provider_name == "disabled":
                telemetry.emit(
                    "GRATIFICATION",
                    f"Skipping VC greeting for {target_user_name} — server-side TTS is disabled",
                    "WARN",
                )
                self.store.revert_to_pending(item_ids)
                return

            join_delay = float(getattr(cfg, "gratification_join_delay_sec", 3.0) or 3.0)
            silence_sec = float(getattr(cfg, "gratification_silence_sec", 2.5) or 2.5)

            telemetry.emit(
                "GRATIFICATION",
                f"{target_user_name} joined #{channel_name or 'VC'} — waiting {join_delay:.1f}s + {silence_sec:.1f}s silence for {len(items)} queued greeting(s)",
                "INFO",
            )

            async with self._delivery_lock:
                clear, reason = await self._wait_for_channel_silence(
                    target_user_id=target_user_id,
                    join_delay_sec=join_delay,
                    silence_sec=silence_sec,
                )
                if not clear:
                    telemetry.emit(
                        "GRATIFICATION",
                        f"Deferred greeting(s) {item_ids} for {target_user_name} back to pending ({reason})",
                        "INFO",
                    )
                    self.store.revert_to_pending(item_ids)
                    return

                # Drop any items that an operator cancelled during the settle/silence wait
                active_items = self.store.filter_delivering(item_ids)
                if not active_items:
                    telemetry.emit(
                        "GRATIFICATION",
                        f"Skipped greeting(s) {item_ids} for {target_user_name} (cancelled before delivery)",
                        "INFO",
                    )
                    return
                active_ids = [int(i["id"]) for i in active_items]

                spoken_text = await self._compose_spoken_greeting(target_user_id, target_user_name, active_items)

                # Re-verify silence briefly after LLM generation (~0.5-1.5s) so nobody started talking mid-LLM
                recheck_deadline = time.time() + 15.0
                while time.time() < recheck_deadline:
                    with ear_state._lock:
                        tts_busy = ear_state.speaking_tts
                        last_voice_ts = ear_state.last_vc_voice_ts
                    quiet_for = time.time() - last_voice_ts if last_voice_ts > 0 else silence_sec
                    if (not tts_busy) and quiet_for >= min(silence_sec, 2.0):
                        break
                    await asyncio.sleep(0.25)

                # Final cancel check right before synthesizing TTS
                still_active = self.store.filter_delivering(active_ids)
                if not still_active:
                    return
                active_ids = [int(i["id"]) for i in still_active]

                telemetry.emit(
                    "GRATIFICATION",
                    f"Speaking greeting(s) {active_ids} to {target_user_name}: \"{spoken_text}\"",
                    "INFO",
                )

                with ear_state._lock:
                    ear_state.speaking_tts = True

                any_ok = False
                try:
                    # Re-read cfg in case profile/voice changed during wait
                    live_cfg = config_store.get()
                    live_tts = get_tts_adapter(live_cfg)
                    any_ok = await dispatch_tts_text(
                        spoken_text,
                        tts_adapter=live_tts,
                        voice=live_cfg.tts_voice,
                        volume=live_cfg.tts_volume,
                        forward_tts_fn=self.forward_tts_fn,
                        google_api_tier=getattr(live_cfg, "google_api_tier", "paid"),
                    )

                    # Wait briefly for Bot's audio mixer to finish playing before releasing lock
                    if any_ok and bot_client.base_url():
                        await asyncio.sleep(0.3)
                        drain_deadline = time.time() + 15.0
                        while time.time() < drain_deadline:
                            speaking = await bot_client.is_tts_speaking()
                            if speaking is not True:
                                break
                            await asyncio.sleep(0.25)
                except Exception as exc:
                    telemetry.emit("TTS", f"Gratification TTS failed: {exc}", "ERROR")
                    any_ok = False
                finally:
                    with ear_state._lock:
                        ear_state.speaking_tts = False

                if any_ok:
                    memory_store.add_turn(
                        target_user_id,
                        "Resonance",
                        "assistant",
                        spoken_text,
                        channel_id,
                    )
                    self.store.mark_delivered(active_ids, spoken_text, delivered_at_utc=self.clock.now_utc())
                else:
                    self.store.revert_to_pending(active_ids)
        except asyncio.CancelledError:
            self.store.revert_to_pending(item_ids)
            raise
        except Exception as exc:
            logger.exception("Gratification delivery failed for %s", target_user_name)
            telemetry.emit("GRATIFICATION", f"Delivery error for {target_user_name}: {exc}", "ERROR")
            self.store.revert_to_pending(item_ids)
        finally:
            self._active_targets.discard(target_user_id)


gratification_store = GratificationStore()
