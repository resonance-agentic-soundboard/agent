import asyncio
import logging
from typing import Any, Dict, Optional
import httpx

from app.bot_client import bot_client
from app.config import config_store
from app.telemetry import telemetry
from app.utils import format_interval, format_local_dt

logger = logging.getLogger("resonance-event-notifier")


class EventNotifier:
    """
    Platform-agnostic event notification emitter for Resonance Agent.
    Forwards reminders and conversation transcripts to the configured Bot I/O relay (:8443)
    via standard JSON events, keeping the Agent pure AI/memory/scheduling without
    platform-specific webhook or formatting knowledge.
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=300)
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        if self._task is None or self._task.done():
            try:
                loop = asyncio.get_running_loop()
                self._task = loop.create_task(self._worker())
            except RuntimeError:
                pass

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def emit_reminder_due(
        self,
        item: Dict[str, Any],
        vc_spoken_live: bool,
    ) -> None:
        if not bot_client.base_url():
            return

        cfg = config_store.get()
        due_utc = item.get("due_at_utc")
        repeat_sec = item.get("repeat_interval_sec")
        formatted_due = format_local_dt(float(due_utc), cfg.timezone) if due_utc is not None else "Now"
        repeat_label = format_interval(int(repeat_sec)) if repeat_sec and int(repeat_sec) > 0 else ""

        payload = {
            "event": "reminder.due",
            "data": {
                "id": item.get("id"),
                "task": item.get("task", ""),
                "userId": str(item.get("user_id", "")),
                "userName": item.get("user_name", "User"),
                "dueAt": formatted_due,
                "dueAtUtc": due_utc,
                "nextDueAt": item.get("next_due_at_utc"),
                "repeat": repeat_label,
                "repeatIntervalSec": repeat_sec,
                "vcSpokenLive": vc_spoken_live,
                "deliveryMode": item.get("delivery_mode") or "voice_and_webhook",
                "guildId": str(item.get("guild_id") or ""),
                "sourceChannelId": str(item.get("source_channel_id") or ""),
                "sourceMessageId": str(item.get("source_message_id") or ""),
                "messageUrl": str(item.get("message_url") or ""),
                "messageAuthorId": str(item.get("message_author_id") or ""),
                "messageAuthorName": str(item.get("message_author_name") or ""),
                "messageExcerpt": str(item.get("message_excerpt") or ""),
                "mentionTargets": item.get("mention_targets") or {},
            },
        }
        self._enqueue(payload)

    def emit_transcript(
        self,
        msg_type: str,
        user_name: str,
        text: str,
        is_awake: bool = True,
        avatar_url: str = "",
        user_id: str = "",
        detail: str = "",
    ) -> None:
        if not bot_client.base_url():
            return

        payload = {
            "event": "transcript",
            "data": {
                "type": msg_type,
                "userName": user_name,
                "userId": str(user_id) if user_id else "",
                "avatarUrl": avatar_url,
                "text": text,
                "isAwake": is_awake,
                "detail": detail,
            },
        }
        self._enqueue(payload)

    def emit_mute_change(
        self,
        muted: bool,
        actor: str = "",
    ) -> None:
        if not bot_client.base_url():
            return

        payload = {
            "event": "transcript",
            "data": {
                "type": "mute_change",
                "userName": "Resonance",
                "text": "",
                "muted": bool(muted),
                "actor": actor,
            },
        }
        self._enqueue(payload)

    def emit_character_change(
        self,
        character_name: str,
        *,
        nickname: str = "",
        actor: str = "",
        previous_name: str = "",
    ) -> None:
        if not bot_client.base_url():
            return

        payload = {
            "event": "transcript",
            "data": {
                "type": "character_change",
                "userName": "Resonance",
                "text": "",
                "characterName": character_name,
                "nickname": nickname,
                "previousName": previous_name,
                "actor": actor,
            },
        }
        self._enqueue(payload)

    def emit_observer_change(
        self,
        enabled: bool,
        *,
        actor: str = "",
        source: str = "",
    ) -> None:
        if not bot_client.base_url():
            return

        payload = {
            "event": "transcript",
            "data": {
                "type": "observer_change",
                "userName": "Resonance",
                "text": "",
                "enabled": bool(enabled),
                "actor": actor,
                "source": source,
            },
        }
        self._enqueue(payload)

    async def flush(self, timeout: float = 2.0) -> None:
        """Waits briefly until queued notifications finish sending (used before identity handoff)."""
        if self._task is None or self._task.done():
            return
        try:
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

    def _enqueue(self, payload: Dict[str, Any]) -> None:
        self.start()
        if self._queue.full():
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except asyncio.QueueEmpty:
                pass
        try:
            self._queue.put_nowait(payload)
        except asyncio.QueueFull:
            pass

    async def _worker(self) -> None:
        async with httpx.AsyncClient(timeout=6.0) as client:
            while True:
                payload = await self._queue.get()
                try:
                    if not bot_client.base_url():
                        continue

                    for _attempt in range(2):
                        try:
                            resp = await bot_client.post_notify(payload, client=client)
                            if resp is None or resp.status_code in (200, 204):
                                break
                            if resp.status_code == 429:
                                await asyncio.sleep(1.0)
                                continue
                            telemetry.emit(
                                "SYSTEM",
                                f"Event relay HTTP {resp.status_code}: {resp.text[:120]}",
                                "WARN",
                            )
                            break
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            telemetry.emit("SYSTEM", f"Event relay error: {exc}", "DEBUG")
                            break

                    await asyncio.sleep(0.2)
                finally:
                    self._queue.task_done()


event_notifier = EventNotifier()
