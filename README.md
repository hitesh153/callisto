# Callisto - AI Meeting Bot for Google Meet

Self-hosted AI bot that joins Google Meet calls, listens to the conversation, and responds with voice. Built on Playwright browser automation, Pipecat voice pipeline, and BlackHole virtual audio routing on macOS.

## How It Works

```
Google Meet (Chrome)
  |
  |-- Audio OUT --> BlackHole 2ch --> Pipecat Pipeline --> Deepgram STT --> OpenAI LLM
  |                                                                            |
  |-- Mic IN  <-- BlackHole 16ch <-- Pipecat Pipeline <-- TTS provider <-------+
```

The bot joins a Google Meet call as a browser participant via Playwright, routes meeting audio through BlackHole virtual audio devices into a Pipecat voice pipeline, transcribes speech with Deepgram, generates responses with an LLM, synthesizes voice with the selected TTS provider, and injects it back into the meeting.

## Prerequisites

- **macOS** (required - BlackHole and SwitchAudioSource are macOS-only)
- **Python 3.11+**
- **Google Chrome** installed at `/Applications/Google Chrome.app`
- **Homebrew**

### API Keys Required

| Service | Purpose | Get Key |
|---------|---------|---------|
| **OpenAI** | LLM (gpt-4o-mini) | https://platform.openai.com/api-keys |
| **Deepgram** | Speech-to-Text (nova-2) | https://deepgram.com ($200 free credit) |
| **ElevenLabs** *(optional)* | Text-to-Speech (turbo v2.5) | https://elevenlabs.io |
| **Cartesia** *(optional fallback)* | Text-to-Speech (sonic-2) | https://cartesia.ai |

## Quick Start

### 1. Clone and run setup

```bash
git clone <repo-url> callisto
cd callisto
chmod +x scripts/setup_macos.sh
./scripts/setup_macos.sh
```

The setup script installs BlackHole 2ch, BlackHole 16ch, SwitchAudioSource, creates a Python venv, and installs all dependencies.

**After setup, reboot your Mac** (required for BlackHole audio driver registration).

### 2. Configure API keys

```bash
cp .env.example .env
# Edit .env with your API keys
```

