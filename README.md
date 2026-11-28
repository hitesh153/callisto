# Callisto - AI Meeting Bot for Google Meet

> **Relay mode (branch `feat/livekit-relay`, default).** Callisto is now a thin meeting
> connector for the Converscient platform: it joins Google Meet **as a guest** in Chrome
> (Xvfb + PulseAudio, in Docker) and relays meeting audio both ways into a LiveKit room.
> All agent logic (e.g. live translation) runs in the platform worker. The Pipecat pipeline
> below is still available with `PIPELINE_MODE=pipecat`. See [Relay mode](#relay-mode-docker).

Self-hosted AI bot that joins Google Meet calls, listens to the conversation, and responds with voice. Built on Playwright browser automation, Pipecat voice pipeline, and BlackHole virtual audio routing on macOS.

## How It Works

```
Google Meet (Chrome)
  |
  |-- Audio OUT --> BlackHole 2ch --> Pipecat Pipeline --> Deepgram STT --> OpenAI LLM
  |                                                                            |
  |-- Mic IN  <-- BlackHole 16ch <-- Pipecat Pipeline <-- ElevenLabs TTS <-----+
```

The bot joins a Google Meet call as a browser participant via Playwright, routes meeting audio through BlackHole virtual audio devices into a Pipecat voice pipeline, transcribes speech with Deepgram, generates responses with an LLM, synthesizes voice with ElevenLabs, and injects it back into the meeting.

## Prerequisites

- **macOS** (required - BlackHole and SwitchAudioSource are macOS-only)
- **Python 3.12+** (3.13 recommended; numpy 2.5 needs >= 3.12)
- **Google Chrome** installed at `/Applications/Google Chrome.app`
- **Homebrew**

### API Keys Required

| Service | Purpose | Get Key |
|---------|---------|---------|
| **OpenAI** | LLM (gpt-4o-mini) | https://platform.openai.com/api-keys |
| **Deepgram** | Speech-to-Text (nova-2) | https://deepgram.com ($200 free credit) |
| **ElevenLabs** | Text-to-Speech (turbo v2.5) | https://elevenlabs.io |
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
uvicorn main:app --host 127.0.0.1 --port 8765
```

A Chrome window opens. Navigate to https://accounts.google.com, sign into the Google account that will join meetings, then stop the server (`Ctrl+C`). The session is saved in `chrome_profile/` and persists across restarts.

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
| `TTS_PROVIDER` | `elevenlabs` | `elevenlabs` or `cartesia` |
| `ELEVENLABS_VOICE_ID` | `21m00Tcm4TlvDq8ikWAM` | ElevenLabs voice (Rachel) |
| `ELEVENLABS_MODEL` | `eleven_turbo_v2_5` | ElevenLabs model |
| `ELEVENLABS_STABILITY` | `0.7` | Voice stability (0.0-1.0) |
| `ELEVENLABS_SIMILARITY_BOOST` | `0.8` | Voice similarity (0.0-1.0) |
| `ELEVENLABS_STYLE` | `0.0` | Style exaggeration (0.0-1.0) |
| `ELEVENLABS_USE_SPEAKER_BOOST` | `True` | Speaker clarity boost |
| `CARTESIA_VOICE_ID` | `829ccd10-...` | Cartesia voice ID |
| `CARTESIA_MODEL` | `sonic-2` | Cartesia model |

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

### Browser

| Variable | Default | Description |
|----------|---------|-------------|
| `CHROME_EXECUTABLE_PATH` | `/Applications/Google Chrome.app/.../Google Chrome` | Path to Chrome binary |
| `CHROME_PROFILE_DIR` | `./chrome_profile` | Persistent Chrome profile directory |

### Service

| Variable | Default | Description |
|----------|---------|-------------|
| `FASTAPI_HOST` | `127.0.0.1` | Bind address |
| `FASTAPI_PORT` | `8765` | API port (falls back to the platform's `PORT`) |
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
ElevenLabs TTS (48kHz mono, per-sentence synthesis)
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
4. **No conversation history trimming** - Context grows unboundedly in long meetings (>1 hour may hit token limits)
5. **Chrome must run non-headless** - WebRTC audio requires a visible browser window

## License

Private / Internal


## Relay mode (Docker)

```
Google Meet (Chrome, guest) --plays--> callisto_input --parec--> track "meeting-audio" --> LiveKit room
Google Meet mic <-- callisto_mic (= callisto_output.monitor) <--pacat-- every remote audio track <--+
                                                                         (e.g. the platform's translation)
```

Build and run (amd64 = Render / VPS; on Apple Silicon this runs under emulation and works, just slower):

```bash
docker build --platform linux/amd64 -t callisto:relay .
docker run -d --name callisto --platform linux/amd64 --shm-size=1g \
  -p 127.0.0.1:8765:8765 -e CALLISTO_INTERNAL_KEY=$(openssl rand -hex 32) callisto:relay
curl 127.0.0.1:8765/health
```

Fallback browser for arm64 hosts (Playwright Chromium, native): `docker build --build-arg BROWSER=chromium -t callisto:relay-arm64 .`
Legacy Pipecat pipeline in the image: `--build-arg WITH_PIPECAT=true` and `-e PIPELINE_MODE=pipecat` (+ its API keys).

`docker/entrypoint.sh` replaces the systemd units of `scripts/setup_linux.sh`: it starts PulseAudio, loads
`callisto_output`, `callisto_mic`, `callisto_input`, sets the defaults (sink `callisto_input`, source `callisto_mic`),
starts `Xvfb :99`, then `uvicorn main:app`.

### HTTP contract (all but `/health` need `X-Internal-Key`)

| Route | Body / result |
|---|---|
| `POST /join` | `{meeting_url, persona_name?, livekit_url, livekit_token, callback_url?, callback_secret?, guest=true}` → `{session_id, status:"joining"}`. `meeting_url` must be `https://meet.google.com/abc-defg-hij` (rebuilt from the code; anything else is 422). One session at a time (429). |
| `POST /leave` | `{session_id}` |
| `GET /status/{id}`, `GET /sessions` | session status |
| `GET /health` | `{status, pipeline_mode, audio_devices, active_sessions, max_sessions}` (no auth) |

Status flow: `joining → waiting_admission → in_meeting → leaving → ended`, or `error` (sign-in wall, host denied,
not admitted within `GUEST_ADMISSION_TIMEOUT_SEC`, LiveKit failure). Every change is POSTed to `callback_url` as
`{session_id, status, error_message, participant_count}` with header `X-Callisto-Secret`; `ended`/`error` are final.
The session leaves on meeting end, the LiveKit room closing, `SILENCE_TIMEOUT_SEC` without meeting/agent audio, or
`MAX_SESSION_SEC`.

### Selftests (inside the container)

```bash
docker exec -e LIVEKIT_URL -e LIVEKIT_API_KEY -e LIVEKIT_API_SECRET callisto python scripts/relay_selftest.py
docker exec callisto python scripts/browser_audio_selftest.py
```

`relay_selftest.py` (no browser): a WAV into `callisto_input` reaches a second LiveKit participant; a tone published
into the room is heard on `callisto_output.monitor`; that tone does not leak into `callisto_input.monitor`.
`browser_audio_selftest.py`: Chrome's output lands on `callisto_input`, and Chrome's `getUserMedia` mic hears
`callisto_output`.

`STUB_MEET=true` (dev only) sends Chrome to `ui/stub/meet.html`, a local page that mimics the Meet lobby
("Ask to join" → "Asking to be let in…" → "Leave call") and plays English speech, so the whole join → relay →
callback path runs without a real meeting.

`/docs`, `/redoc` and `/openapi.json` are not served (they would expose the API without the key). Set
`CALLISTO_ENABLE_DOCS=true` on a local dev instance to turn them on.

The old control panel (`/ui`) is not served in this branch: every route needs the internal key and the page does
not send one.

### Unit tests

```bash
python3.13 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m pytest -q
```

Pipecat mode has an offline self-test (no keys, no network, no audio devices): with `requirements.txt` installed,
`python -W error::DeprecationWarning scripts/pipecat_selftest.py` (inside a `WITH_PIPECAT=true` image too).

### Versions

- Image `python:3.13-slim-trixie` (Debian 13). trixie renamed `libasound2` to `libasound2t64`; Google Chrome's
  `.deb` from dl.google.com installs as-is.
- LiveKit: `livekit` 1.3.0 (rtc) and `livekit-api` 2.0.1. The platform worker's livekit-agents 1.9.0 pins
  `livekit==1.2.1` and `livekit-api<2`; that does not bind Callisto (separate process and image, it only talks to
  the same LiveKit server). livekit-api 2.0 only moved to livekit-protocol 2.x; `AccessToken`, `VideoGrants`,
  `LiveKitAPI` and `DeleteRoomRequest` (used by `scripts/relay_selftest.py`) are unchanged.
- Pipecat (legacy mode): `pipecat-ai` 1.17.0. Migration from 0.0.108: `OpenAILLMContext` -> `LLMContext`;
  `PipelineParams(allow_interruptions=False)` (silently ignored in 1.x) -> `AlwaysUserMuteStrategy` on the user
  aggregator; `PipelineTask`/`PipelineRunner` -> `PipelineWorker`/`WorkerRunner`; TTS/LLM voice and model go in
  `Settings`; the `silero`/`elevenlabs`/`cartesia` extras are gone (in core). The 1.x user aggregator also adds
  Smart Turn v3 end-of-turn detection by default. Verified offline only (`scripts/pipecat_selftest.py`), not
  against live Deepgram/OpenAI/TTS.

### Real Google Meet (guest)

The bot joins without a Google account, so the host must allow guests and admit it ("Ask to join"). Workspace
meetings that only allow signed-in or same-domain users end in `error` with a clear message.

### Founder: real Google Meet test (guest)

1. `docker run -d --name callisto --platform linux/amd64 --shm-size=1g -p 127.0.0.1:8765:8765 -e CALLISTO_INTERNAL_KEY=<key> callisto:relay`
2. Point the platform backend at it (`CALLISTO_URL=http://127.0.0.1:8765`, same `CALLISTO_INTERNAL_KEY`,
   `PUBLIC_BACKEND_URL=http://host.docker.internal:8000`) and run a local worker (see the platform's
   `worker/messaging/README.md`, "Send to meeting").
3. Host a Google Meet that allows guests, click "Send to meeting" on the agent, and admit the bot within
   `GUEST_ADMISSION_TIMEOUT_SEC` (120 s). Speak English; the bot speaks the translation into the meeting.
4. Debug screenshots land in the container at `/tmp/callisto_meet_debug_*.png` (`docker cp callisto:/tmp/. ./shots`).

### Render deploy (not done yet; founder decision)

- New **Private Service** (Docker, this repo, branch `feat/livekit-relay`, `Dockerfile`), region = the backend's.
  A private service is reachable only from your other Render services, so the API is never public. Render builds
  `linux/amd64`, so Google Chrome is used.
- Instance with at least 2 GB RAM (Chrome + Xvfb + PulseAudio); one instance, no autoscaling (one meeting at a time).
  Render has no `--shm-size`; Chrome already runs with `--disable-dev-shm-usage` on Linux.
- Env: `CALLISTO_INTERNAL_KEY` (generate, 64 hex), `FASTAPI_PORT=8765` (or Render's `PORT`), optional
  `GUEST_ADMISSION_TIMEOUT_SEC`, `SILENCE_TIMEOUT_SEC`, `MAX_SESSION_SEC`. Never set `STUB_MEET` there.
- Backend env: `CALLISTO_URL=http://<private-service-host>:8765`, the same `CALLISTO_INTERNAL_KEY`,
  `PUBLIC_BACKEND_URL=<the backend's own URL reachable from Callisto>`. The worker needs `GOOGLE_API_KEY` and
  `GEMINI_TRANSLATION_API_VERSION=v1alpha`.
- Health check path: `/health`.
