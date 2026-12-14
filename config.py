"""
Callisto — Configuration
All settings read from .env file via pydantic-settings.
Platform-aware defaults for macOS and Linux.
"""
import platform
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_IS_MAC = platform.system() == "Darwin"

DEFAULT_INTERNAL_KEY = "change-me-callisto-internal-key"
_INSECURE_PREFIXES = ("change-me", "default", "your-")


def is_loopback(host: str) -> bool:
    return (host or "").strip().lower() in ("127.0.0.1", "localhost", "::1")


def insecure_key(key: str) -> bool:
    key = key or ""
    return len(key) < 32 or key.lower().startswith(_INSECURE_PREFIXES)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # === Pipeline ===
    # "relay" (default): meeting audio <-> a LiveKit room; all agent logic lives
    # in the platform worker, so no AI keys are needed here.
    # "pipecat": the original local VAD -> STT -> LLM -> TTS pipeline (needs the
    # keys below and the full requirements.txt).
    pipeline_mode: Literal["relay", "pipecat"] = "relay"

    # === Service auth ===
    # Every route except /health requires X-Internal-Key. A weak/default key is
    # refused at startup unless the server binds to loopback only.
    callisto_internal_key: str = DEFAULT_INTERNAL_KEY

    # === LiveKit relay ===
    livekit_url: str = ""                 # default when /join does not pass one
    relay_sample_rate: int = 48000
    relay_track_name: str = "meeting-audio"
    # PulseAudio *names* (not descriptions) used by relay mode.
    pulse_meeting_sink: str = "callisto_input"    # Chrome plays the meeting here
    pulse_bot_sink: str = "callisto_output"       # relay writes agent audio here
    pulse_bot_source: str = "callisto_mic"        # = callisto_output.monitor, Chrome's mic

    # === Guest join ===
    guest_admission_timeout_sec: int = 120   # wait for the host to admit the bot
    # Saved Google sign-in (Playwright storage_state JSON: cookies for a bot
    # Google account). When the file exists the bot joins signed in, because
    # Meet refuses anonymous guests from cloud IPs. On Render: a Secret File.
    # Create it with scripts/capture_google_signin.py. It is a credential.
    google_auth_state_file: str = "/etc/secrets/google-auth-state.json"
    max_session_sec: int = 3 * 3600          # hard cap per meeting session
    # Dev/test only: Chrome is sent to a local stub page that mimics the Meet
    # lobby instead of meet.google.com (the requested URL is still validated).
    stub_meet: bool = False

    # === LLM: OpenAI (pipecat mode only) ===
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    # === STT: Deepgram ===
    deepgram_api_key: str = ""
    deepgram_model: str = "nova-2"
    deepgram_language: str = "en-US"
    deepgram_endpointing: int = 200  # ms of silence to finalize utterance

    # === TTS Provider ===
    tts_provider: str = "elevenlabs"  # "elevenlabs", "cartesia", or "deepgram"

    # === TTS: ElevenLabs (primary) ===
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = "21m00Tcm4TlvDq8ikWAM"  # Rachel
    elevenlabs_model: str = "eleven_turbo_v2_5"
    elevenlabs_stability: float = 0.7
    elevenlabs_similarity_boost: float = 0.8
    elevenlabs_style: float = 0.0
    elevenlabs_use_speaker_boost: bool = True

    # === TTS: Deepgram Aura (native 48kHz, single-vendor with STT) ===
    deepgram_tts_voice: str = "aura-asteria-en"
    deepgram_tts_model: str = "aura-2"

    # === TTS: Cartesia (fallback) ===
    cartesia_api_key: str = ""
    cartesia_voice_id: str = "829ccd10-f8b3-43cd-b8a0-4aeaa81f3b30"
    cartesia_model: str = "sonic-2"

    # === Bot Persona ===
    bot_persona_name: str = "Aria"
    bot_system_prompt: str = (
        "You are Aria, a helpful AI assistant participating in this meeting. "
        "Keep responses concise and conversational — 1 to 3 sentences. "
        "You are speaking out loud, so avoid markdown, bullet points, or lists. "
        "If you don't understand something, ask a short clarifying question."
    )

    # === Audio (virtual audio devices — platform-aware) ===
    # macOS: BlackHole 2ch / BlackHole 16ch
    # Linux: PulseAudio null sinks (Callisto_Input / Callisto_Output)
    # These names are matched case-insensitively against PyAudio device names.
    blackhole_input_device_name: str = (
        "BlackHole 2ch" if _IS_MAC else "Callisto_Input"
    )
    blackhole_output_device_name: str = (
        "BlackHole 16ch" if _IS_MAC else "Callisto_Output"
    )

    # === VAD tuning ===
    vad_stop_secs: float = 0.8  # seconds of silence before utterance ends

    # === Linux audio tuning ===
    pulse_latency_msec: int = 60
    audio_out_10ms_chunks: int = 8

    # === Browser ===
    chrome_executable_path: str = (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        if _IS_MAC
        else "/usr/bin/google-chrome"
    )
    chrome_profile_dir: str = "./chrome_profile"

    # === Service ===
    # dev | prod. prod refuses dev-only switches (STUB_MEET) at startup.
    environment: str = "dev"
    fastapi_host: str = "127.0.0.1"
    # FASTAPI_PORT, else the platform's PORT (e.g. Render), else 8765.
    fastapi_port: int = Field(8765, validation_alias=AliasChoices("FASTAPI_PORT", "PORT", "fastapi_port"))
    max_concurrent_sessions: int = 1
    silence_timeout_sec: int = 300  # auto-leave after 5min of silence


def check_startup_security(settings: "Settings") -> None:
    """Refuse a weak internal key unless bound to loopback, and the stub Meet
    page when ENVIRONMENT=prod. (Off loopback the stub is still allowed outside
    prod: the local Docker E2E binds 0.0.0.0 inside the container; it is logged
    as a warning.)"""
    loopback = is_loopback(settings.fastapi_host)
    if settings.stub_meet and (settings.environment or "").strip().lower() in ("prod", "production"):
        raise RuntimeError("STUB_MEET must not be set when ENVIRONMENT=prod (it replaces Google Meet with a local page).")
    if insecure_key(settings.callisto_internal_key) and not loopback:
        raise RuntimeError(
            f"CALLISTO_INTERNAL_KEY is missing/weak but FASTAPI_HOST={settings.fastapi_host} is not loopback; "
            "set a random key of at least 32 characters (e.g. `openssl rand -hex 32`)."
        )
    if settings.pipeline_mode == "pipecat" and not (settings.openai_api_key and settings.deepgram_api_key):
        raise RuntimeError("PIPELINE_MODE=pipecat needs OPENAI_API_KEY and DEEPGRAM_API_KEY")


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton — import this everywhere."""
    return Settings()
