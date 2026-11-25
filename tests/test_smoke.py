import base64
import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parents[1]
if str(MODULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MODULE_ROOT))

# Ensure test imports never touch ./data in the repository tree
_TEST_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", _TEST_TMP.name)

HAS_PYDANTIC = importlib.util.find_spec("pydantic") is not None
HAS_FASTAPI = importlib.util.find_spec("fastapi") is not None

from app.avatars import (  # noqa: E402
    copy_avatar_file,
    decode_image_data_uri,
    detect_image_ext,
    read_avatar_data_uri,
    save_avatar_file,
)
from app.phrase_matcher import (  # noqa: E402
    is_ignorable_overlap_filler,
    match_sleep_phrase,
    match_wake_phrase,
    normalize_phrase,
)
from app.speech_tracker import UserSpeechTracker  # noqa: E402


class TestAgentPhraseMatcher(unittest.TestCase):
    def test_wake_and_sleep_matching(self) -> None:
        self.assertEqual(normalize_phrase("Hey, Res!!"), "hey res")
        matched, prompt = match_wake_phrase("Hey Res, what time is it?", ["hey res"])
        self.assertTrue(matched)
        self.assertEqual(prompt, "what time is it?")

        matched_alias, prompt_alias = match_wake_phrase("Hej Rez summarize this", ["hey res"])
        self.assertTrue(matched_alias)
        self.assertEqual(prompt_alias, "summarize this")

        matched_trail, _ = match_wake_phrase("Tell me a joke, hey resonance.", ["hey res"])
        self.assertTrue(matched_trail)

        self.assertTrue(match_sleep_phrase("Okay shut up now thanks", ["shut up now"]))
        self.assertFalse(match_sleep_phrase("Let's keep chatting", ["shut up now"]))

    def test_overlap_filler_detection(self) -> None:
        self.assertTrue(is_ignorable_overlap_filler("hahaha okay"))
        self.assertFalse(is_ignorable_overlap_filler("actually wait explain that"))


class TestAgentSpeechTracker(unittest.TestCase):
    def test_pop_utterance_resets_buffer(self) -> None:
        tracker = UserSpeechTracker(user_id="123", user_name="Tester", channel_id="456")
        tracker.in_speech = True
        tracker.voiced_frames = 18
        tracker.active_chunks = [b"\x00\x01" * 160, b"\x02\x03" * 160]
        chunks, vf = tracker.pop_utterance()
        self.assertEqual(len(chunks), 2)
        self.assertEqual(vf, 18)
        self.assertFalse(tracker.in_speech)
        self.assertEqual(tracker.voiced_frames, 0)
        self.assertEqual(tracker.active_chunks, [])


class TestAgentAvatars(unittest.TestCase):
    def test_save_copy_read_png_avatar(self) -> None:
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        data_uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
        self.assertEqual(detect_image_ext(png_bytes), "png")
        raw, ext = decode_image_data_uri(data_uri)
        self.assertEqual(ext, "png")
        self.assertEqual(raw, png_bytes)

        with tempfile.TemporaryDirectory() as tmp:
            avatars_dir = Path(tmp)
            fname = save_avatar_file(avatars_dir, "char_one", data_uri)
            self.assertEqual(fname, "char_one.png")
            copied = copy_avatar_file(avatars_dir, fname, "char_two")
            self.assertEqual(copied, "char_two.png")
            restored_uri = read_avatar_data_uri(avatars_dir, copied)
            self.assertEqual(restored_uri, data_uri)


@unittest.skipUnless(HAS_PYDANTIC, "pydantic is required for agent config store & presets")
class TestAgentConfigAndPresets(unittest.TestCase):
    def test_config_store_roundtrip_and_masking(self) -> None:
        from app.config_store import ConfigStore
        from app.presets import normalize_tts_model_for_provider, normalize_tts_voice_for_provider

        self.assertEqual(normalize_tts_voice_for_provider("openai", "InvalidVoice"), "onyx")
        self.assertEqual(normalize_tts_model_for_provider("google", "bad-model"), "gemini-2.5-flash-preview-tts")

        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / "agent_config.json")
            store.set_api_key("openai", "sk-test-1234567890")
            pub = store.get_public_dict()
            self.assertTrue(pub["openai_api_key_set"])
            self.assertNotIn("sk-test-1234567890", pub["openai_api_key_mask"])
            bundle = store.export_characters()
            self.assertEqual(bundle["format"], "resonance.agent.characters")
            self.assertGreaterEqual(len(bundle["characters"]), 1)