See [Environment Variables](#environment-variables) for all options.

### 3. Sign into Google (one-time)

The bot uses a persistent Chrome profile to stay signed into Google. You need to sign in once:

```bash
source .venv/bin/activate
python scripts/setup_profile.py
```

A Chrome window opens. Sign into the Google account that will join meetings, then press Enter in the terminal. The session is saved in `chrome_profile/` and persists across restarts.

### 4. Verify audio devices

```bash
source .venv/bin/activate
python scripts/check_devices.py
```

Expected output:
```
Idx   In  Out  Rate    Name
----------------------------------------------------------------------
0     0    0   48000   Built-in Microphone
1     2    0   48000   BlackHole 2ch       <-- BlackHole
2     0   16   48000   BlackHole 16ch      <-- BlackHole
...

BlackHole device lookup:
  OK  Input  index (reading meeting audio):  1
  OK  Output index (writing bot speech):     2
  OK  All good! You can start Callisto.
```

### 5. Start the server

```bash
source .venv/bin/activate
uvicorn main:app --host 127.0.0.1 --port 8765 --reload
```

### 6. Join a meeting

```bash
curl -X POST http://127.0.0.1:8765/join \
  -H 'Content-Type: application/json' \
  -d '{"meeting_url": "https://meet.google.com/abc-defg-hij"}'
```

Or open the control panel at http://127.0.0.1:8765/ui

## Project Structure

```
callisto/
+-- main.py                      # FastAPI entry point (port 8765)
+-- config.py                    # Pydantic settings from .env
+-- session_manager.py           # Session registry and lifecycle
+-- requirements.txt             # Python dependencies
+-- .env.example                 # Environment variable template
+-- chrome_profile/              # Persistent Chrome profile (auto-created)
+-- audio/
|   +-- device_finder.py         # BlackHole device enumeration
+-- browser/
|   +-- playwright_driver.py     # Chrome launch + audio device switching
|   +-- google_meet.py           # Meet join/leave automation + WebRTC overrides
+-- pipeline/
|   +-- bot_pipeline.py          # Main pipeline orchestration + watchdog
|   +-- stt_processor.py         # Deepgram STT config
|   +-- tts_processor.py         # ElevenLabs/Cartesia TTS factory
|   +-- audio_resampler.py       # Mono-to-stereo conversion for BlackHole
|   +-- audio_level_logger.py    # Audio volume monitoring
+-- routers/
|   +-- bot_router.py            # REST API endpoints
|   +-- ws_router.py             # WebSocket transcript streaming
+-- models/
|   +-- schemas.py               # Pydantic request/response models
+-- scripts/
|   +-- setup_macos.sh           # Automated macOS setup
|   +-- check_devices.py         # Audio device verification
+-- ui/
    +-- index.html               # Web control panel
```

## API Reference

**Base URL:** `http://127.0.0.1:8765`

### POST /join

Deploy a bot to a Google Meet call. Returns immediately; the bot joins asynchronously.

```bash
curl -X POST http://127.0.0.1:8765/join \
  -H 'Content-Type: application/json' \
  -d '{
    "meeting_url": "https://meet.google.com/abc-defg-hij",
    "persona_name": "Aria",
    "system_prompt": "You are Aria, a helpful meeting assistant...",
    "context": "This is a standup meeting about the Q2 launch."
  }'
```

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `meeting_url` | string | Yes | Google Meet URL |
| `persona_name` | string | No | Bot display name (default: from .env) |
| `system_prompt` | string | No | Fully replaces the default LLM system prompt |
| `context` | string | No | Appended to the system prompt as meeting context |

**Response:**
```json
{ "session_id": "a1b2c3d4", "status": "joining" }
```

### POST /leave

```bash
curl -X POST http://127.0.0.1:8765/leave \
  -H 'Content-Type: application/json' \
  -d '{"session_id": "a1b2c3d4"}'
```

### GET /status/{session_id}

```bash
curl http://127.0.0.1:8765/status/a1b2c3d4
```

**Response:**
```json
{
  "session_id": "a1b2c3d4",
  "status": "in_meeting",
  "meeting_url": "https://meet.google.com/abc-defg-hij",
  "persona_name": "Aria",
  "joined_at": "2026-04-08T19:30:00Z",
  "participant_count": 5,
  "transcript": [
    {"speaker": "User", "text": "Hey Aria, what's the agenda?", "timestamp": "...", "direction": "in"},
    {"speaker": "Aria", "text": "The agenda is review Q2 goals.", "timestamp": "...", "direction": "out"}
  ],
  "error_message": null
}
```

Session states: `joining` | `in_meeting` | `listening` | `speaking` | `leaving` | `ended` | `error`

### GET /sessions

List all sessions.

```bash
curl http://127.0.0.1:8765/sessions
```

### GET /health

```bash
curl http://127.0.0.1:8765/health
```

```json
{ "status": "ok", "blackhole": "found", "active_sessions": 0, "max_sessions": 1 }
```

### WebSocket: /ws/transcript/{session_id}

Real-time transcript streaming. Connect after calling POST /join.

```
ws://127.0.0.1:8765/ws/transcript/a1b2c3d4
```

On connect, replays all existing transcript entries. New entries are pushed as they arrive. Send `"ping"` to keep alive (server responds `"pong"`).

**Message format:**
```json
{"speaker": "Aria", "text": "Hello everyone.", "timestamp": "...", "direction": "out"}
```

## Environment Variables

Create `.env` from `.env.example`. All settings are optional except API keys.

### Required

| Variable | Description |
|----------|-------------|
| `OPENAI_API_KEY` | OpenAI API key for LLM |
| `DEEPGRAM_API_KEY` | Deepgram API key for STT |
| `ELEVENLABS_API_KEY` | ElevenLabs API key for TTS (if using ElevenLabs) |
| `CARTESIA_API_KEY` | Cartesia API key for TTS (if using Cartesia) |

### LLM

| Variable | Default | Description |
|----------|---------|-------------|
| `OPENAI_MODEL` | `gpt-4o-mini` | OpenAI model for response generation |

### Speech-to-Text (Deepgram)

| Variable | Default | Description |
|----------|---------|-------------|
| `DEEPGRAM_MODEL` | `nova-2` | Deepgram model |
| `DEEPGRAM_LANGUAGE` | `en-US` | Language code |
| `DEEPGRAM_ENDPOINTING` | `200` | Milliseconds of silence to finalize utterance |

### Text-to-Speech

| Variable | Default | Description |
|----------|---------|-------------|
| `TTS_PROVIDER` | `deepgram` | `deepgram`, `elevenlabs`, or `cartesia` |
| `ELEVENLABS_VOICE_ID` | `21m00Tcm4TlvDq8ikWAM` | ElevenLabs voice (Rachel) |
| `ELEVENLABS_MODEL` | `eleven_turbo_v2_5` | ElevenLabs model |
| `ELEVENLABS_STABILITY` | `0.7` | Voice stability (0.0-1.0) |
| `ELEVENLABS_SIMILARITY_BOOST` | `0.8` | Voice similarity (0.0-1.0) |
| `ELEVENLABS_STYLE` | `0.0` | Style exaggeration (0.0-1.0) |
| `ELEVENLABS_USE_SPEAKER_BOOST` | `True` | Speaker clarity boost |
| `CARTESIA_VOICE_ID` | `829ccd10-...` | Cartesia voice ID |
| `CARTESIA_MODEL` | `sonic-2` | Cartesia model |
| `DEEPGRAM_TTS_VOICE` | `aura-asteria-en` | Deepgram Aura voice |
| `DEEPGRAM_TTS_MODEL` | `aura-2` | Deepgram TTS model |

### Bot Persona

| Variable | Default | Description |
|----------|---------|-------------|
| `BOT_PERSONA_NAME` | `Aria` | Display name in the meeting |
| `BOT_SYSTEM_PROMPT` | *(see config.py)* | LLM system prompt |

### Audio Devices

| Variable | Default | Description |
|----------|---------|-------------|
| `BLACKHOLE_INPUT_DEVICE_NAME` | `BlackHole 2ch` | Device that captures meeting audio |
| `BLACKHOLE_OUTPUT_DEVICE_NAME` | `BlackHole 16ch` | Device that injects bot audio |

### VAD (Voice Activity Detection)

| Variable | Default | Description |
|----------|---------|-------------|
| `VAD_STOP_SECS` | `0.8` | Seconds of silence before utterance ends |

### Conversation History

| Variable | Default | Description |
|----------|---------|-------------|
| `ENABLE_CONTEXT_SUMMARIZATION` | `True` | Automatically summarize older conversation history |
| `CONTEXT_SUMMARIZATION_MAX_TOKENS` | `12000` | Approximate context size that triggers summarization |
| `CONTEXT_SUMMARIZATION_MAX_UNSUMMARIZED_MESSAGES` | `24` | New messages before summarization can trigger |
| `CONTEXT_SUMMARY_TARGET_TOKENS` | `3000` | Token budget for generated summaries |
| `CONTEXT_SUMMARY_KEEP_MESSAGES` | `8` | Recent messages kept verbatim after summarization |

### Browser

| Variable | Default | Description |
|----------|---------|-------------|
| `CHROME_EXECUTABLE_PATH` | `/Applications/Google Chrome.app/.../Google Chrome` | Path to Chrome binary |
| `CHROME_PROFILE_DIR` | `./chrome_profile` | Persistent Chrome profile directory |

### Service

| Variable | Default | Description |
|----------|---------|-------------|
| `FASTAPI_HOST` | `127.0.0.1` | Bind address |
| `FASTAPI_PORT` | `8765` | API port |
| `CORS_ALLOW_ORIGINS` | `http://127.0.0.1:8765,http://localhost:8765` | Comma-separated browser origins allowed to call the API |
| `MAX_CONCURRENT_SESSIONS` | `1` | Max simultaneous bots (limited by audio routing) |
| `SILENCE_TIMEOUT_SEC` | `300` | Auto-leave after N seconds of silence |

## Audio Architecture

### Why Two BlackHole Devices?

Using two separate virtual audio devices prevents feedback loops:

```
BlackHole 2ch  (capture):  Chrome audio OUT --> Python reads meeting audio
BlackHole 16ch (playback): Python writes bot speech --> Chrome picks up as mic
```

If both directions used the same device, the bot would hear its own voice and enter a feedback loop.

### Audio Signal Chain

```
Meeting audio (48kHz stereo)
  |
  v
BlackHole 2ch (capture device)
  |
  v
LocalAudioTransport reads at 16kHz mono (SOXR downsamples)
  |
  v
Silero VAD (local, 0.2s start / 0.8s stop / 0.7 confidence)
  |
  v
Deepgram STT (nova-2, streaming, 200ms endpointing)
  |
  v
OpenAI LLM (streaming tokens, max 256 completion tokens)
  |
  v
TTS provider (Deepgram/Cartesia 48kHz mono, ElevenLabs 24kHz mono)
  |
  v
AudioResampler (mono --> stereo duplication for BlackHole)
  |
  v
LocalAudioTransport writes at 48kHz stereo
  |
  v
BlackHole 16ch (playback device)
  |
  v
Chrome picks up as microphone input
  |
  v
WebRTC Opus encode at 128kbps --> other meeting participants hear the bot
```

### System Audio Switching

During a bot session, `SwitchAudioSource` temporarily changes your Mac's default audio devices:

- System output --> `BlackHole 2ch` (so Chrome audio goes to Python)
- System input --> `BlackHole 16ch` (so Chrome mic reads from Python)

Devices are restored to their previous values when the session ends. This means **your other audio (music, notifications) is affected during a bot session**.

### WebRTC Quality Overrides

The bot injects JavaScript before joining the meeting to maximize audio quality:

1. **Disables Chrome audio processing** - AGC, noise suppression, echo cancellation OFF
2. **Sets content hint to "music"** - tells WebRTC to skip speech-specific processing
3. **Boosts Opus bitrate to 128kbps** - Chrome defaults to ~20kbps for speech
4. **Guards applyConstraints** - prevents Meet from re-enabling audio processing

### Canvas Avatar Camera

The bot also injects a lightweight browser-native avatar camera for Google Meet.
When Meet asks Chrome for a video track, Callisto returns a `canvas.captureStream()`
track instead of using a physical camera, OBS, or a native virtual-camera driver.
The canvas defaults to 1280x720 at 20fps and draws a local idle/speaking avatar
loop in the page, so the approach stays low-cost and avoids extra system video
software on macOS.

The avatar speaking state is approximate: the Pipecat TTS pipeline toggles the
canvas between idle and speaking while TTS audio frames are flowing. This is a
working presence cue, not phoneme-level lip sync. Future options such as paid
realistic avatar APIs or local talking-head generators can be layered in later,
but they are not required for v1 and should be evaluated separately for cost,
latency, and CPU impact.

## Debugging

### Debug Audio Output

Write bot audio to a WAV file for inspection:

```bash
DEBUG_AUDIO=1 uvicorn main:app --host 127.0.0.1 --port 8765
```

Writes to: `/tmp/callisto_debug_audio.wav` (48kHz stereo PCM)

### Key Log Messages

| Log | Meaning |
|-----|---------|
| `[Callisto] Boosted Opus bitrate in offer SDP` | WebRTC 128kbps override applied |
| `[Callisto] WARNING: Opus fmtp line NOT found` | WebRTC override FAILED - audio at ~20kbps |
| `[Callisto] FAILED to set audio sender maxBitrate` | Sender bitrate override failed |
| `[Callisto Avatar] Supplying canvas video track to Meet` | Avatar canvas camera track was provided to Meet |
| `[Callisto Avatar] speaking = true/false` | Avatar animation toggled with TTS activity |
| `Audio CLIPPING detected: peak=...` | Resampler overflow causing distortion |
| `[INPUT] peak_rms=...` | Meeting audio level (target: 5000-25000) |
| `[TTS_OUT] peak_rms=...` | TTS output level (target: 10000-25000) |
| `[TO_BLACKHOLE] peak_rms=...` | Final audio level going to BlackHole |

### Common Issues

**"BlackHole not found"**
```
Install both devices and reboot:
  brew install blackhole-2ch blackhole-16ch
  # Reboot Mac
```

**Bot joins but no audio / very quiet**
```bash
# Check if SDP override is working - look in Chrome DevTools console for:
#   [Callisto] Boosted Opus bitrate in offer SDP
# If you see WARNING about Opus fmtp line, the 128kbps override failed

# Check audio levels in server logs:
#   [TO_BLACKHOLE] peak_rms < 1000  --> audio too quiet
#   [TO_BLACKHOLE] peak_rms = 0     --> no audio reaching BlackHole
```

**Bot hears itself (feedback loop)**
```
Ensure you have TWO BlackHole devices (2ch AND 16ch).
Using a single device for both directions causes feedback.
```

**"Redirected to Google sign-in"**
```
Chrome profile needs authentication. Start the server, sign into Google
in the Chrome window that opens, then restart.
```

**System audio broken after crash**
```bash
# Manually restore audio devices:
SwitchAudioSource -s "MacBook Pro Speakers" -t output
SwitchAudioSource -s "MacBook Pro Microphone" -t input
```

## Known Limitations

1. **macOS only** - BlackHole and SwitchAudioSource are macOS-specific
2. **One session at a time** - System-wide audio switching prevents concurrent bots
3. **System audio hijacked during session** - Other apps lose audio while bot is active
4. **Chrome must run non-headless** - WebRTC audio/video requires a visible browser window
5. **Avatar sync is approximate** - The canvas avatar switches idle/speaking with TTS activity, not exact lip-sync

## License

Private / Internal

## Self-Face Lip-Sync Feasibility Spike

The current canvas avatar is the safe fallback. To test a more personal
"clone myself" path on a lightweight machine, use the benchmark harness before
integrating anything into the live Meet flow.

Private assets live under `.local/avatar/` and are git-ignored:

```text
.local/avatar/
  reference/input.mp4     # your private reference video, never commit this
  test/tts-short.wav      # short TTS sample for benchmarking
  cache/                  # backend preprocessing/cache files
  generated/              # generated lip-synced clips
```

Record a short reference clip with stable lighting, a front-facing face, and a
small resolution if possible. A wallpaper/fancy background is fine. Do not put
personal face/video assets in `assets/` or any tracked directory.

Example benchmark command using an external Wav2Lip-style backend you installed
outside the app environment:

```bash
python scripts/benchmark_lipsync.py \
  --reference .local/avatar/reference/input.mp4 \
  --audio .local/avatar/test/tts-short.wav \
  --output .local/avatar/generated/test.mp4 \
  --backend-command 'python /path/to/Wav2Lip/inference.py --face {reference} --audio {audio} --outfile {output}'
```

The command prints JSON with the audio duration, generation time, and a decision
band. Treat under ~5 seconds as promising, 5-15 seconds as optional/slow, and
over 15 seconds as a signal to fall back to a lighter photo-puppet/viseme path.
No third-party service should receive your face or bot audio unless explicitly
approved later.

### Current Local Backend Decision: Static Reference Only

A local OpenVINO Wav2Lip backend was tested privately under `.local/avatar/backend/`.
The full moving-video path worked, but it was too slow for live use on this
machine. Use the **static reference** mode only for the next prototype: it keeps
your face from one reference frame and lip-syncs the mouth against short bot
responses.

Measured private benchmark results on the local machine:

| Mode | Audio length | Generation time | Band | Notes |
|------|--------------|-----------------|------|-------|
| Moving reference video | 12.64s | 54.78s | red | Too slow for live bot replies |
| Static reference frame | 12.64s | 24.46s | red | Better, still too slow for long replies |
| Static low-res reference | 4.0s | 9.18s | yellow | Best local option; usable only as delayed/optional mode |

Recommended benchmark command shape after the private backend is installed:

```bash
python scripts/benchmark_lipsync.py \
  --reference .local/avatar/reference/input.mp4 \
  --audio .local/avatar/test/tts-4s.wav \
  --output .local/avatar/generated/ov-wav2lip-static-4s-rf4.mp4 \
  --backend-command '.local/avatar/backend/venv/bin/python .local/avatar/backend/run_ov_wav2lip.py --reference {reference} --audio {audio} --output {output} --resize-factor 4 --face-det-batch-size 1 --wav2lip-batch-size 32 --static'
```

Do not integrate the moving-reference mode into the live bot. The next safe
integration should be: generate a short static-reference clip with a timeout,
play it in the existing canvas if ready, and otherwise keep the current generic
canvas avatar fallback.
