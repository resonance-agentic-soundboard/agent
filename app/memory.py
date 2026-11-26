import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.db import DB_PATH, connect_db

_SWITCH_REFUSAL_RE = re.compile(
    r"(?:"
    r"\bcharacter\s+(?:change|switch|swap)s?\s+(?:isn['’]?t|is\s+not|are\s+not|aren['’]?t)\s+possible\b"
    r"|\b(?:can['’]?t|cannot|can\s+not|unable\s+to|won['’]?t)\s+(?:change|switch|swap)\s+(?:my|the)?\s*(?:character|profile|persona)\b"
    r"|\byou(?:['’]?re|\s+are)\s+stuck\s+with\s+me\b"
    r")",
    re.IGNORECASE,
)


def is_switch_refusal_text(text: str) -> bool:
    return bool(text and _SWITCH_REFUSAL_RE.search(text))


class UserMemoryStore:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        self._db_path = db_path
        self._lock = threading.Lock()
        self._last_handoff: Optional[Tuple[float, str, str]] = None
        self._delegate: Any = None
        self._init_db()

    def set_delegate(self, backend: Any) -> None:
        with self._lock:
            self._delegate = backend

    def get_delegate(self) -> Any:
        with self._lock:
            return self._delegate

    def _connect(self) -> sqlite3.Connection:
        return connect_db(self._db_path)

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    user_name TEXT NOT NULL,
                    channel_id TEXT DEFAULT 'default',
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    is_ambient INTEGER DEFAULT 0,
                    timestamp REAL NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_user_ts ON user_turns(user_id, timestamp)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_channel_ts ON user_turns(channel_id, timestamp)"
            )

    def add_turn(
        self,
        user_id: str,
        user_name: str,
        role: str,
        content: str,
        channel_id: str = "default",
        is_ambient: bool = False,
    ) -> None:
        if self._delegate is not None:
            self._delegate.add_turn(
                user_id,
                user_name,
                role,
                content,
                channel_id=channel_id,
                is_ambient=is_ambient,
            )
            return
        if not content.strip():
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_turns (user_id, user_name, channel_id, role, content, is_ambient, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, user_name, channel_id, role, content.strip(), int(is_ambient), time.time()),
            )

    def extract_user_history(
        self, user_id: str, limit_n: int, ttl_minutes: int
    ) -> List[Dict[str, Any]]:
        if self._delegate is not None:
            return self._delegate.extract_user_history(user_id, limit_n, ttl_minutes)
        if limit_n <= 0:
            return []
        cutoff = time.time() - (ttl_minutes * 60)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, user_id, user_name, role, content, timestamp
                FROM user_turns
                WHERE user_id = ? AND is_ambient = 0 AND timestamp >= ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (user_id, cutoff, limit_n),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def extract_ambient_context(
        self, exclude_user_id: str, limit_m: int, ttl_minutes: int = 10
    ) -> List[Dict[str, Any]]:
        if self._delegate is not None:
            return self._delegate.extract_ambient_context(exclude_user_id, limit_m, ttl_minutes)
        if limit_m <= 0:
            return []
        cutoff = time.time() - (ttl_minutes * 60)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_name, content, timestamp
                FROM user_turns
                WHERE user_id != ? AND role != 'system' AND timestamp >= ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (exclude_user_id, cutoff, limit_m),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def extract_room_transcript(
        self,
        channel_id: str = "default",
        limit_n: int = 12,
        window_sec: float = 90.0,
    ) -> List[Dict[str, Any]]:
        """Returns chronological recent utterances across all speakers in a channel."""
        if self._delegate is not None:
            return self._delegate.extract_room_transcript(channel_id, limit_n, window_sec)
        if limit_n <= 0:
            return []
        cutoff = time.time() - max(1.0, float(window_sec))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, user_id, user_name, channel_id, role, content, is_ambient, timestamp
                FROM user_turns
                WHERE channel_id = ? AND timestamp >= ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (channel_id, cutoff, limit_n),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def list_users(self) -> List[Dict[str, Any]]:
        if self._delegate is not None:
            return self._delegate.list_users()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT user_id,
                       MAX(user_name) AS user_name,
                       COUNT(*) AS turn_count,
                       MAX(timestamp) AS last_active
                FROM user_turns
                WHERE is_ambient = 0 AND role != 'system'
                GROUP BY user_id
                ORDER BY last_active DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_all_for_user(self, user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
        if self._delegate is not None:
            return self._delegate.get_all_for_user(user_id, limit)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, user_id, user_name, role, content, timestamp
                FROM user_turns
                WHERE user_id = ? AND is_ambient = 0 AND role != 'system'
                ORDER BY id DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def clear_stale_switch_refusals(
        self,
        *,
        user_id: str = "",
        channel_id: str = "",
        lookback_hours: int = 24,
    ) -> int:
        """Removes recent assistant turns claiming character switching isn't possible."""
        if self._delegate is not None:
            return self._delegate.clear_stale_switch_refusals(
                user_id=user_id, channel_id=channel_id, lookback_hours=lookback_hours
            )
        cutoff = time.time() - max(1, lookback_hours) * 3600
        deleted = 0
        with self._lock, self._connect() as conn:
            if user_id and channel_id:
                rows = conn.execute(
                    """
                    SELECT id, content FROM user_turns
                    WHERE role = 'assistant' AND timestamp >= ?
                      AND (user_id = ? OR channel_id = ?)
                    """,
                    (cutoff, user_id, channel_id),
                ).fetchall()
            elif user_id:
                rows = conn.execute(
                    """
                    SELECT id, content FROM user_turns
                    WHERE role = 'assistant' AND timestamp >= ? AND user_id = ?
                    """,
                    (cutoff, user_id),
                ).fetchall()
            elif channel_id:
                rows = conn.execute(
                    """
                    SELECT id, content FROM user_turns
                    WHERE role = 'assistant' AND timestamp >= ? AND channel_id = ?
                    """,
                    (cutoff, channel_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, content FROM user_turns
                    WHERE role = 'assistant' AND timestamp >= ?
                    """,
                    (cutoff,),
                ).fetchall()

            stale_ids = [r["id"] for r in rows if is_switch_refusal_text(r["content"])]
            if stale_ids:
                placeholders = ",".join("?" for _ in stale_ids)
                cur = conn.execute(f"DELETE FROM user_turns WHERE id IN ({placeholders})", stale_ids)
                deleted = cur.rowcount
        return deleted

    def record_character_handoff(
        self,
        *,
        from_name: str,
        to_name: str,
        actor: str = "",
        user_id: str = "",
        channel_id: str = "default",
    ) -> Tuple[str, int]:
        """Purges stale switch-refusal turns and tags the character transition cleanly in short-term memory."""
        if self._delegate is not None:
            return self._delegate.record_character_handoff(
                from_name=from_name,
                to_name=to_name,
                actor=actor,
                user_id=user_id,
                channel_id=channel_id,
            )
        purged = self.clear_stale_switch_refusals(user_id=user_id, channel_id=channel_id)
        by_clause = f" (requested by {actor})" if actor else ""
        marker = (
            f"[Character handoff: {from_name} signed off and handed the voice channel over to {to_name}"
            f"{by_clause}. Continue strictly in character as {to_name}.]"
        )
        now = time.time()
        with self._lock, self._connect() as conn:
            self._last_handoff = (now, channel_id or "default", marker)
            if user_id:
                conn.execute(
                    """
                    INSERT INTO user_turns (user_id, user_name, channel_id, role, content, is_ambient, timestamp)
                    VALUES (?, ?, ?, ?, ?, 0, ?)
                    """,
                    (user_id, "System", channel_id or "default", "system", marker, now),
                )
        return marker, purged

    def get_recent_handoff_note(self, channel_id: str = "default", max_age_sec: float = 180.0) -> str:
        if self._delegate is not None:
            return self._delegate.get_recent_handoff_note(channel_id, max_age_sec)
        with self._lock:
            entry = self._last_handoff
        if not entry:
            return ""
        ts, handoff_ch, marker = entry
        if (time.time() - ts) > max_age_sec:
            return ""
        if channel_id and handoff_ch and channel_id != handoff_ch and handoff_ch != "default":
            return ""
        return marker

    def clear_user(self, user_id: str) -> int:
        if self._delegate is not None:
            return self._delegate.clear_user(user_id)
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM user_turns WHERE user_id = ?", (user_id,))
            return cur.rowcount

    def clear_all(self) -> int:
        if self._delegate is not None:
            return self._delegate.clear_all()
        with self._lock, self._connect() as conn:
            self._last_handoff = None
            cur = conn.execute("DELETE FROM user_turns")
            return cur.rowcount


memory_store = UserMemoryStore(DB_PATH)