@unittest.skipUnless(HAS_FASTAPI, "fastapi is required to verify HTTP route parity")
class TestAgentRoutes(unittest.TestCase):
    def test_expected_routes_registered(self) -> None:
        from app.routers import ALL_ROUTERS

        paths = set()
        for router in ALL_ROUTERS:
            for route in router.routes:
                p = getattr(route, "path", None)
                if p:
                    paths.add(p)

        expected = {
            "/api/health",
            "/api/config",
            "/api/model-profiles",
            "/api/profiles",
            "/api/tts/test",
            "/api/chat/stream",
            "/api/interrupt",
            "/api/wake",
            "/api/sleep",
            "/api/reminders",
            "/api/logs",
            "/api/logs/stream",
            "/api/export/config",
            "/api/import/config",
        }
        self.assertTrue(expected.issubset(paths), f"Missing routes: {expected - paths}")


class TestRecipientMatcher(unittest.TestCase):
    def test_leetspeak_phonetic_and_ambiguity_ranking(self) -> None:
        from app.recipient_matcher import (
            GRATIFICATION_TOOL_SCHEMA,
            VC_ANNOUNCEMENT_TOOL_SCHEMA,
            rank_recipient_candidates,
        )

        self.assertEqual(GRATIFICATION_TOOL_SCHEMA["function"]["name"], "queue_gratification")
        self.assertEqual(VC_ANNOUNCEMENT_TOOL_SCHEMA["function"]["name"], "send_vc_announcement")
        self.assertEqual(VC_ANNOUNCEMENT_TOOL_SCHEMA["function"]["parameters"]["required"], ["target_name", "message"])

        candidates = [
            {
                "userId": "101",
                "displayName": "c453y",
                "username": "c453y99",
                "inSameVc": False,
                "sourcePriority": "guild_member",
            },
            {
                "userId": "102",
                "displayName": "4l3x_M",
                "username": "alex_m",
                "inSameVc": False,
                "sourcePriority": "guild_member",
            },
            {
                "userId": "103",
                "displayName": "Sean",
                "username": "seantastic",
                "inSameVc": True,
                "sourcePriority": "vc_live",
            },
            {
                "userId": "104",
                "displayName": "m1k3",
                "username": "m1k3",
                "inSameVc": False,
                "sourcePriority": "vc_cache",
            },
        ]

        res_leet = rank_recipient_candidates("Casey", candidates)
        self.assertEqual(res_leet["status"], "matched")
        self.assertEqual(res_leet["match"]["userId"], "101")

        res_leet_mike = rank_recipient_candidates("Mike", candidates)
        self.assertEqual(res_leet_mike["status"], "matched")
        self.assertEqual(res_leet_mike["match"]["userId"], "104")

        res_leet_alex = rank_recipient_candidates("Alex", candidates)
        self.assertEqual(res_leet_alex["status"], "matched")
        self.assertEqual(res_leet_alex["match"]["userId"], "102")

        res_phonetic = rank_recipient_candidates("Shawn", candidates)
        self.assertEqual(res_phonetic["status"], "matched")
        self.assertEqual(res_phonetic["match"]["userId"], "103")

        res_missing = rank_recipient_candidates("Zebulon", candidates)
        self.assertEqual(res_missing["status"], "not_found")

        ambig_candidates = [
            {"userId": "201", "displayName": "Alex Mercer", "username": "amercer", "inSameVc": False, "sourcePriority": "guild_member"},
            {"userId": "202", "displayName": "Alex King", "username": "aking", "inSameVc": False, "sourcePriority": "guild_member"},
        ]
        res_ambig = rank_recipient_candidates("Alex", ambig_candidates)
        self.assertEqual(res_ambig["status"], "ambiguous")
        self.assertEqual({c["userId"] for c in res_ambig["candidates"]}, {"201", "202"})


