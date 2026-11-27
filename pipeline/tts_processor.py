"""
Callisto — TTS Processor (ElevenLabs / Cartesia / Deepgram)
Provider-aware factory that returns a configured TTS service
ready to drop into a Pipecat pipeline.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def build_tts(
    provider: str = "elevenlabs",
    api_key: str = "",
    voice_id: str = "",
    model: str = "",
    sample_rate: int = 24000,
    stability: float = 0.7,
    similarity_boost: float = 0.8,
    style: float = 0.0,
    use_speaker_boost: bool = True,
):
    """
    Return a configured TTS service for the Pipecat pipeline.

    Providers:
      - elevenlabs: ElevenLabs Turbo v2.5 (~100ms TTFB, high quality)
      - cartesia:   Cartesia Sonic-2 (~80ms TTFB, fallback)
      - deepgram:   Deepgram Aura (~90ms TTFB, native 48kHz, single-vendor with STT)
    """
    if provider == "elevenlabs":
        from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

        logger.info("TTS: ElevenLabs (model=%s, voice=%s, rate=%d)", model, voice_id, sample_rate)
        settings = ElevenLabsTTSService.Settings(
            voice=voice_id,
            model=model or "eleven_turbo_v2_5",
            stability=stability,
            similarity_boost=similarity_boost,
            style=style,
            use_speaker_boost=use_speaker_boost,
        )
        return ElevenLabsTTSService(
            api_key=api_key,
            sample_rate=sample_rate,
            settings=settings,
        )
    elif provider == "deepgram":
        from pipecat.services.deepgram.tts import DeepgramTTSService

        logger.info("TTS: Deepgram Aura (model=%s, voice=%s, rate=%d)", model, voice_id, sample_rate)
        # Deepgram Aura selects the model through the voice name (e.g.
        # "aura-2-thalia-en"); there is no separate model parameter.
        return DeepgramTTSService(
            api_key=api_key,
            sample_rate=sample_rate,
            encoding="linear16",
            settings=DeepgramTTSService.Settings(voice=voice_id or "aura-asteria-en"),
        )
    else:
        from pipecat.services.cartesia.tts import CartesiaTTSService

        logger.info("TTS: Cartesia (model=%s, voice=%s, rate=%d)", model, voice_id, sample_rate)
        return CartesiaTTSService(
            api_key=api_key,
            sample_rate=sample_rate,
            settings=CartesiaTTSService.Settings(voice=voice_id, model=model or "sonic-2"),
        )
