"""
Callisto — Bot Pipeline
Assembles the full Pipecat voice pipeline and manages the session run loop.

Pipeline (dual BlackHole devices):
  LocalAudioInputTransport (BlackHole 2ch — meeting audio)
    → VADProcessor          [LOCAL — Silero, gates audio on speech]
    → DeepgramSTTService    [API — speech to text]
    → OpenAILLMProcessor    [API — GPT-4o-mini response]
    → ElevenLabsTTSService  [API — text to speech]
    → LocalAudioOutputTransport (BlackHole 16ch — bot speech to Chrome mic)
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from playwright.async_api import async_playwright

from audio.device_finder import find_blackhole_device_pair, BlackHoleNotFoundError
from browser.playwright_driver import (
    launch_browser,
    close_browser,
    get_current_audio_output,
    get_current_audio_input,
    set_audio_output,
    set_audio_input,
)
from browser.google_meet import GoogleMeetDriver, GoogleMeetError
from config import get_settings
from models.schemas import TranscriptEntry
from pipeline.stt_processor import build_stt
from pipeline.tts_processor import build_tts
from pipeline.llm_processor import OpenAILLMProcessor
from pipeline.audio_resampler import AudioResampler

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineTask, PipelineParams
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.transports.local.audio import LocalAudioTransport, LocalAudioTransportParams

if TYPE_CHECKING:
    from session_manager import BotSession

logger = logging.getLogger(__name__)


async def run_bot_session(session: "BotSession") -> None:
    settings = get_settings()
    prev_output = get_current_audio_output()
    prev_input = get_current_audio_input()

    try:
        # ------------------------------------------------------------------
        # 1. Locate BlackHole device indices (dual devices)
        # ------------------------------------------------------------------
        try:
            bh = find_blackhole_device_pair(
                input_device_name=settings.blackhole_input_device_name,
                output_device_name=settings.blackhole_output_device_name,
            )
        except BlackHoleNotFoundError as e:
            await session.set_error(str(e))
            return

        # ------------------------------------------------------------------
        # 2. Switch system audio to BlackHole (crossed routing)
        #    System output → BlackHole 2ch  (Chrome sends meeting audio here, Python reads)
        #    System input  → BlackHole 16ch (Chrome picks up bot speech from here, Python writes)
        # ------------------------------------------------------------------
        set_audio_output(settings.blackhole_input_device_name)
        set_audio_input(settings.blackhole_output_device_name)

        # ------------------------------------------------------------------
        # 3. Launch browser + join Google Meet
        # ------------------------------------------------------------------
        session.update_status("joining")

        async with async_playwright() as pw:
            context = await launch_browser(
                pw,
                settings.chrome_executable_path,
                settings.chrome_profile_dir,
            )
            meet = GoogleMeetDriver(context)

            try:
                await meet.join(session.meeting_url, session.persona_name)
            except GoogleMeetError as e:
                await session.set_error(f"Failed to join meeting: {e}")
                await close_browser(context)
                return

            session.update_status("in_meeting")
            session.joined_at = datetime.now(timezone.utc)
            logger.info("Session %s is now in the meeting", session.session_id)

            # ------------------------------------------------------------------
            # 4. Build transcript callbacks
            # ------------------------------------------------------------------
            def on_heard(speaker: str, text: str) -> None:
                entry = TranscriptEntry(
                    speaker=speaker,
                    text=text,
                    timestamp=datetime.now(timezone.utc),
                    direction="in",
                )
                session.append_transcript(entry)
                session.update_status("listening")

            def on_spoken(text: str) -> None:
                entry = TranscriptEntry(
                    speaker=session.persona_name,
                    text=text,
                    timestamp=datetime.now(timezone.utc),
                    direction="out",
                )
                session.append_transcript(entry)
                session.update_status("speaking")

            # ------------------------------------------------------------------
            # 5. Build system prompt
            # ------------------------------------------------------------------
            system_prompt = session.system_prompt or settings.bot_system_prompt
            if session.context:
                system_prompt += f"\n\nMeeting context:\n{session.context}"

            # ------------------------------------------------------------------
            # 6. Build audio transport targeting BlackHole by device index
            # ------------------------------------------------------------------
            transport = LocalAudioTransport(LocalAudioTransportParams(
                audio_in_enabled=True,
                audio_out_enabled=True,
                audio_in_sample_rate=16000,   # Deepgram needs 16kHz
                audio_out_sample_rate=48000,   # Match BlackHole native rate (no PortAudio resampling)
                audio_in_channels=1,
                audio_out_channels=1,
                input_device_index=bh["input_index"],
                output_device_index=bh["output_index"],
            ))

            # ------------------------------------------------------------------
            # 7. Assemble Pipecat pipeline
            # ------------------------------------------------------------------
            vad = VADProcessor(
                vad_analyzer=SileroVADAnalyzer(
                    params=VADParams(
                        stop_secs=settings.vad_stop_secs,
                        start_secs=0.2,
                        confidence=0.7,
                    )
                )
            )
            stt = build_stt(
                api_key=settings.deepgram_api_key,
                model=settings.deepgram_model,
                language=settings.deepgram_language,
                endpointing=settings.deepgram_endpointing,
            )
            llm = OpenAILLMProcessor(
                api_key=settings.openai_api_key,
                system_prompt=system_prompt,
                model=settings.openai_model,
                on_transcript_in=on_heard,
                on_transcript_out=on_spoken,
            )

            # TTS — provider-aware (ElevenLabs or Cartesia)
            if settings.tts_provider == "elevenlabs":
                tts_api_key = settings.elevenlabs_api_key
                tts_voice_id = settings.elevenlabs_voice_id
                tts_model = settings.elevenlabs_model
            else:
                tts_api_key = settings.cartesia_api_key
                tts_voice_id = settings.cartesia_voice_id
                tts_model = settings.cartesia_model

            tts = build_tts(
                provider=settings.tts_provider,
                api_key=tts_api_key,
                voice_id=tts_voice_id,
                model=tts_model,
                sample_rate=24000,
            )

            # Resample TTS output (24kHz) to BlackHole native rate (48kHz)
            # using high-quality polyphase FIR filter instead of PortAudio's
            # low-quality linear interpolation
            resampler = AudioResampler(target_rate=48000)

            pipeline = Pipeline(
                [transport.input(), vad, stt, llm, tts, resampler, transport.output()],
            )

            # allow_interruptions=False mutes STT while TTS plays, preventing
            # the bot from hearing and re-processing its own speech output
            task = PipelineTask(
                pipeline,
                params=PipelineParams(allow_interruptions=False),
            )
            runner = PipelineRunner()

            # ------------------------------------------------------------------
            # 8. Watchdog: polls for meeting-end and silence timeout
            # ------------------------------------------------------------------
            async def _watchdog() -> None:
                while not session.stop_event.is_set():
                    await asyncio.sleep(5)

                    if await meet.detect_meeting_ended():
                        logger.info("Session %s: meeting ended", session.session_id)
                        break

                    count = await meet.get_participant_count()
                    session.participant_count = count

                    if session.last_audio_at is not None:
                        elapsed = asyncio.get_event_loop().time() - session.last_audio_at
                        if elapsed > settings.silence_timeout_sec:
                            logger.info("Session %s: silence timeout", session.session_id)
                            break

                session.stop_event.set()
                try:
                    await task.cancel()
                except Exception:
                    pass

            watchdog_task = asyncio.create_task(_watchdog())

            try:
                await runner.run(task)
            except Exception as e:
                logger.error("Pipeline error in session %s: %s", session.session_id, e)
            finally:
                watchdog_task.cancel()
                try:
                    await watchdog_task
                except asyncio.CancelledError:
                    pass

            # ------------------------------------------------------------------
            # 9. Cleanup
            # ------------------------------------------------------------------
            await meet.leave()
            await close_browser(context)

        session.update_status("ended")
        logger.info("Session %s ended cleanly", session.session_id)

    except Exception as e:
        logger.exception("Unexpected error in session %s: %s", session.session_id, e)
        await session.set_error(str(e))

    finally:
        if prev_output:
            set_audio_output(prev_output)
        if prev_input:
            set_audio_input(prev_input)
