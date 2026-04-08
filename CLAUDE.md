# Callisto — AI Meeting Bot for Google Meet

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
  │                                 ├─ ElevenLabs TTS (API, per-sentence synthesis)
  │                                 ├─ AudioLevelLogger [TTS_OUT]
  │                                 ├─ AudioResampler (24kHz mono → 48kHz stereo)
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
  tts_processor.py          # ElevenLabs/Cartesia TTS factory
  audio_resampler.py        # scipy polyphase FIR resampler (24kHz mono → 48kHz stereo)
  audio_level_logger.py     # Audio volume monitoring for debugging
routers/
  bot_router.py             # REST API (/join, /leave, /status, /sessions)
  ws_router.py              # WebSocket transcript streaming
models/schemas.py           # Pydantic request/response models
scripts/check_devices.py    # CLI device verification tool
```

## Key APIs & Services
- **STT:** Deepgram Nova-2 (16kHz mono input, 200ms endpointing)
- **LLM:** OpenAI GPT-4o-mini via Pipecat `OpenAILLMService` (streaming tokens, max 256 completion tokens)
- **TTS:** ElevenLabs Turbo v2.5 (24kHz, stability=0.7, similarity_boost=0.8, speaker_boost=on)
- **TTS Fallback:** Cartesia Sonic-2 (24kHz)
- **VAD:** Silero (local, 0.2s start, 0.8s stop, 0.7 confidence)

## Audio Signal Chain
1. BlackHole 2ch (48kHz stereo) → LocalAudioTransport reads 16kHz mono (SOXR resamples)
2. VAD → STT → LLM streams tokens → TTS synthesizes per-sentence
3. AudioResampler: 24kHz mono → 48kHz stereo (scipy polyphase FIR + channel duplication)
4. LocalAudioTransport writes 48kHz stereo → BlackHole 16ch → Chrome mic

## Conversation History
Managed by Pipecat's `OpenAILLMContext` + `LLMContextAggregatorPair`:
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

## Environment
- macOS only (BlackHole + SwitchAudioSource dependency)
- Python 3.11+ with venv
- Requires: BlackHole 2ch + BlackHole 16ch installed
- Requires: Google account signed in via chrome_profile/
- Requires: SwitchAudioSource CLI (`brew install switchaudio-osx`)