@unittest.skipUnless(HAS_PYDANTIC, "pydantic and httpx are required for gratification voice tests")
class TestVoiceGratificationResolution(unittest.IsolatedAsyncioTestCase):

    async def test_execute_voice_tool_queues_and_overwrites_per_sender(self) -> None:
        from unittest.mock import AsyncMock, patch
        from app.gratifications import GratificationManager, GratificationStore
        from app.reminders import NtpClock

        async def _noop_tts(_bytes, _ext, _vol):
            return True, "ok"

        with tempfile.TemporaryDirectory() as tmp:
            store = GratificationStore(Path(tmp) / "mem.db")
            mgr = GratificationManager(store, NtpClock(), _noop_tts)
            fake_members_resp = {
                "ok": True,
                "channelId": "999",
                "guildId": "888",
                "members": [
                    {
                        "userId": "101",
                        "displayName": "c453y",
                        "username": "c453y",
                        "globalName": "Casey",
                        "nickname": "",
                        "guildId": "888",
                        "inSameVc": True,
                        "sourcePriority": "vc_live",
                    }
                ],
            }

            with patch("app.gratifications.bot_client.list_members", new=AsyncMock(return_value=fake_members_resp)):
                res1 = await mgr.execute_voice_tool(
                    {"target_name": "Casey", "message": "Hop on the server"},
                    sender_user_id="500",
                    sender_user_name="Sam",
                    channel_id="999",
                )
                self.assertTrue(res1["ok"])
                self.assertEqual(res1["status"], "queued")
                self.assertTrue(res1["inSameVc"])

                # Same sender overwrites their pending note for Casey
                res2 = await mgr.execute_voice_tool(
                    {"target_name": "Casey", "message": "Actually we switched servers"},
                    sender_user_id="500",
                    sender_user_name="Sam",
                    channel_id="999",
                )
                self.assertTrue(res2["ok"])
                self.assertEqual(res2["status"], "updated")

                # Different sender queues a separate pending note for the same recipient
                res3 = await mgr.execute_voice_tool(
                    {"target_name": "c453y", "message": "Bring snacks"},
                    sender_user_id="501",
                    sender_user_name="Taylor",
                    channel_id="999",
                )
                self.assertTrue(res3["ok"])
                self.assertEqual(res3["status"], "queued")

            active = store.list_active()
            self.assertEqual(len(active), 2)
            by_sender = {row["sender_user_id"]: row for row in active}
            self.assertEqual(by_sender["500"]["message"], "Actually we switched servers")
            self.assertEqual(by_sender["500"]["require_join_event"], 1)
            self.assertEqual(by_sender["501"]["message"], "Bring snacks")


@unittest.skipUnless(HAS_PYDANTIC and HAS_FASTAPI, "pydantic and fastapi are required for observer mode tests")
class TestObserverModeConfirmation(unittest.IsolatedAsyncioTestCase):
    async def test_event_notifier_emits_observer_change_payload(self) -> None:
        from unittest.mock import patch
        from app.event_notifier import EventNotifier

        notifier = EventNotifier()
        captured = []
        with (
            patch("app.event_notifier.bot_client.base_url", return_value="http://bot:8443"),
            patch.object(notifier, "_enqueue", side_effect=captured.append),
        ):
            notifier.emit_observer_change(True, actor="Casey", source="voice")
            notifier.emit_observer_change(False, actor="Web UI", source="web_ui")

        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0]["event"], "transcript")
        self.assertEqual(captured[0]["data"]["type"], "observer_change")
        self.assertTrue(captured[0]["data"]["enabled"])
        self.assertEqual(captured[0]["data"]["actor"], "Casey")
        self.assertEqual(captured[0]["data"]["source"], "voice")
        self.assertFalse(captured[1]["data"]["enabled"])
        self.assertEqual(captured[1]["data"]["actor"], "Web UI")

    async def test_update_config_emits_only_on_observer_state_change(self) -> None:
        from unittest.mock import patch
        from app.config_store import ConfigStore
        from app.routers.config import update_config
        from app.schemas import ConfigUpdate

        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / "agent_config.json")
            emitted = []
            with (
                patch("app.routers.config.config_store", store),
                patch(
                    "app.routers.config.event_notifier.emit_observer_change",
                    side_effect=lambda enabled, **kw: emitted.append((enabled, kw)),
                ),
            ):
                # Same state (False -> False): no notice
                await update_config(ConfigUpdate(sfx_observer_enabled=False))
                self.assertEqual(emitted, [])

                # False -> True: emits ON notice
                await update_config(ConfigUpdate(sfx_observer_enabled=True))
                self.assertEqual(len(emitted), 1)
                self.assertTrue(emitted[0][0])
                self.assertEqual(emitted[0][1]["actor"], "Web UI")

                # True -> True: no duplicate notice
                await update_config(ConfigUpdate(sfx_observer_enabled=True))
                self.assertEqual(len(emitted), 1)

                # True -> False: emits OFF notice
                await update_config(ConfigUpdate(sfx_observer_enabled=False))
                self.assertEqual(len(emitted), 2)
                self.assertFalse(emitted[1][0])

    async def test_turn_engine_observer_tool_suppresses_duplicate_and_informs_llm(self) -> None:
        from unittest.mock import AsyncMock, patch
        from app.adapters.chat.base import StreamEvent
        from app.config_store import ConfigStore
        from app.memory import UserMemoryStore
        from app.schemas import ConfigUpdate
        from app.turn_engine import iterate_agent_turn

        class _FakeChatAdapter:
            def __init__(self) -> None:
                self.calls = []

            async def stream_chat(self, req):
                self.calls.append(req)
                if req.tools is not None:
                    yield StreamEvent(
                        type="tool_call",
                        tool_name="set_sfx_observer_mode",
                        tool_args={"enabled": True},
                        tool_call_id="call_1",
                    )
                else:
                    yield StreamEvent(type="text", text="Confirmed.")
                yield StreamEvent(type="done")

        with tempfile.TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / "agent_config.json")
            store.update(ConfigUpdate(tts_provider="disabled", enable_soundboard_tools=True))
            mem_store = UserMemoryStore(Path(tmp) / "agent_memory.db")
            emitted = []
            fake_adapter = _FakeChatAdapter()

            with (
                patch("app.turn_engine.config_store", store),
                patch("app.turn_engine.memory_store", mem_store),
                patch("app.turn_engine.get_chat_adapter", return_value=fake_adapter),
                patch("app.turn_engine.fetch_bot_manifest", new=AsyncMock(return_value=[])),
                patch(
                    "app.turn_engine.event_notifier.emit_observer_change",
                    side_effect=lambda enabled, **kw: emitted.append((enabled, kw)),
                ),
            ):
                # First call (OFF -> ON): emits transcript notice & reports changed=True
                events1 = [
                    ev
                    async for ev in iterate_agent_turn(
                        user_id="101",
                        user_name="Casey",
                        prompt="turn on observer mode",
                        allow_bot_relay=False,
                    )
                ]
                tc1 = [e for e in events1 if e.get("type") == "tool_call"]
                self.assertEqual(len(tc1), 1)
                self.assertTrue(tc1[0]["result"]["changed"])
                self.assertEqual(len(emitted), 1)
                self.assertTrue(emitted[0][0])
                self.assertIn("now ON", fake_adapter.calls[1].messages[-1].content)

                # Second call (already ON -> ON): suppresses transcript notice & tells LLM already ON
                events2 = [
                    ev
                    async for ev in iterate_agent_turn(
                        user_id="101",
                        user_name="Casey",
                        prompt="turn on observer mode",
                        allow_bot_relay=False,
                    )
                ]
                tc2 = [e for e in events2 if e.get("type") == "tool_call"]
                self.assertEqual(len(tc2), 1)
                self.assertFalse(tc2[0]["result"]["changed"])
                self.assertEqual(len(emitted), 1)
                self.assertIn("already ON", fake_adapter.calls[3].messages[-1].content)


