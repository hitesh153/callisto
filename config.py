"""
Callisto — Configuration
All settings read from .env file via pydantic-settings.
Platform-aware defaults for macOS and Linux.
"""
import platform
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict

_IS_MAC = platform.system() == "Darwin"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # === LLM: OpenAI ===
    openai_api_key: str
    openai_model: str = "gpt-4o-mini"

    # === STT: Deepgram ===
    deepgram_api_key: str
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
    fastapi_host: str = "127.0.0.1"
    fastapi_port: int = 8765
    max_concurrent_sessions: int = 1
    silence_timeout_sec: int = 300  # auto-leave after 5min of silence


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton — import this everywhere."""
    return Settings()
