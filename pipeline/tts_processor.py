"""
Callisto — TTS Processor (ElevenLabs / Cartesia)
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
):
    """
    Return a configured TTS service for the Pipecat pipeline.

    Providers:
      - elevenlabs: ElevenLabs Flash v2.5 (~75ms TTFB, high quality)
      - cartesia:   Cartesia Sonic-2 (~80ms TTFB, fallback)
    """
    if provider == "elevenlabs":
        from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

        logger.info("TTS: ElevenLabs (model=%s, voice=%s, rate=%d)", model, voice_id, sample_rate)
        settings = ElevenLabsTTSService.Settings(
            voice=voice_id,
            model=model or "eleven_flash_v2_5",
            stability=0.5,
            similarity_boost=0.75,
        )
        return ElevenLabsTTSService(
            api_key=api_key,
            sample_rate=sample_rate,
            settings=settings,
        )
    else:
        from pipecat.services.cartesia.tts import CartesiaTTSService

        logger.info("TTS: Cartesia (model=%s, voice=%s, rate=%d)", model, voice_id, sample_rate)
        return CartesiaTTSService(
            api_key=api_key,
            voice_id=voice_id,
            model=model or "sonic-2",
            sample_rate=sample_rate,
        )
