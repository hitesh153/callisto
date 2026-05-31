"""
Callisto — Configuration
All settings read from .env file via pydantic-settings.
"""
from functools import lru_cache
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    deepgram_diarize: bool = True  # Assign speaker numbers to transcribed words

    # === TTS Provider ===
    tts_provider: Literal["deepgram", "elevenlabs", "cartesia"] = "deepgram"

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

    # === Audio (macOS BlackHole — dual devices) ===
    blackhole_input_device_name: str = "BlackHole 2ch"   # Chrome meeting audio → Python
    blackhole_output_device_name: str = "BlackHole 16ch"  # Python TTS → Chrome mic

    # === VAD tuning ===
    vad_stop_secs: float = 0.8  # seconds of silence before utterance ends

    # === Conversation history ===
    enable_context_summarization: bool = True
    context_summarization_max_tokens: int = 12000
    context_summarization_max_unsummarized_messages: int = 24
    context_summary_target_tokens: int = 3000
    context_summary_keep_messages: int = 8

    # === Browser ===
    chrome_executable_path: str = (
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    )
    chrome_profile_dir: str = "./chrome_profile"
    meet_caption_capture_enabled: bool = True
    meet_caption_poll_interval_sec: float = 0.7

    # === Service ===
    fastapi_host: str = "127.0.0.1"
    fastapi_port: int = 8765
    cors_allow_origins: str = "http://127.0.0.1:8765,http://localhost:8765"
    max_concurrent_sessions: int = 1
    silence_timeout_sec: int = 300  # auto-leave after 5min of silence

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_allow_origins.split(",") if origin.strip()]

    @model_validator(mode="after")
    def _validate_selected_tts_provider(self):
        if self.tts_provider == "elevenlabs" and not self.elevenlabs_api_key:
            raise ValueError("ELEVENLABS_API_KEY is required when TTS_PROVIDER=elevenlabs")
        if self.tts_provider == "cartesia" and not self.cartesia_api_key:
            raise ValueError("CARTESIA_API_KEY is required when TTS_PROVIDER=cartesia")
        return self


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton — import this everywhere."""
    return Settings()
