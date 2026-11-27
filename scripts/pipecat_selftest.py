"""Offline self-test for the legacy Pipecat pipeline (PIPELINE_MODE=pipecat).

Needs requirements.txt installed (pipecat-ai, pyaudio, soxr). No network, no API calls,
no audio devices: it constructs every Pipecat service Callisto builds (with dummy keys)
and drives Callisto's custom frame processors with synthetic frames.

    python -W error::DeprecationWarning scripts/pipecat_selftest.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import warnings
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from pipecat.frames.frames import (  # noqa: E402
    LLMContextFrame,
    LLMRunFrame,
    LLMTextFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
)
from pipecat.tests.utils import run_test  # noqa: E402

import pipeline.bot_pipeline as bp  # noqa: E402
from pipeline.audio_level_logger import AudioLevelLogger  # noqa: E402
from pipeline.audio_resampler import AudioResampler  # noqa: E402
from pipeline.stt_processor import build_stt  # noqa: E402
from pipeline.tts_processor import build_tts  # noqa: E402


def construct_services() -> None:
    build_stt(api_key="dummy")
    for provider in ("deepgram", "elevenlabs", "cartesia"):
        build_tts(provider=provider, api_key="dummy", voice_id="v", model="", sample_rate=48000)
    llm = bp.OpenAILLMService(api_key="dummy", settings=bp.OpenAILLMService.Settings(
        model="gpt-4o-mini", max_completion_tokens=256))
    ctx = bp.LLMContext(messages=[{"role": "system", "content": "hi"}])
    pair = bp.LLMContextAggregatorPair(
        ctx, user_params=bp.LLMUserAggregatorParams(user_mute_strategies=[bp.AlwaysUserMuteStrategy()]))
    pair.user(), pair.assistant()
    bp.VADProcessor(vad_analyzer=bp.SileroVADAnalyzer(
        params=bp.VADParams(stop_secs=0.8, start_secs=0.2, confidence=0.7)))
    bp.LocalAudioTransportParams(audio_in_enabled=True, audio_out_enabled=True, audio_in_sample_rate=16000,
                                 audio_out_sample_rate=48000, audio_in_channels=1, audio_out_channels=2,
                                 audio_out_10ms_chunks=4, input_device_index=0, output_device_index=1)
    bp.PipelineWorker(bp.Pipeline([bp.LLMFullResponseAggregator(), llm]), params=bp.PipelineParams())
    print("services: OK")


async def drive_processors() -> None:
    bp.WorkerRunner(handle_sigint=False)  # needs a running loop, as in run_bot_session
    heard: list[tuple[str, str]] = []
    await run_test(bp.TranscriptLogger(callback=lambda p, t: heard.append((p, t))),
                   frames_to_send=[TranscriptionFrame(text="hello there", user_id="u1", timestamp="t")],
                   expected_down_frames=[TranscriptionFrame])
    assert heard == [("u1", "hello there")], heard

    muted = SimpleNamespace(is_muted=True, session_id="s")
    live = SimpleNamespace(is_muted=False, session_id="s")
    ctx = bp.LLMContext()
    await run_test(bp.MutedLLMRequestGate(muted), frames_to_send=[LLMContextFrame(context=ctx), LLMRunFrame()],
                   expected_down_frames=[])
    await run_test(bp.MutedLLMRequestGate(live), frames_to_send=[LLMContextFrame(context=ctx)],
                   expected_down_frames=[LLMContextFrame])
    await run_test(bp.MutedAssistantFrameGate(muted), frames_to_send=[LLMTextFrame(text="x")],
                   expected_down_frames=[])

    mono = np.full(480, 1000, dtype=np.int16).tobytes()  # 20 ms @ 24 kHz
    down, _ = await run_test(AudioResampler(target_rate=48000, output_channels=2),
                             frames_to_send=[TTSAudioRawFrame(audio=mono, sample_rate=24000, num_channels=1)],
                             expected_down_frames=[TTSAudioRawFrame])
    assert down[0].sample_rate == 48000 and down[0].num_channels == 2, down[0]
    await run_test(AudioLevelLogger("T"),
                   frames_to_send=[TTSAudioRawFrame(audio=mono, sample_rate=24000, num_channels=1)],
                   expected_down_frames=[TTSAudioRawFrame])
    await run_test(bp.MutedAudioOutputGate(muted),
                   frames_to_send=[TTSAudioRawFrame(audio=mono, sample_rate=24000, num_channels=1)],
                   expected_down_frames=[])

    speaking: list[bool] = []

    async def on_change(s: bool) -> None:
        speaking.append(s)

    await run_test(bp.AvatarSpeakingNotifier(on_speaking_change=on_change),
                   frames_to_send=[TTSAudioRawFrame(audio=mono, sample_rate=24000, num_channels=1)],
                   expected_down_frames=[TTSAudioRawFrame])
    await asyncio.sleep(0.05)
    assert speaking[:1] == [True], speaking
    print("processors: OK")


if __name__ == "__main__":
    warnings.simplefilter("error", DeprecationWarning)
    construct_services()
    asyncio.run(drive_processors())
    print("PASS")
