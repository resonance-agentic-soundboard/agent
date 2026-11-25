# Resonance Agent AI Brain

The Agent Brain (`resonance_agent`, port `8444`) orchestrates voice activity detection, speech-to-text, persona prompt compilation, streaming LLM tool execution, and tiered TTS delivery back to the Discord Bot Gateway.

## Core Architecture

- **Unified Adapter Registry**: Auto-discovers registered providers across:
  - **Chat**: OpenAI-compatible (`/v1/chat/completions`) and Ollama (`/api/chat`).
  - **STT**: OpenAI Whisper / GPT-Transcribe and local `faster-whisper`.
  - **TTS**: Edge TTS, OpenAI TTS, Google Gemini TTS (Paid SSE streaming vs. Free batched pacing), Browser Web Speech, and Disabled.
- **Voice Ear Pipeline**: Consumes 16kHz mono PCM frames over `ws://bot:8443/ws/audio-in`, applies RMS VAD, wake/sleep matching, barge-in interruption, overlap filler filtering, and self-recovery heartbeats.
- **Persona & Runtime**: Character profiles (prompt traits, Discord nickname/avatar, paired model profile), API key vault, SQLite conversation memory, NTP-synced scheduled reminders, join gratifications, and a Prompt Sandbox UI.

## Key Endpoints

- `GET /api/health` — Voice Ear state, active character/model profile, LLM readiness, and soundboard catalog count.
- `GET|POST /api/config`, `POST /api/keys`, `DELETE /api/keys/{provider}` — global settings, Google API tier toggle (`paid` / `free`), and encrypted/masked provider keys.
- `POST /api/profiles*`, `POST /api/model-profiles*` — character and model profile CRUD, activation, and reset.
- `POST /api/chat/stream`, `POST /api/stt/test`, `POST /api/wake|sleep|mute|listen|interrupt` — interactive sandbox and runtime controls.
- `GET|POST|DELETE /api/reminders*`, `GET|POST|DELETE /api/gratifications*`, `GET /api/logs/stream` — scheduler CRUD and live telemetry.