class TestReminderTimeParser(unittest.TestCase):
    def test_deterministic_relative_and_calendar_phrases(self) -> None:
        from datetime import datetime, timezone
        from app.time_parser import parse_natural_time_deterministic

        # 2026-11-23 18:00:00-08:00 (Monday) -> 2026-11-24 02:00:00Z
        now_utc = datetime(2026, 11, 24, 2, 0, 0, tzinfo=timezone.utc).timestamp()
        tz_name = "America/Los_Angeles"

        ts_2d = parse_natural_time_deterministic("in 2 days", tz_name, now_utc)
        self.assertIsNotNone(ts_2d)
        self.assertAlmostEqual(ts_2d - now_utc, 2 * 86400, delta=1.0)

        ts_day_or_two = parse_natural_time_deterministic("in a day or two", tz_name, now_utc)
        self.assertIsNotNone(ts_day_or_two)
        self.assertAlmostEqual(ts_day_or_two - now_utc, 36 * 3600, delta=1.0)

        ts_36h = parse_natural_time_deterministic("36h", tz_name, now_utc)
        self.assertIsNotNone(ts_36h)
        self.assertAlmostEqual(ts_36h - now_utc, 36 * 3600, delta=1.0)

        ts_tmr = parse_natural_time_deterministic("tomorrow at 7pm", tz_name, now_utc)
        self.assertIsNotNone(ts_tmr)
        # 2026-11-24 19:00 PST = 2026-11-25 03:00 UTC (25 hours from 18:00 PST)
        self.assertAlmostEqual(ts_tmr - now_utc, 25 * 3600, delta=1.0)

        ts_fri = parse_natural_time_deterministic("Friday at 8pm", tz_name, now_utc)
        self.assertIsNotNone(ts_fri)
        self.assertGreater(ts_fri, now_utc)

        self.assertIsNone(parse_natural_time_deterministic("", tz_name, now_utc))
        self.assertIsNone(parse_natural_time_deterministic("sometime maybe", tz_name, now_utc))


