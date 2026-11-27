# Callisto — AI Meeting Bot for Google Meet

## Relay mode (feat/livekit-relay)
Default `PIPELINE_MODE=relay`: `pipeline/relay_session.py` runs browser launch + guest Meet join, then
`pipeline/livekit_relay.py` bridges PulseAudio (`callisto_input.monitor` → track `meeting-audio`; remote audio
tracks → `callisto_output` → `callisto_mic`) with a LiveKit room. No AI keys, no PyAudio, no Pipecat imports
(Pipecat is lazy-imported only for `PIPELINE_MODE=pipecat`). Auth: `auth.py` (`X-Internal-Key`, every route but
`/health`); weak keys refused off loopback (`config.check_startup_security`). URLs: `meet_url.py`. Docker:
`Dockerfile` (`python:3.13-slim-trixie`), `docker/entrypoint.sh`. Tests: `pytest` in `tests/` (Python 3.13 venv,
`requirements-dev.txt`); selftests in `scripts/*_selftest.py`. Versions and why: README "Versions" (pipecat-ai 1.17,
livekit 1.3 / livekit-api 2.x, newer than the platform worker's livekit-agents pins on purpose).

## Overview
Self-hosted AI meeting bot that joins Google Meet calls via browser automation (Playwright), captures meeting audio through BlackHole virtual audio devices (macOS), processes speech through a Pipecat voice pipeline (VAD → STT → LLM → TTS), and injects bot responses back into the meeting.

## Architecture

```
Chrome (Google Meet)
  ├─ Audio OUT → BlackHole 2ch → Pipecat LocalAudioTransport (16kHz mono in)
  │                                 ├─ AudioLevelLogger [INPUT]
  │                                 ├─ Silero VAD (local)
  │                                 ├─ Deepgram STT (API, nova-2)
  │                                 ├─ TranscriptLogger → on_heard callback
  │                                 ├─ UserContextAggregator (history mgmt)
  │                                 ├─ OpenAI LLM (API, streaming tokens)
  │                                 ├─ Deepgram Aura TTS (API, native 48kHz, per-sentence)
  │                                 ├─ AudioLevelLogger [TTS_OUT]
  │                                 ├─ AudioResampler (mono → stereo duplication only at 48kHz)
  │                                 ├─ AssistantContextAggregator (history mgmt)
  │                                 └─ LLMFullResponseAggregator → on_spoken callback
  └─ Mic IN  ← BlackHole 16ch ← Pipecat LocalAudioTransport (48kHz stereo out)
```

**Key design decision:** System-wide audio device switching via `SwitchAudioSource` on macOS. This limits concurrency to 1 session and requires BlackHole installed on the host.

## Project Structure
```
main.py                     # FastAPI entry point (port 8765)
config.py                   # Pydantic settings from .env
session_manager.py          # Session registry + lifecycle
audio/
  device_finder.py          # BlackHole device enumeration
browser/
  playwright_driver.py      # Chrome launch + audio device switching
  google_meet.py            # Meet join/leave automation + WebRTC overrides
pipeline/
  bot_pipeline.py           # Main pipeline orchestration + watchdog
  stt_processor.py          # Deepgram STT config
  tts_processor.py          # ElevenLabs/Cartesia/Deepgram TTS factory
  audio_resampler.py        # soxr streaming resampler (mono→stereo + optional rate conversion)
  audio_level_logger.py     # Audio volume monitoring for debugging
routers/
  bot_router.py             # REST API (/join, /leave, /status, /sessions)
  ws_router.py              # WebSocket transcript streaming
models/schemas.py           # Pydantic request/response models
scripts/
  check_devices.py          # CLI device verification tool
  setup_profile.py          # One-time Playwright Chrome profile setup for Google sign-in
```

## Key APIs & Services
- **STT:** Deepgram Nova-2 (16kHz mono input, 200ms endpointing)
- **LLM:** OpenAI GPT-4o-mini via Pipecat `OpenAILLMService` (streaming tokens, max 256 completion tokens)
- **TTS (default):** Deepgram Aura-2 (native 48kHz, single-vendor with STT, ~90ms TTFB)
- **TTS (alt):** ElevenLabs Turbo v2.5 (24kHz on Starter, 44.1kHz on Pro)
- **TTS (alt):** Cartesia Sonic-2 (native 48kHz)
- **VAD:** Silero (local, 0.2s start, 0.8s stop, 0.7 confidence)

## TTS Provider Selection
Set `TTS_PROVIDER` in `.env` to one of: `deepgram`, `elevenlabs`, `cartesia`.

| Provider | Max Sample Rate | Resampling Needed | Notes |
|----------|----------------|-------------------|-------|
| **deepgram** (default) | 48kHz native | None — mono→stereo only | Same API key as STT, best quality path |
| elevenlabs | 24kHz (Starter) / 44.1kHz (Pro) | 24→48kHz via soxr VHQ | Best expressiveness, requires Pro for 44.1kHz |
| cartesia | 48kHz native | None — mono→stereo only | Lowest latency (~40ms TTFB) |

## Audio Signal Chain
1. BlackHole 2ch (48kHz stereo) → LocalAudioTransport reads 16kHz mono (SOXR resamples)
2. VAD → STT → LLM streams tokens → TTS synthesizes per-sentence
3. AudioResampler: mono→stereo duplication (+ soxr VHQ 24→48kHz if ElevenLabs)
4. LocalAudioTransport writes 48kHz stereo → BlackHole 16ch → Chrome mic

**Audio quality notes:**
- Deepgram/Cartesia output native 48kHz — no sample rate conversion, only mono→stereo duplication
- ElevenLabs outputs 24kHz — soxr streaming resampler (VHQ) handles 24→48kHz with maintained state across chunks to avoid boundary artifacts
- macOS CoreAudio introduces a quality ceiling on all virtual audio devices (~20kHz cutoff); this is OS-level, not fixable via software

## Conversation History
Managed by Pipecat's `LLMContext` + `LLMContextAggregatorPair`:
- `UserContextAggregator` converts `TranscriptionFrame` → `LLMContextFrame`
- `AssistantContextAggregator` captures LLM response back into context
- No manual history trimming yet — works for meetings under ~1 hour

## Chrome/WebRTC Audio Overrides
The bot injects JavaScript pre-navigation to:
1. Disable AGC, noise suppression, echo cancellation in getUserMedia
2. Set `contentHint='music'` on audio tracks (disables WebRTC processing)
3. Guard `applyConstraints` to prevent Meet re-enabling processing
4. Boost Opus bitrate to 128kbps in SDP (vs default ~20kbps speech codec)
5. Set `maxBitrate=128000` on audio senders

## Dev Commands
```bash
# First-time setup: sign into Google via Playwright profile
python scripts/setup_profile.py

# Start the server
uvicorn main:app --host 127.0.0.1 --port 8765 --reload

# Check BlackHole devices
python scripts/check_devices.py

# Debug audio output (writes WAV to /tmp/callisto_debug_audio.wav)
DEBUG_AUDIO=1 uvicorn main:app --host 127.0.0.1 --port 8765

# Join a meeting
curl -X POST http://127.0.0.1:8765/join -H 'Content-Type: application/json' -d '{"meeting_url": "https://meet.google.com/xxx-xxxx-xxx"}'
```

## Known Remaining Limitations
1. **System-wide audio routing** — `SwitchAudioSource` affects entire macOS, limits to 1 concurrent session
2. **No history trimming** — Context grows unboundedly in long meetings (>1 hour may hit token limits)
3. **macOS only** — BlackHole + SwitchAudioSource dependency; needs PulseAudio/PipeWire for Linux
4. **Same-account conflict** — Bot and host cannot use the same Google account in the same meeting (Meet shows "Switch here" instead of "Join now")
5. **macOS CoreAudio quality ceiling** — All virtual audio devices on macOS have ~20kHz frequency cutoff; moving to Linux eliminates this

## Environment
- macOS only (BlackHole + SwitchAudioSource dependency)
- Python 3.12+ with venv (3.13 recommended; the Docker image uses 3.13)
- Requires: BlackHole 2ch + BlackHole 16ch installed (+ reboot after install)
- Requires: Google account signed in via `python scripts/setup_profile.py`
- Requires: SwitchAudioSource CLI (`brew install switchaudio-osx`)
