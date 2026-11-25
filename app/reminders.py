import asyncio
import json
import logging
import socket
import sqlite3
import struct
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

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
from app.event_notifier import event_notifier
from app.memory import memory_store
from app.prompt_compiler import compile_system_prompt, user_context_provider
from app.telemetry import ear_state, telemetry
from app.utils import format_interval, format_local_dt, resolve_tz

logger = logging.getLogger("resonance-agent.reminders")

NTP_SERVERS = ("pool.ntp.org", "time.google.com", "time.cloudflare.com")
NTP_DELTA = 2208988800  # Seconds between 1900-01-01 and 1970-01-01


class NtpClock:
    """Tracks UTC time offset against external SNTP servers without requiring container root."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.offset_sec: float = 0.0
        self.last_sync_utc: float = 0.0
        self.last_server: Optional[str] = None

    def now_utc(self) -> float:
        with self._lock:
            return time.time() + self.offset_sec

    def _query_sntp_blocking(self, host: str, timeout: float = 2.5) -> float:
        packet = b"\x1b" + 47 * b"\0"
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            t1 = time.time()
            sock.sendto(packet, (host, 123))
            data, _ = sock.recvfrom(1024)
            t4 = time.time()

        if len(data) < 48:
            raise ValueError("Incomplete SNTP response")

        unpacked = struct.unpack("!12I", data[:48])
        rx_sec, rx_frac = unpacked[8], unpacked[9]
        tx_sec, tx_frac = unpacked[10], unpacked[11]

        t2 = (rx_sec - NTP_DELTA) + (rx_frac / 2**32)
        t3 = (tx_sec - NTP_DELTA) + (tx_frac / 2**32)
        offset = ((t2 - t1) + (t3 - t4)) / 2.0
        return offset

    async def sync(self) -> bool:
        for server in NTP_SERVERS:
            try:
                offset = await asyncio.to_thread(self._query_sntp_blocking, server)
                with self._lock:
                    self.offset_sec = round(offset, 4)
                    self.last_sync_utc = time.time()
                    self.last_server = server
                telemetry.emit(
                    "SYSTEM",
                    f"NTP clock synced via {server} (offset={self.offset_sec:+.3f}s)",
                    "DEBUG",
                )
                return True
            except Exception:
                continue
        telemetry.emit("SYSTEM", "NTP sync unreachable; using container system UTC clock", "WARN")
        return False


class ReminderStore:
    """SQLite-backed reminder persistence sharing agent_memory.db."""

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
                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    user_name TEXT NOT NULL,
                    channel_id TEXT NOT NULL DEFAULT 'default',
                    task TEXT NOT NULL,
                    due_at_utc REAL NOT NULL,
                    repeat_interval_sec INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at_utc REAL NOT NULL,
                    fired_at_utc REAL,
                    webhook_sent INTEGER NOT NULL DEFAULT 0,
                    delivery_mode TEXT NOT NULL DEFAULT 'voice_and_webhook',
                    guild_id TEXT,
                    source_channel_id TEXT,
                    source_message_id TEXT,
                    message_url TEXT,
                    message_author_id TEXT,
                    message_author_name TEXT,
                    message_excerpt TEXT,
                    mention_targets_json TEXT
                )
                """
            )
            existing_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(reminders)").fetchall()
            }
            migrations = (
                ("delivery_mode", "TEXT NOT NULL DEFAULT 'voice_and_webhook'"),
                ("guild_id", "TEXT"),
                ("source_channel_id", "TEXT"),
                ("source_message_id", "TEXT"),
                ("message_url", "TEXT"),
                ("message_author_id", "TEXT"),
                ("message_author_name", "TEXT"),
                ("message_excerpt", "TEXT"),
                ("mention_targets_json", "TEXT"),
            )
            for col_name, col_def in migrations:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE reminders ADD COLUMN {col_name} {col_def}")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_reminders_status_due ON reminders(status, due_at_utc)"
            )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
        item = dict(row)
        raw_targets = item.get("mention_targets_json")
        parsed_targets: Dict[str, Any] = {}
        if isinstance(raw_targets, str) and raw_targets.strip():
            try:
                loaded = json.loads(raw_targets)
                if isinstance(loaded, dict):
                    parsed_targets = loaded
            except Exception:
                parsed_targets = {}
        item["mention_targets"] = parsed_targets
        if not item.get("delivery_mode"):
            item["delivery_mode"] = "voice_and_webhook"
        return item

    def create(
        self,
        user_id: str,
        user_name: str,
        task: str,
        due_at_utc: float,
        channel_id: str = "default",
        repeat_interval_sec: Optional[int] = None,
        created_at_utc: Optional[float] = None,
        *,
        delivery_mode: str = "voice_and_webhook",
        guild_id: Optional[str] = None,
        source_channel_id: Optional[str] = None,
        source_message_id: Optional[str] = None,
        message_url: Optional[str] = None,
        message_author_id: Optional[str] = None,
        message_author_name: Optional[str] = None,
        message_excerpt: Optional[str] = None,
        mention_targets: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = created_at_utc or time.time()
        repeat_val = int(repeat_interval_sec) if repeat_interval_sec and repeat_interval_sec > 0 else None
        mode = (delivery_mode or "voice_and_webhook").strip() or "voice_and_webhook"
        targets_json = json.dumps(mention_targets) if isinstance(mention_targets, dict) and mention_targets else None
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO reminders (
                    user_id, user_name, channel_id, task, due_at_utc,
                    repeat_interval_sec, status, created_at_utc, webhook_sent,
                    delivery_mode, guild_id, source_channel_id, source_message_id,
                    message_url, message_author_id, message_author_name,
                    message_excerpt, mention_targets_json
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    user_name,
                    channel_id,
                    task.strip(),
                    float(due_at_utc),
                    repeat_val,
                    float(now),
                    mode,
                    guild_id,
                    source_channel_id,
                    source_message_id,
                    message_url,
                    message_author_id,
                    message_author_name,
                    message_excerpt,
                    targets_json,
                ),
            )
            rid = cur.lastrowid
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (rid,)).fetchone()
        return self._row_to_dict(row)

    def list_active(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if user_id:
                rows = conn.execute(
                    """
                    SELECT * FROM reminders
                    WHERE status IN ('pending', 'waiting_for_vc') AND user_id = ?
                    ORDER BY due_at_utc ASC
                    """,
                    (user_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM reminders
                    WHERE status IN ('pending', 'waiting_for_vc')
                    ORDER BY due_at_utc ASC
                    """
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def list_all(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM reminders ORDER BY due_at_utc DESC LIMIT ?",
                (max(1, min(limit, 1000)),),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def claim_due(self, now_utc: float) -> List[Dict[str, Any]]:
        """Atomically claims due 'pending' reminders so crashes never cause duplicate triggers."""
        claimed: List[Dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM reminders
                WHERE status = 'pending' AND due_at_utc <= ?
                ORDER BY due_at_utc ASC
                """,
                (now_utc,),
            ).fetchall()

            for r in rows:
                item = self._row_to_dict(r)
                repeat_sec = item.get("repeat_interval_sec")
                delivery_mode = item.get("delivery_mode") or "voice_and_webhook"
                if repeat_sec and int(repeat_sec) > 0:
                    step = int(repeat_sec)
                    next_due = float(item["due_at_utc"]) + step
                    while next_due <= now_utc:
                        next_due += step
                    conn.execute(
                        "UPDATE reminders SET due_at_utc = ?, fired_at_utc = ? WHERE id = ?",
                        (next_due, now_utc, item["id"]),
                    )
                    item["next_due_at_utc"] = next_due
                elif delivery_mode in ("channel_reply", "dm_private"):
                    conn.execute(
                        "UPDATE reminders SET status = 'fired', fired_at_utc = ? WHERE id = ?",
                        (now_utc, item["id"]),
                    )
                    item["status"] = "fired"
                    item["fired_at_utc"] = now_utc
                else:
                    conn.execute(
                        "UPDATE reminders SET status = 'waiting_for_vc', fired_at_utc = ? WHERE id = ?",
                        (now_utc, item["id"]),
                    )
                    item["status"] = "waiting_for_vc"
                    item["fired_at_utc"] = now_utc
                claimed.append(item)
        return claimed

    def fetch_waiting_for_vc(self, now_utc: float, max_age_hours: int = 24) -> List[Dict[str, Any]]:
        max_age_sec = max(1, int(max_age_hours)) * 3600
        with self._lock, self._connect() as conn:
            # Expire stale voice catch-ups beyond the configured catch-up window
            conn.execute(
                """
                UPDATE reminders SET status = 'fired'
                WHERE status = 'waiting_for_vc' AND fired_at_utc IS NOT NULL AND fired_at_utc < ?
                """,
                (now_utc - max_age_sec,),
            )
            rows = conn.execute(
                """
                SELECT * FROM reminders
                WHERE status = 'waiting_for_vc'
                ORDER BY due_at_utc ASC
                """
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def mark_fired(self, reminder_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE reminders SET status = 'fired' WHERE id = ? AND status = 'waiting_for_vc'",
                (reminder_id,),
            )

    def mark_webhook_sent(self, reminder_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE reminders SET webhook_sent = 1 WHERE id = ?", (reminder_id,))

    def cancel(
        self,
        reminder_id: Optional[int] = None,
        query: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        cancelled: List[Dict[str, Any]] = []
        with self._lock, self._connect() as conn:
            if reminder_id is not None:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE id = ? AND status IN ('pending', 'waiting_for_vc')",
                    (int(reminder_id),),
                ).fetchall()
            elif query:
                like = f"%{query.strip()}%"
                if user_id:
                    rows = conn.execute(
                        """
                        SELECT * FROM reminders
                        WHERE status IN ('pending', 'waiting_for_vc') AND user_id = ? AND task LIKE ?
                        ORDER BY due_at_utc ASC
                        """,
                        (user_id, like),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT * FROM reminders
                        WHERE status IN ('pending', 'waiting_for_vc') AND task LIKE ?
                        ORDER BY due_at_utc ASC
                        """,
                        (like,),
                    ).fetchall()
            else:
                return []

            for r in rows:
                conn.execute("UPDATE reminders SET status = 'cancelled' WHERE id = ?", (r["id"],))
                cancelled.append(self._row_to_dict(r))
        return cancelled


REMINDER_TOOL_SCHEMAS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "set_reminder",
            "description": (
                "Schedule a persistent spoken and Discord-channel reminder for a user at a specific date/time, "
                "optionally repeating. Convert relative phrases like 'in 20 mins' or 'next Tuesday at 8pm' into "
                "an exact ISO-8601 timestamp using the current local date and time from the system prompt."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "What to remind the user about (e.g., 'Go back and pick up the KO'd dino').",
                    },
                    "trigger_iso": {
                        "type": "string",
                        "description": "Exact target date/time in ISO-8601 format with local offset, e.g. '2026-11-17T10:04:00+10:00'.",
                    },
                    "repeat_every_seconds": {
                        "type": "integer",
                        "description": "Optional repeat interval in seconds (e.g. 86400 for daily, 604800 for weekly). Omit for one-time reminders.",
                    },
                },
                "required": ["task", "trigger_iso"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_reminders",
            "description": "List all active scheduled reminders so you can tell the user what timers they have set.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_reminder",
            "description": "Cancel an active scheduled reminder by its numeric ID or by a keyword matching the task.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reminder_id": {
                        "type": "integer",
                        "description": "Numeric reminder ID if known.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Keyword from the reminder task to cancel (e.g. 'dino', 'ARK').",
                    },
                },
            },
        },
    },
]


class ReminderScheduler:
    """Background worker that syncs NTP time, dispatches webhooks, and speaks due reminders in VC."""

    def __init__(
        self,
        store: ReminderStore,
        clock: NtpClock,
        forward_tts_fn: Callable[[bytes, str, float], Awaitable[Tuple[bool, str]]],
    ) -> None:
        self.store = store
        self.clock = clock
        self.forward_tts_fn = forward_tts_fn
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._last_ntp_sync: float = 0.0

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="resonance-reminder-scheduler")
        telemetry.emit("REMINDER", "Reminder scheduler started (SQLite + NTP)", "INFO")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def parse_iso_to_utc(self, trigger_iso: str, tz_name: str) -> float:
        cleaned = trigger_iso.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=resolve_tz(tz_name))
        return dt.astimezone(timezone.utc).timestamp()

    def execute_tool(
        self,
        tool_name: str,
        args: Dict[str, Any],
        user_id: str,
        user_name: str,
        channel_id: str,
        delivery_context: Optional[Dict[str, Any]] = None,
    ) -> str:
        cfg = config_store.get()
        now_utc = self.clock.now_utc()

        if tool_name == "set_reminder":
            task = str(args.get("task", "")).strip()
            trigger_iso = str(args.get("trigger_iso", "")).strip()
            repeat_sec = args.get("repeat_every_seconds")
            if not task or not trigger_iso:
                return "Error: Both 'task' and 'trigger_iso' are required."
            try:
                due_utc = self.parse_iso_to_utc(trigger_iso, cfg.timezone)
            except Exception as exc:
                return f"Error: Could not parse timestamp '{trigger_iso}' ({exc}). Provide valid ISO-8601."

            if due_utc < (now_utc - 10):
                return (
                    f"Error: Target time {format_local_dt(due_utc, cfg.timezone)} is already in the past "
                    f"(current time is {format_local_dt(now_utc, cfg.timezone)})."
                )

            ctx = delivery_context if isinstance(delivery_context, dict) else {}
            src_ch = str(ctx.get("sourceChannelId") or "").strip()
            src_msg = str(ctx.get("sourceMessageId") or "").strip()
            if src_ch.isdigit() and src_msg.isdigit():
                clean_uid = str(user_id or "").strip()
                mention_targets = {
                    "userIds": [clean_uid] if clean_uid.isdigit() else [],
                    "roleIds": [],
                    "mentionHere": False,
                    "labels": [user_name] if user_name else [],
                }
                row = self.store.create(
                    user_id=user_id,
                    user_name=user_name,
                    task=task,
                    due_at_utc=due_utc,
                    channel_id=src_ch,
                    repeat_interval_sec=int(repeat_sec) if repeat_sec else None,
                    created_at_utc=now_utc,
                    delivery_mode="channel_reply",
                    guild_id=str(ctx.get("guildId") or "").strip() or None,
                    source_channel_id=src_ch,
                    source_message_id=src_msg,
                    message_url=str(ctx.get("messageUrl") or "").strip() or None,
                    message_author_id=clean_uid or None,
                    message_author_name=user_name or None,
                    message_excerpt=str(ctx.get("messageExcerpt") or "").strip()[:300] or None,
                    mention_targets=mention_targets,
                )
            else:
                row = self.store.create(
                    user_id=user_id,
                    user_name=user_name,
                    task=task,
                    due_at_utc=due_utc,
                    channel_id=channel_id,
                    repeat_interval_sec=int(repeat_sec) if repeat_sec else None,
                    created_at_utc=now_utc,
                )
            when_str = format_local_dt(row["due_at_utc"], cfg.timezone)
            rep_str = format_interval(row.get("repeat_interval_sec"))
            telemetry.emit(
                "REMINDER",
                f"Reminder #{row['id']} set for {user_name}: '{task}' at {when_str} ({rep_str})",
                "INFO",
            )
            return (
                f"Reminder #{row['id']} confirmed for {user_name}: '{task}' scheduled for {when_str} "
                f"({rep_str}). Confirm this briefly in character."
            )

        if tool_name == "list_reminders":
            items = self.store.list_active()
            if not items:
                return "There are currently zero active reminders scheduled."
            lines = []
            for item in items:
                when_str = format_local_dt(item["due_at_utc"], cfg.timezone)
                rep_str = format_interval(item.get("repeat_interval_sec"))
                status_tag = " [Waiting for VC join]" if item["status"] == "waiting_for_vc" else ""
                lines.append(f"#{item['id']} ({item['user_name']}): '{item['task']}' -> {when_str} ({rep_str}){status_tag}")
            return "Active reminders:\n" + "\n".join(lines)

        if tool_name == "cancel_reminder":
            rid = args.get("reminder_id")
            query = args.get("query")
            cancelled = self.store.cancel(
                reminder_id=int(rid) if rid is not None else None,
                query=str(query) if query else None,
            )
            if not cancelled:
                return "No matching active reminder was found to cancel."
            desc = ", ".join(f"#{c['id']} ('{c['task']}')" for c in cancelled)
            telemetry.emit("REMINDER", f"Cancelled reminder(s): {desc}", "INFO")
            return f"Cancelled reminder(s): {desc}. Confirm this briefly in character."

        return f"Unknown reminder tool: {tool_name}"

    async def _is_bot_in_vc(self) -> bool:
        return await bot_client.is_in_vc()

    async def _speak_reminder_in_vc(self, item: Dict[str, Any], delayed_join: bool = False) -> bool:
        cfg = config_store.get()
        tts_adapter = get_tts_adapter(cfg)
        if not tts_adapter.speaks_server_side or tts_adapter.provider_name == "disabled":
            return False

        # Wait briefly if Res is currently speaking so we don't overlap her own audio
        wait_deadline = time.time() + 15.0
        while ear_state.speaking_tts and time.time() < wait_deadline:
            await asyncio.sleep(0.35)

        user_name = item.get("user_name", "User")
        task = item["task"]
        delivery_mode = item.get("delivery_mode") or "voice_and_webhook"
        if delivery_mode == "dm_private":
            return False

        delay_hint = (
            "They weren't in the voice channel when the timer originally went off, and they just joined now. "
            if delayed_join
            else "The timer just went off right now. "
        )

        if delivery_mode == "channel_reply":
            targets = item.get("mention_targets") or {}
            labels = [str(x).strip() for x in (targets.get("labels") or []) if str(x).strip()]
            if targets.get("mentionHere") and "everyone in the channel" not in labels:
                labels.append("everyone in the channel")
            audience = ", ".join(labels) if labels else user_name
            msg_author = (item.get("message_author_name") or "").strip()
            msg_excerpt = (item.get("message_excerpt") or "").strip()
            context_lines = [f"A Discord message reminder set by [{user_name}] for [{audience}] just triggered."]
            if msg_author and msg_excerpt:
                context_lines.append(f'Original Discord message by {msg_author}: "{msg_excerpt}"')
            elif msg_excerpt:
                context_lines.append(f'Original Discord message: "{msg_excerpt}"')
            context_lines.append(f'Reminder note/task: "{task}"')
            context_lines.append(
                f"Mention that you just replied to that message in Discord, and announce the reminder out loud to {audience} "
                "in your usual persona in 1 to 2 punchy spoken sentences. Never read out numeric IDs, markdown, emojis, or URLs."
            )
            prompt = "\n".join(context_lines)
        else:
            prompt = (
                f"A scheduled reminder for [{user_name}] has triggered.\n"
                f"Reminder task: \"{task}\"\n"
                f"{delay_hint}"
                f"Announce this reminder out loud to {user_name} in your usual persona in 1 to 2 punchy spoken sentences. "
                "Never use markdown, bullet points, emojis, or URLs."
            )

        rem_user_id = str(item.get("user_id") or "")
        user_ctx = (
            user_context_provider.get_user_context(rem_user_id, display_name=user_name)
            if rem_user_id
            else None
        )
        compiled_system = compile_system_prompt(
            cfg,
            user_context=user_ctx,
        )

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
                max_tokens=140,
            )
            parts: List[str] = []
            async for ev in adapter.stream_chat(req):
                if ev.type == "text" and ev.text:
                    parts.append(ev.text)
            spoken_text = "".join(parts).strip()
        except Exception as exc:
            telemetry.emit("LLM", f"Reminder phrasing fallback used: {exc}", "WARN")

        if not spoken_text:
            spoken_text = f"Hey {user_name}, reminder: {task}."

        # Record in conversation memory so follow-up voice replies have context
        memory_store.add_turn(
            str(item.get("user_id", "reminder")),
            "Resonance",
            "assistant",
            spoken_text,
            str(item.get("channel_id", "default")),
        )

        telemetry.emit(
            "TTS",
            f"Speaking Reminder #{item['id']} to {user_name}: \"{spoken_text}\"",
            "INFO",
        )

        with ear_state._lock:
            ear_state.speaking_tts = True

        try:
            return await dispatch_tts_text(
                spoken_text,
                tts_adapter=tts_adapter,
                voice=cfg.tts_voice,
                volume=cfg.tts_volume,
                forward_tts_fn=self.forward_tts_fn,
                google_api_tier=getattr(cfg, "google_api_tier", "paid"),
            )
        except Exception as exc:
            telemetry.emit("TTS", f"Reminder TTS failed: {exc}", "ERROR")
            return False
        finally:
            with ear_state._lock:
                ear_state.speaking_tts = False

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                # Re-sync NTP clock on boot and every 60 minutes
                if (time.time() - self._last_ntp_sync) >= 3600:
                    await self.clock.sync()
                    self._last_ntp_sync = time.time()

                now_utc = self.clock.now_utc()
                due_items = self.store.claim_due(now_utc)
                catchup_hours = config_store.get().reminder_vc_catchup_hours
                waiting_items = self.store.fetch_waiting_for_vc(now_utc, max_age_hours=catchup_hours)

                if due_items or waiting_items:
                    in_vc = await self._is_bot_in_vc()

                    for item in due_items:
                        telemetry.emit(
                            "REMINDER",
                            f"Triggered reminder #{item['id']} for {item.get('user_name', 'User')}: '{item['task']}'",
                            "INFO",
                        )
                        delivery_mode = item.get("delivery_mode") or "voice_and_webhook"
                        spoken_ok = False
                        if in_vc and delivery_mode != "dm_private":
                            spoken_ok = await self._speak_reminder_in_vc(item, delayed_join=False)
                            if (
                                spoken_ok
                                and not item.get("repeat_interval_sec")
                                and delivery_mode == "voice_and_webhook"
                            ):
                                self.store.mark_fired(item["id"])
                        if not item.get("webhook_sent"):
                            event_notifier.emit_reminder_due(item, vc_spoken_live=spoken_ok)
                            self.store.mark_webhook_sent(item["id"])

                    if in_vc and waiting_items:
                        # Avoid double-speaking items that were just claimed in this exact tick
                        just_claimed_ids = {d["id"] for d in due_items}
                        for w_item in waiting_items:
                            if w_item["id"] in just_claimed_ids:
                                continue
                            spoken_ok = await self._speak_reminder_in_vc(w_item, delayed_join=True)
                            if spoken_ok:
                                self.store.mark_fired(w_item["id"])

            except Exception as exc:
                logger.exception("Reminder scheduler tick error")
                telemetry.emit("REMINDER", f"Reminder scheduler error: {exc}", "ERROR")

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass


ntp_clock = NtpClock()
reminder_store = ReminderStore()