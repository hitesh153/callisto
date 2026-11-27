"""
Callisto — Bot Pipeline
Assembles the full Pipecat voice pipeline and manages the session run loop.

Pipeline (dual BlackHole devices, streaming LLM→TTS):
  LocalAudioInputTransport (BlackHole 2ch — meeting audio)
    → VADProcessor             [LOCAL — Silero, gates audio on speech]
    → DeepgramSTTService       [API — speech to text]
    → TranscriptLogger         [LOCAL — fires on_heard callback]
    → UserContextAggregator    [LOCAL — TranscriptionFrame → LLMContextFrame]
    → OpenAILLMService         [API — streams tokens via LLMTextFrame]
    → ElevenLabsTTSService     [API — synthesizes per-sentence as tokens arrive]
    → AudioResampler           [LOCAL — 24kHz mono → 48kHz stereo]
    → LocalAudioOutputTransport (BlackHole 16ch — bot speech to Chrome mic)
    → AssistantContextAggregator [LOCAL — captures LLM response into context]
    → LLMFullResponseAggregator  [LOCAL — fires on_spoken callback]
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Awaitable, Callable, TYPE_CHECKING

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
from pipeline.audio_level_logger import AudioLevelLogger
from pipeline.audio_resampler import AudioResampler

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    Frame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMRunFrame,
    LLMTextFrame,
    OutputAudioRawFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TranscriptionFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.aggregators.llm_response import LLMFullResponseAggregator
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.turns.user_mute import AlwaysUserMuteStrategy
from pipecat.transports.local.audio import LocalAudioTransport, LocalAudioTransportParams
from pipecat.workers.runner import WorkerRunner

if TYPE_CHECKING:
    from session_manager import BotSession

logger = logging.getLogger(__name__)

MIN_TRANSCRIPT_LENGTH = 3  # Ignore very short fragments (often artifacts)


class TranscriptLogger(FrameProcessor):
    """Fires the on_heard callback when a valid transcription arrives."""

    def __init__(self, callback, **kwargs):
        super().__init__(**kwargs)
        self._callback = callback

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            text = frame.text.strip()
            if text and len(text) >= MIN_TRANSCRIPT_LENGTH:
                participant = getattr(frame, "user_id", "participant")
                logger.info("[Heard] %s: %s", participant, text)
                self._callback(participant, text)
        await self.push_frame(frame, direction)


class AvatarSpeakingNotifier(FrameProcessor):
    """Pass-through processor that mirrors TTS activity to the Meet avatar."""

    def __init__(
        self,
        on_speaking_change: Callable[[bool], Awaitable[None]],
        idle_delay_secs: float = 0.8,
        max_buffer_delay_secs: float = 30.0,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._on_speaking_change = on_speaking_change
        self._idle_delay_secs = idle_delay_secs
        self._max_buffer_delay_secs = max_buffer_delay_secs
        self._speaking = False
        self._idle_task: asyncio.Task | None = None
        self._speech_started_at: float | None = None
        self._queued_audio_secs = 0.0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, TTSStartedFrame):
            self._start_speech_window()
            self._set_speaking(True)
        elif isinstance(frame, TTSAudioRawFrame):
            if self._speech_started_at is None:
                self._start_speech_window()
            self._queued_audio_secs += self._frame_duration_secs(frame)
            self._set_speaking(True)
            self._schedule_idle_fallback()
        elif isinstance(frame, TTSStoppedFrame):
            self._schedule_idle_fallback()

        await self.push_frame(frame, direction)

    def _set_speaking(self, speaking: bool) -> None:
        if self._speaking == speaking:
            return
        self._speaking = speaking
        task = asyncio.create_task(self._notify_speaking_change(speaking))
        task.add_done_callback(self._log_notify_error)

    async def _notify_speaking_change(self, speaking: bool) -> None:
        try:
            await self._on_speaking_change(speaking)
        except Exception as e:
            logger.debug("Could not update avatar speaking state: %s", e)

    @staticmethod
    def _log_notify_error(task: asyncio.Task) -> None:
        try:
            task.result()
        except Exception as e:
            logger.debug("Avatar speaking notification task failed: %s", e)

    def _start_speech_window(self) -> None:
        self._cancel_idle_task()
        self._speech_started_at = asyncio.get_running_loop().time()
        self._queued_audio_secs = 0.0

    def _schedule_idle_fallback(self) -> None:
        self._cancel_idle_task()
        self._idle_task = asyncio.create_task(self._idle_after_delay())

    def _cancel_idle_task(self) -> None:
        if self._idle_task and not self._idle_task.done():
            self._idle_task.cancel()
        self._idle_task = None

    async def _idle_after_delay(self) -> None:
        try:
            await asyncio.sleep(self._remaining_playback_delay_secs())
            self._set_speaking(False)
            self._speech_started_at = None
            self._queued_audio_secs = 0.0
        except asyncio.CancelledError:
            pass

    def _remaining_playback_delay_secs(self) -> float:
        if self._speech_started_at is None:
            return self._idle_delay_secs

        elapsed = asyncio.get_running_loop().time() - self._speech_started_at
        buffered_remaining = max(0.0, self._queued_audio_secs - elapsed)
        return min(
            self._max_buffer_delay_secs,
            max(self._idle_delay_secs, buffered_remaining + self._idle_delay_secs),
        )

    @staticmethod
    def _frame_duration_secs(frame: TTSAudioRawFrame) -> float:
        bytes_per_sample = 2  # PCM int16
        channels = max(1, frame.num_channels)
        sample_rate = max(1, frame.sample_rate)
        return len(frame.audio) / (bytes_per_sample * channels * sample_rate)


class MutedLLMRequestGate(FrameProcessor):
    """Keeps user context current while preventing muted sessions from replying."""

    def __init__(self, session: "BotSession", **kwargs):
        super().__init__(**kwargs)
        self._session = session

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        blocked_frames = (
            LLMContextFrame,
            LLMRunFrame,
        )
        if direction == FrameDirection.DOWNSTREAM and self._session.is_muted and isinstance(frame, blocked_frames):
            logger.info(
                "Session %s: holding reply trigger while muted (%s)",
                self._session.session_id,
                frame.__class__.__name__,
            )
            return

        await self.push_frame(frame, direction)


class MutedAssistantFrameGate(FrameProcessor):
    """Drops any late assistant response frames that arrive after mute."""

    def __init__(self, session: "BotSession", **kwargs):
        super().__init__(**kwargs)
        self._session = session

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        blocked_frames = (
            LLMFullResponseStartFrame,
            LLMTextFrame,
            LLMFullResponseEndFrame,
        )
        if direction == FrameDirection.DOWNSTREAM and self._session.is_muted and isinstance(frame, blocked_frames):
            logger.info(
                "Session %s: suppressing assistant frame while muted (%s)",
                self._session.session_id,
                frame.__class__.__name__,
            )
            return

        await self.push_frame(frame, direction)


class MutedAudioOutputGate(FrameProcessor):
    """Safety backstop that ensures muted sessions never emit audio."""

    def __init__(self, session: "BotSession", **kwargs):
        super().__init__(**kwargs)
        self._session = session

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        blocked_frames = (
            TTSAudioRawFrame,
            OutputAudioRawFrame,
            TTSStartedFrame,
            TTSStoppedFrame,
        )
        if direction == FrameDirection.DOWNSTREAM and self._session.is_muted and isinstance(frame, blocked_frames):
            return

        await self.push_frame(frame, direction)


async def run_bot_session(session: "BotSession") -> None:
    settings = get_settings()
    prev_output = get_current_audio_output()
    prev_input = get_current_audio_input()
    context = None
    meet = None
    meeting_cleanup_done = False

    try:
        os.environ.setdefault("PULSE_LATENCY_MSEC", str(settings.pulse_latency_msec))
        logger.info(
            "Linux audio tuning: PULSE_LATENCY_MSEC=%s, audio_out_10ms_chunks=%d",
            os.environ["PULSE_LATENCY_MSEC"],
            settings.audio_out_10ms_chunks,
        )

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

            await session.attach_meet_driver(meet)
            session.update_status("in_meeting")
            session.joined_at = datetime.now(timezone.utc)
            session.last_audio_at = asyncio.get_event_loop().time()
            try:
                session.is_muted = await meet.get_microphone_muted_state()
            except GoogleMeetError as e:
                logger.warning(
                    "Session %s: could not confirm initial mute state: %s",
                    session.session_id,
                    e,
                )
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
                if session.is_muted:
                    return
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
                audio_out_sample_rate=48000,   # Match BlackHole native rate
                audio_in_channels=1,
                audio_out_channels=2,          # Stereo — resampler duplicates mono to both channels
                audio_out_10ms_chunks=settings.audio_out_10ms_chunks,
                input_device_index=bh["input_index"],
                output_device_index=bh["output_index"],
            ))

            # ------------------------------------------------------------------
            # 7. Assemble Pipecat pipeline (streaming LLM→TTS)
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

            # Streaming LLM — emits LLMTextFrame per token, TTS synthesizes
            # per-sentence as tokens arrive (no more 1-3s wait for full response)
            llm = OpenAILLMService(
                api_key=settings.openai_api_key,
                settings=OpenAILLMService.Settings(
                    model=settings.openai_model,
                    max_completion_tokens=256,
                ),
            )

            # Context management — handles conversation history automatically
            llm_context = LLMContext(
                messages=[{"role": "system", "content": system_prompt}],
            )
            # AlwaysUserMuteStrategy drops user input while the bot speaks, so
            # the bot never hears / re-processes its own speech and cannot be
            # interrupted (replaces PipelineParams(allow_interruptions=False),
            # which pipecat 1.x no longer has).
            context_aggregator = LLMContextAggregatorPair(
                llm_context,
                user_params=LLMUserAggregatorParams(
                    user_mute_strategies=[AlwaysUserMuteStrategy()],
                ),
            )

            async def on_avatar_speaking_change(speaking: bool) -> None:
                await meet.set_avatar_speaking(speaking)

            # Transcript logging
            transcript_logger = TranscriptLogger(callback=on_heard)
            avatar_speaking_notifier = AvatarSpeakingNotifier(
                on_speaking_change=on_avatar_speaking_change,
            )
            muted_llm_request_gate = MutedLLMRequestGate(session)
            muted_assistant_frame_gate = MutedAssistantFrameGate(session)
            muted_audio_output_gate = MutedAudioOutputGate(session)

            # Capture full LLM responses for the on_spoken transcript callback
            response_aggregator = LLMFullResponseAggregator()

            @response_aggregator.event_handler("on_completion")
            async def _on_llm_completion(aggregator, completion: str, completed: bool):
                if completed and completion.strip():
                    logger.info("[Bot] %s", completion.strip())
                    on_spoken(completion.strip())

            # TTS — provider-aware (ElevenLabs, Cartesia, or Deepgram)
            if settings.tts_provider == "elevenlabs":
                tts_api_key = settings.elevenlabs_api_key
                tts_voice_id = settings.elevenlabs_voice_id
                tts_model = settings.elevenlabs_model
            elif settings.tts_provider == "deepgram":
                tts_api_key = settings.deepgram_api_key
                tts_voice_id = settings.deepgram_tts_voice
                tts_model = settings.deepgram_tts_model
            else:
                tts_api_key = settings.cartesia_api_key
                tts_voice_id = settings.cartesia_voice_id
                tts_model = settings.cartesia_model

            # Deepgram/Cartesia support native 48kHz → no resampling needed.
            # ElevenLabs max is 24kHz (Starter) → requires resampling to 48kHz.
            tts_sample_rate = 48000 if settings.tts_provider in ("deepgram", "cartesia") else 24000

            tts = build_tts(
                provider=settings.tts_provider,
                api_key=tts_api_key,
                voice_id=tts_voice_id,
                model=tts_model,
                sample_rate=tts_sample_rate,
                stability=settings.elevenlabs_stability,
                similarity_boost=settings.elevenlabs_similarity_boost,
                style=settings.elevenlabs_style,
                use_speaker_boost=settings.elevenlabs_use_speaker_boost,
            )

            # Convert TTS mono → BlackHole stereo. If TTS outputs at 48kHz
            # (Deepgram/Cartesia), only mono→stereo duplication occurs — no
            # sample rate conversion. For ElevenLabs (24kHz), the soxr streaming
            # resampler handles 24kHz→48kHz with maintained state across chunks.
            resampler = AudioResampler(target_rate=48000, output_channels=2)

            pipeline = Pipeline([
                transport.input(),
                AudioLevelLogger("INPUT"),
                vad,
                stt,
                transcript_logger,
                context_aggregator.user(),
                muted_llm_request_gate,
                llm,
                muted_assistant_frame_gate,
                response_aggregator,
                tts,
                AudioLevelLogger("TTS_OUT"),
                resampler,
                muted_audio_output_gate,
                avatar_speaking_notifier,
                AudioLevelLogger("TO_BLACKHOLE"),
                transport.output(),
                context_aggregator.assistant(),
            ])

            # Self-hearing / interruption protection lives in the user
            # aggregator's AlwaysUserMuteStrategy (see context_aggregator).
            task = PipelineWorker(pipeline, params=PipelineParams())
            await session.attach_pipeline_task(task)
            runner = WorkerRunner()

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
            await session.clear_meet_driver()
            await session.clear_pipeline_task()
            await meet.set_avatar_speaking(False)
            await meet.leave()
            await close_browser(context)
            meeting_cleanup_done = True

        session.update_status("ended")
        logger.info("Session %s ended cleanly", session.session_id)

    except Exception as e:
        logger.exception("Unexpected error in session %s: %s", session.session_id, e)
        await session.set_error(str(e))

    finally:
        if not meeting_cleanup_done:
            await session.clear_meet_driver()
            await session.clear_pipeline_task()
            if meet is not None:
                try:
                    await meet.set_avatar_speaking(False)
                    await meet.leave()
                except Exception as e:
                    logger.warning("Error leaving meeting during cleanup: %s", e)
            if context is not None:
                await close_browser(context)
        if prev_output:
            set_audio_output(prev_output)
        if prev_input:
            set_audio_input(prev_input)