@unittest.skipUnless(HAS_PYDANTIC, "pydantic is required for ReminderStore tests")
class TestChannelReplyReminderStore(unittest.TestCase):
    def test_channel_reply_and_dm_private_claim_directly_to_fired(self) -> None:
        import sqlite3
        from app.reminders import ReminderStore

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "agent_memory.db"
            # Seed a legacy reminders table without new columns to verify migration
            with sqlite3.connect(str(db_path)) as conn:
                conn.execute(
                    """
                    CREATE TABLE reminders (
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
                        webhook_sent INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )

            store = ReminderStore(db_path=db_path)
            now_utc = 1_800_000_000.0
            ch_row = store.create(
                user_id="111",
                user_name="Casey",
                task="Play this game!",
                due_at_utc=now_utc - 5,
                channel_id="222",
                created_at_utc=now_utc - 100,
                delivery_mode="channel_reply",
                guild_id="333",
                source_channel_id="222",
                source_message_id="444",
                message_url="https://discord.com/channels/333/222/444",
                message_author_id="555",
                message_author_name="Alex",
                message_excerpt="let's play this game sometime",
                mention_targets={
                    "userIds": ["555"],
                    "roleIds": ["666"],
                    "mentionHere": False,
                    "labels": ["@Gamers", "Alex"],
                },
            )
            self.assertEqual(ch_row["delivery_mode"], "channel_reply")
            self.assertEqual(ch_row["mention_targets"]["roleIds"], ["666"])

            vc_row = store.create(
                user_id="111",
                user_name="Casey",
                task="Legacy voice reminder",
                due_at_utc=now_utc - 5,
                channel_id="222",
                created_at_utc=now_utc - 100,
            )
            self.assertEqual(vc_row["delivery_mode"], "voice_and_webhook")

            claimed = store.claim_due(now_utc)
            by_id = {c["id"]: c for c in claimed}
            self.assertEqual(by_id[ch_row["id"]]["status"], "fired")
            self.assertEqual(by_id[vc_row["id"]]["status"], "waiting_for_vc")
            self.assertEqual(len(store.fetch_waiting_for_vc(now_utc)), 1)


class TestMentionRecipientPriority(unittest.TestCase):
    def test_mention_source_priority_outranks_generic_member(self) -> None:
        from app.recipient_matcher import rank_recipient_candidates

        candidates = [
            {
                "userId": "301",
                "displayName": "Alex",
                "username": "alex_a",
                "inSameVc": False,
                "sourcePriority": "guild_member",
            },
            {
                "userId": "302",
                "displayName": "Alex",
                "username": "alex_b",
                "inSameVc": False,
                "sourcePriority": "mention",
            },
        ]
        res = rank_recipient_candidates("Alex", candidates)
        self.assertEqual(res["status"], "matched")
        self.assertEqual(res["match"]["userId"], "302")


@unittest.skipUnless(HAS_PYDANTIC, "pydantic is required for Discord text turn tests")
class TestDiscordTextTurn(unittest.IsolatedAsyncioTestCase):
    async def test_discord_text_turn_executes_tools_without_tts_or_vc_interrupt(self) -> None:
        from unittest.mock import AsyncMock, patch
        from app.adapters.chat.base import StreamEvent
        from app.config_store import ConfigStore
        from app.memory import UserMemoryStore
        from app.reminders import NtpClock, ReminderScheduler, ReminderStore
        from app.schemas import ConfigUpdate
        from app.turn_engine import handle_bot_control_message

        trigger_iso = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()

        class _FakeTextAdapter:
            def __init__(self) -> None:
                self.calls = []

            async def stream_chat(self, req):
                self.calls.append(req)
                if req.tools is not None:
                    tool_names = {t["function"]["name"] for t in req.tools}
                    assert "set_voice_listening" in tool_names
                    assert "get_bot_status" in tool_names
                    assert "play_sound_effect" in tool_names
                    assert "queue_gratification" in tool_names
                    assert "send_vc_announcement" in tool_names
                    yield StreamEvent(
                        type="tool_call",
                        tool_name="web_search",
                        tool_args={"query": "next Path of Exile league start date"},
                        tool_call_id="c_search",
                    )
                    yield StreamEvent(
                        type="tool_call",
                        tool_name="play_sound_effect",
                        tool_args={"sound_id": "snd_horn"},
                        tool_call_id="c_sfx",
                    )
                    yield StreamEvent(
                        type="tool_call",
                        tool_name="set_reminder",
                        tool_args={"task": "Check patch notes", "trigger_iso": trigger_iso},
                        tool_call_id="c_rem",
                    )
                else:
                    yield StreamEvent(
                        type="text",
                        text="Next Path of Exile league info found, blasted the horn in VC, and set a reminder!",
                    )
                yield StreamEvent(type="done")

        async def _noop_tts(_bytes, _ext, _vol):
            return True, "ok"

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "agent_memory.db"
            store = ConfigStore(Path(tmp) / "agent_config.json")
            store.update(ConfigUpdate(tts_provider="openai", enable_soundboard_tools=True))
            rem_store = ReminderStore(db_path=db_path)
            rem_sched = ReminderScheduler(rem_store, NtpClock(), _noop_tts)
            fake_adapter = _FakeTextAdapter()
            interrupt_calls = []

            fake_runtime = type(
                "_RT",
                (),
                {
                    "active_interrupt_event": None,
                    "voice_ear": None,
                    "reminder_scheduler": rem_sched,
                    "gratification_manager": type(
                        "_GM",
                        (),
                        {"execute_voice_tool": AsyncMock(return_value={"ok": True, "note": "ok"})},
                    )(),
                    "record_llm_probe": lambda *a, **kw: None,
                },
            )()

            mem_store = UserMemoryStore(db_path)

            with (
                patch("app.turn_engine.config_store", store),
                patch("app.reminders.config_store", store),
                patch("app.turn_engine.memory_store", mem_store),
                patch("app.turn_engine.runtime_state", fake_runtime),
                patch("app.turn_engine.reminder_store", rem_store),
                patch("app.turn_engine.get_chat_adapter", return_value=fake_adapter),
                patch("app.turn_engine.fetch_bot_manifest", new=AsyncMock(return_value=[{"soundId": "snd_horn", "title": "Airhorn"}])),
                patch("app.turn_engine.trigger_bot_sound", new=AsyncMock(return_value={"status_code": 200})) as mock_sfx,
                patch("app.turn_engine.run_web_search", new=AsyncMock(return_value="1. GGG Forum: League launches Friday.")),
                patch("app.turn_engine.event_notifier.emit_transcript") as mock_emit_transcript,
                patch("app.turn_engine.get_tts_adapter", side_effect=AssertionError("TTS must not run for text chat")),
            ):
                resp = await handle_bot_control_message(
                    {
                        "type": "cmd.discord_text_turn",
                        "data": {
                            "userId": "102",
                            "userName": "Alex",
                            "prompt": "search when the next Path of Exile league starts",
                            "channelId": "200200200200200200",
                            "channelName": "bot-chat",
                            "guildId": "10",
                            "messageId": "7002",
                            "messageUrl": "https://discord.com/channels/10/200200200200200200/7002",
                            "vcConnected": True,
                            "vcChannelName": "Chat",
                            "recentMessages": [{"author": "Casey", "isBot": False, "content": "poe soon?"}],
                            "mentionedUsers": [],
                        },
                    }
                )

            self.assertTrue(resp["ok"])
            self.assertIn("Path of Exile", resp["reply"])
            self.assertEqual(resp["toolsUsed"], ["web_search", "play_sound_effect", "set_reminder"])
            mock_sfx.assert_awaited_once_with("snd_horn")
            mock_emit_transcript.assert_not_called()
            self.assertIsNone(fake_runtime.active_interrupt_event)
            self.assertEqual(interrupt_calls, [])
            saved_rems = rem_store.list_active(user_id="102")
            self.assertEqual(len(saved_rems), 1)
            self.assertEqual(saved_rems[0]["delivery_mode"], "channel_reply")
            self.assertEqual(saved_rems[0]["source_message_id"], "7002")


@unittest.skipUnless(HAS_PYDANTIC, "pydantic is required for urgent VC announcement tests")
class TestUrgentVcAnnouncement(unittest.IsolatedAsyncioTestCase):
    async def test_deliver_live_vc_announcement_speaks_only_when_target_in_same_vc(self) -> None:
        from unittest.mock import AsyncMock, patch
        from app.adapters.chat.base import StreamEvent
        from app.config_store import ConfigStore
        from app.gratifications import GratificationManager, GratificationStore
        from app.reminders import NtpClock
        from app.schemas import ConfigUpdate

        class _FakePhraseAdapter:
            async def stream_chat(self, req):
                yield StreamEvent(type="text", text="Hey Morgan, Casey says he'll be in in 5 mins.")
                yield StreamEvent(type="done")

        class _FakeTtsAdapter:
            speaks_server_side = True
            provider_name = "openai"

        async def _noop_forward(_bytes, _ext, _vol):
            return True, "ok"

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "mem.db"
            cfg_store = ConfigStore(Path(tmp) / "agent_config.json")
            cfg_store.update(ConfigUpdate(tts_provider="openai"))
            g_store = GratificationStore(db_path)
            mgr = GratificationManager(g_store, NtpClock(), _noop_forward)

            vc_members = [
                {
                    "userId": "201",
                    "displayName": "Morgan",
                    "username": "morgan99",
                    "globalName": "Morgan",
                    "nickname": "",
                    "inSameVc": True,
                }
            ]

            with (
                patch("app.gratifications.config_store", cfg_store),
                patch("app.gratifications.get_tts_adapter", return_value=_FakeTtsAdapter()),
                patch("app.gratifications.get_chat_adapter", return_value=_FakePhraseAdapter()),
                patch("app.gratifications.bot_client.base_url", return_value="http://bot:8443"),
                patch(
                    "app.gratifications.bot_client.get_health",
                    new=AsyncMock(return_value={"ok": True, "vcConnected": True, "channelName": "Lobby", "channelId": "400", "vcMembers": ["201"], "ttsSpeaking": False}),
                ),
                patch(
                    "app.gratifications.bot_client.list_members",
                    new=AsyncMock(return_value={"ok": True, "channelId": "400", "members": [{**vc_members[0], "sourcePriority": "vc_live"}]}),
                ),
                patch("app.gratifications.bot_client.is_tts_speaking", new=AsyncMock(return_value=False)),
                patch("app.gratifications.dispatch_tts_text", new=AsyncMock(return_value=True)) as mock_tts,
                patch("app.gratifications.ear_state") as mock_ear,
                patch("app.gratifications.memory_store") as mock_mem,
            ):
                mock_ear.speaking_tts = False
                mock_ear.last_vc_voice_ts = 0.0
                mock_ear._lock = __import__("threading").Lock()

                # 1. Target in VC -> speaks immediately via TTS and does NOT queue delayed gratification
                ok_res = await mgr.deliver_live_vc_announcement(
                    {"target_name": "Morgan", "message": "I'll be in in 5 mins"},
                    sender_user_id="101",
                    sender_user_name="Casey",
                    guild_id="10",
                    vc_connected_hint=True,
                    vc_channel_name_hint="Lobby",
                    live_vc_members=vc_members,
                )
                self.assertTrue(ok_res["ok"])
                self.assertEqual(ok_res["status"], "delivered")
                self.assertEqual(ok_res["targetUserId"], "201")
                self.assertEqual(ok_res["targetUserName"], "Morgan")
                mock_tts.assert_awaited_once()
                mock_mem.add_turn.assert_called_once()
                self.assertEqual(g_store.list_active(), [])

                # 2. Target NOT in VC (even if tagged in mentioned_users with inSameVc=False) -> rejected
                miss_res = await mgr.deliver_live_vc_announcement(
                    {"target_name": "GhostGuy", "message": "hey"},
                    sender_user_id="101",
                    sender_user_name="Casey",
                    guild_id="10",
                    mentioned_users=[{"userId": "301", "displayName": "GhostGuy", "inSameVc": False}],
                    vc_connected_hint=True,
                    vc_channel_name_hint="Lobby",
                    live_vc_members=vc_members,
                )
                self.assertFalse(miss_res["ok"])
                self.assertEqual(miss_res["status"], "target_not_in_vc")
                self.assertEqual(mock_tts.await_count, 1)

            # 3. Bot disconnected from VC -> status=not_in_vc
            with patch("app.gratifications.bot_client.base_url", return_value=""):
                off_res = await mgr.deliver_live_vc_announcement(
                    {"target_name": "Morgan", "message": "yo"},
                    sender_user_id="101",
                    sender_user_name="Casey",
                    vc_connected_hint=False,
                    live_vc_members=[],
                )
                self.assertFalse(off_res["ok"])
                self.assertEqual(off_res["status"], "not_in_vc")

    async def test_urgent_slash_command_and_text_chat_send_vc_announcement_without_transcript_mirror(self) -> None:
        from unittest.mock import AsyncMock, patch
        from app.adapters.chat.base import StreamEvent
        from app.config_store import ConfigStore
        from app.memory import UserMemoryStore
        from app.reminders import NtpClock, ReminderScheduler, ReminderStore
        from app.schemas import ConfigUpdate
        from app.turn_engine import handle_bot_control_message

        class _FakeUrgentAdapter:
            def __init__(self) -> None:
                self.next_reply = "Message sent to Morgan."

            async def stream_chat(self, req):
                if req.tools is not None:
                    yield StreamEvent(
                        type="tool_call",
                        tool_name="send_vc_announcement",
                        tool_args={"target_name": "Morgan", "message": "I'll be in in 5 mins"},
                        tool_call_id="c_urgent",
                    )
                else:
                    yield StreamEvent(type="text", text=self.next_reply)
                yield StreamEvent(type="done")

        async def _noop_tts(_bytes, _ext, _vol):
            return True, "ok"

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "agent_memory.db"
            store = ConfigStore(Path(tmp) / "agent_config.json")
            store.update(ConfigUpdate(tts_provider="openai"))
            rem_store = ReminderStore(db_path=db_path)
            rem_sched = ReminderScheduler(rem_store, NtpClock(), _noop_tts)
            fake_adapter = _FakeUrgentAdapter()

            deliver_mock = AsyncMock(
                side_effect=[
                    {
                        "ok": True,
                        "status": "delivered",
                        "targetUserId": "201",
                        "targetUserName": "Morgan",
                        "vcChannelName": "Lobby",
                        "note": "Spoke the message out loud to Morgan in VC (Lobby). Confirm briefly.",
                    },
                    {
                        "ok": False,
                        "status": "target_not_in_vc",
                        "targetName": "Morgan",
                        "vcChannelName": "Lobby",
                        "note": "Morgan isn't in the voice channel (Lobby) right now.",
                    },
                ]
            )
            fake_runtime = type(
                "_RT",
                (),
                {
                    "active_interrupt_event": None,
                    "voice_ear": None,
                    "reminder_scheduler": rem_sched,
                    "gratification_manager": type("_GM", (), {"deliver_live_vc_announcement": deliver_mock})(),
                    "record_llm_probe": lambda *a, **kw: None,
                },
            )()

            mem_store = UserMemoryStore(db_path)

            with (
                patch("app.turn_engine.config_store", store),
                patch("app.turn_engine.memory_store", mem_store),
                patch("app.turn_engine.runtime_state", fake_runtime),
                patch("app.turn_engine.reminder_store", rem_store),
                patch("app.turn_engine.get_chat_adapter", return_value=fake_adapter),
                patch("app.turn_engine.fetch_bot_manifest", new=AsyncMock(return_value=[])),
                patch("app.turn_engine.event_notifier.emit_transcript") as mock_emit_transcript,
                patch("app.turn_engine.get_tts_adapter", side_effect=AssertionError("Confirmation reply must not invoke TTS")),
            ):
                # 1. /urgent delivered cleanly -> returns delivered=True, persona reply, no transcript webhook
                resp_ok = await handle_bot_control_message(
                    {
                        "type": "cmd.urgent",
                        "data": {
                            "request": "tell morgan that i'll be in in 5 mins",
                            "userId": "101",
                            "userName": "Casey",
                            "guildId": "10",
                            "vcConnected": True,
                            "vcChannelName": "Lobby",
                            "vcMembers": [{"userId": "201", "displayName": "Morgan", "username": "morgan"}],
                            "mentionedUsers": [],
                        },
                    }
                )
                self.assertTrue(resp_ok["ok"])
                self.assertTrue(resp_ok["delivered"])
                self.assertEqual(resp_ok["status"], "delivered")
                self.assertEqual(resp_ok["reply"], "Message sent to Morgan.")
                mock_emit_transcript.assert_not_called()

                # 2. Text-chat invocation when Morgan is absent -> persona not-in-VC reply, no transcript mirror
                fake_adapter.next_reply = "Morgan isn't in the VC right now."
                resp_absent = await handle_bot_control_message(
                    {
                        "type": "cmd.discord_text_turn",
                        "data": {
                            "userId": "101",
                            "userName": "Casey",
                            "prompt": "tell morgan i'll be in in 5 mins",
                            "channelId": "200200200200200200",
                            "channelName": "general",
                            "guildId": "10",
                            "messageId": "7099",
                            "vcConnected": True,
                            "vcChannelName": "Lobby",
                            "vcMembers": [],
                            "recentMessages": [],
                            "mentionedUsers": [],
                        },
                    }
                )
                self.assertTrue(resp_absent["ok"])
                self.assertEqual(resp_absent["toolsUsed"], ["send_vc_announcement"])
                self.assertEqual(resp_absent["reply"], "Morgan isn't in the VC right now.")
                mock_emit_transcript.assert_not_called()
                self.assertEqual(deliver_mock.await_count, 2)


if __name__ == "__main__":
    unittest.main()

