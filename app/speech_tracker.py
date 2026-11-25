from collections import deque
from typing import Deque, List, Tuple

SAMPLE_RATE = 16000
BYTES_PER_SAMPLE = 2
RMS_SPEECH_THRESHOLD = 580.0
MIN_UTTERANCE_SEC = 0.55
MIN_VOICED_FRAMES = 16
MAX_UTTERANCE_SEC = 14.0
PRE_ROLL_FRAMES = 15
HEARTBEAT_INTERVAL_SEC = 30.0


class UserSpeechTracker:
    def __init__(
        self,
        user_id: str,
        user_name: str,
        channel_id: str = "default",
        avatar_url: str = "",
    ) -> None:
        self.user_id = user_id
        self.user_name = user_name
        self.avatar_url = avatar_url
        self.channel_id = channel_id
        self.pre_roll: Deque[bytes] = deque(maxlen=PRE_ROLL_FRAMES)
        self.active_chunks: List[bytes] = []
        self.in_speech: bool = False
        self.voiced_frames: int = 0
        self.speech_start_ts: float = 0.0
        self.last_voice_ts: float = 0.0
        self.barge_in_fired: bool = False

    def pop_utterance(self) -> Tuple[List[bytes], int]:
        """Synchronously extracts and resets the speech buffer to prevent async race conditions."""
        chunks = list(self.active_chunks)
        vf = self.voiced_frames
        self.active_chunks = []
        self.in_speech = False
        self.voiced_frames = 0
        self.barge_in_fired = False
        return chunks, vf
