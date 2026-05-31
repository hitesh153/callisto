"""
Callisto — STT Processor (Deepgram Nova-2)
Thin config wrapper around Pipecat's built-in DeepgramSTTService.
Pipecat handles the Deepgram WebSocket connection internally.
"""
from __future__ import annotations

from pipecat.services.deepgram.stt import DeepgramSTTService, DeepgramSTTSettings


def build_stt(
    api_key: str,
    model: str = "nova-2",
    language: str = "en-US",
    endpointing: int = 200,
    diarize: bool = True,
) -> DeepgramSTTService:
    """
    Return a configured DeepgramSTTService ready to drop into a Pipecat pipeline.

    Settings:
      - nova-2: best accuracy/speed balance
      - smart_format: adds punctuation automatically
      - interim_results=False: only fire on final transcripts (avoids duplicate LLM calls)
      - endpointing: ms of silence triggers end-of-utterance (lower = faster response)
      - diarize: attaches speaker numbers to individual words when available
    """
    settings = DeepgramSTTSettings(
        model=model,
        language=language,
        smart_format=True,
        interim_results=False,
        endpointing=endpointing,
        diarize=diarize,
    )

    return DeepgramSTTService(
        api_key=api_key,
        sample_rate=16000,
        settings=settings,
    )
