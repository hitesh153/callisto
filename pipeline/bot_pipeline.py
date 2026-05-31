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
import re
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, TYPE_CHECKING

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
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TranscriptionFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineTask, PipelineParams
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.aggregators.llm_response import LLMFullResponseAggregator
from pipecat.processors.aggregators.llm_response_universal import (
    LLMAssistantAggregatorParams,
    LLMContextAggregatorPair,
)
from pipecat.processors.aggregators.openai_llm_context import OpenAILLMContext
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.transports.local.audio import LocalAudioTransport, LocalAudioTransportParams
from pipecat.utils.context.llm_context_summarization import (
    LLMAutoContextSummarizationConfig,
    LLMContextSummaryConfig,
)

if TYPE_CHECKING:
    from session_manager import BotSession

logger = logging.getLogger(__name__)

MIN_TRANSCRIPT_LENGTH = 3  # Ignore very short fragments (often artifacts)
DEFAULT_PARTICIPANT_LABEL = "Participant"
RECENT_TRANSCRIPT_WINDOW_SEC = 20.0
STT_FALLBACK_DELAY_SEC = 2.0

_TRANSCRIPT_NORMALIZER = re.compile(r"[^a-z0-9]+")


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _fallback_speaker(frame: TranscriptionFrame) -> str:
    user_id = str(getattr(frame, "user_id", "") or "").strip()
    if user_id.lower() in {"", "user", "participant"}:
        return DEFAULT_PARTICIPANT_LABEL
    return user_id


def _speaker_label(speaker: Any) -> str:
    if speaker is None:
        return DEFAULT_PARTICIPANT_LABEL

    if isinstance(speaker, str):
        stripped = speaker.strip()
        if not stripped:
            return DEFAULT_PARTICIPANT_LABEL
        if stripped.lower().startswith("speaker "):
            return stripped
        speaker = stripped

    try:
        speaker_number = float(speaker)
    except (TypeError, ValueError):
        return f"Speaker {speaker}"

    if speaker_number.is_integer():
        return f"Speaker {int(speaker_number) + 1}"
    return f"Speaker {speaker}"


def _deepgram_words(frame: TranscriptionFrame) -> list[Any]:
    result = getattr(frame, "result", None)
    channel = _field(result, "channel")
    alternatives = _field(channel, "alternatives", []) or []
    if not alternatives:
        return []
    return _field(alternatives[0], "words", []) or []


def diarized_transcript_segments(frame: TranscriptionFrame) -> list[tuple[str, str]]:
    """Return contiguous transcript segments grouped by Deepgram speaker label."""
    fallback_speaker = _fallback_speaker(frame)
    segments: list[tuple[str, str]] = []
    current_speaker: str | None = None
    current_words: list[str] = []

    for word in _deepgram_words(frame):
        text = str(
            _field(word, "punctuated_word") or _field(word, "word") or ""
        ).strip()
        if not text:
            continue

        speaker = _field(word, "speaker")
        speaker_label = (
            _speaker_label(speaker) if speaker is not None else fallback_speaker
        )

        if current_speaker is not None and speaker_label != current_speaker:
            segments.append((current_speaker, " ".join(current_words)))
            current_words = []

        current_speaker = speaker_label
        current_words.append(text)

    if current_speaker is not None and current_words:
        segments.append((current_speaker, " ".join(current_words)))

    if segments:
        return segments

    text = frame.text.strip()
    return [(fallback_speaker, text)] if text else []


def _normalized_transcript_text(text: str) -> str:
    return _TRANSCRIPT_NORMALIZER.sub(" ", text.lower()).strip()


def _same_transcript_text(left: str, right: str) -> bool:
    if not left or not right:
        return False
    if left == right:
        return True
    if min(len(left), len(right)) >= 20 and (left in right or right in left):
        return True

    left_tokens = set(left.split())
    right_tokens = set(right.split())
    if len(left_tokens) < 3 or len(right_tokens) < 3:
        return False

    overlap = len(left_tokens & right_tokens)
    return overlap / min(len(left_tokens), len(right_tokens)) >= 0.8


class TranscriptCoordinator:
    """Merges named Meet captions with delayed Deepgram transcript fallback."""

    def __init__(
        self,
        session: "BotSession",
        *,
        prefer_named_captions: bool,
        bot_name: str,
        fallback_delay_secs: float = STT_FALLBACK_DELAY_SEC,
    ) -> None:
        self._session = session
        self._prefer_named_captions = prefer_named_captions
        self._bot_name = bot_name.strip().lower()
        self._fallback_delay_secs = fallback_delay_secs
        self._recent_captions: deque[tuple[float, str]] = deque()
        self._recent_bot_speech: deque[tuple[float, str]] = deque()
        self._pending: list[asyncio.Task] = []

    def on_stt(self, speaker: str, text: str) -> None:
        normalized = _normalized_transcript_text(text)
        if not normalized:
            return

        if self._matches_recent(self._recent_captions, normalized):
            return

        if not self._prefer_named_captions:
            self._append_inbound(speaker, text)
            return

        task = asyncio.create_task(
            self._append_stt_after_caption_grace(speaker, text, normalized)
        )
        self._pending.append(task)
        task.add_done_callback(self._forget_pending)

    def on_caption(self, speaker: str, text: str) -> None:
        normalized = _normalized_transcript_text(text)
        if not normalized:
            return
        if self._is_bot_speaker(speaker) or self._matches_recent(
            self._recent_bot_speech,
            normalized,
        ):
            return
        if self._matches_recent(self._recent_captions, normalized):
            return

        self._remember(self._recent_captions, normalized)
        self._append_inbound(speaker, text)

    def on_bot_spoken(self, text: str) -> None:
        normalized = _normalized_transcript_text(text)
        if normalized:
            self._remember(self._recent_bot_speech, normalized)

    async def close(self) -> None:
        tasks = [task for task in self._pending if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _append_stt_after_caption_grace(
        self,
        speaker: str,
        text: str,
        normalized: str,
    ) -> None:
        await asyncio.sleep(self._fallback_delay_secs)
        if not self._matches_recent(self._recent_captions, normalized):
            self._append_inbound(speaker, text)

    def _append_inbound(self, speaker: str, text: str) -> None:
        cleaned_text = text.strip()
        if len(cleaned_text) < MIN_TRANSCRIPT_LENGTH:
            return

        entry = TranscriptEntry(
            speaker=speaker.strip() or DEFAULT_PARTICIPANT_LABEL,
            text=cleaned_text,
            timestamp=datetime.now(timezone.utc),
            direction="in",
        )
        self._session.append_transcript(entry)
        self._session.update_status("listening")

    def _remember(self, entries: deque[tuple[float, str]], normalized: str) -> None:
        now = time.monotonic()
        entries.append((now, normalized))
        self._prune(entries, now)

    def _matches_recent(self, entries: deque[tuple[float, str]], normalized: str) -> bool:
        now = time.monotonic()
        self._prune(entries, now)
        return any(_same_transcript_text(existing, normalized) for _, existing in entries)

    @staticmethod
    def _prune(entries: deque[tuple[float, str]], now: float) -> None:
        while entries and now - entries[0][0] > RECENT_TRANSCRIPT_WINDOW_SEC:
            entries.popleft()

    def _forget_pending(self, task: asyncio.Task) -> None:
        try:
            self._pending.remove(task)
        except ValueError:
            pass

    def _is_bot_speaker(self, speaker: str) -> bool:
        return bool(self._bot_name) and speaker.strip().lower() == self._bot_name


class TranscriptLogger(FrameProcessor):
    """Fires the on_heard callback when a valid transcription arrives."""

    def __init__(self, callback, **kwargs):
        super().__init__(**kwargs)
        self._callback = callback

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            for participant, text in diarized_transcript_segments(frame):
                if text and len(text) >= MIN_TRANSCRIPT_LENGTH:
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


async def run_bot_session(session: "BotSession") -> None:
    settings = get_settings()
    prev_output = get_current_audio_output()
    prev_input = get_current_audio_input()
    context = None
    meet = None
    meeting_cleanup_done = False
    transcript_coordinator = None
    caption_task: asyncio.Task | None = None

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
                return

            session.update_status("in_meeting")
            session.joined_at = datetime.now(timezone.utc)
            session.last_audio_at = asyncio.get_event_loop().time()
            logger.info("Session %s is now in the meeting", session.session_id)

            # ------------------------------------------------------------------
            # 4. Build transcript callbacks
            # ------------------------------------------------------------------
            transcript_coordinator = TranscriptCoordinator(
                session,
                prefer_named_captions=settings.meet_caption_capture_enabled,
                bot_name=session.persona_name,
            )

            def on_heard(speaker: str, text: str) -> None:
                transcript_coordinator.on_stt(speaker, text)

            def on_spoken(text: str) -> None:
                transcript_coordinator.on_bot_spoken(text)
                entry = TranscriptEntry(
                    speaker=session.persona_name,
                    text=text,
                    timestamp=datetime.now(timezone.utc),
                    direction="out",
                )
                session.append_transcript(entry)
                session.update_status("speaking")

            async def _caption_poll() -> None:
                try:
                    captions_requested = await meet.enable_captions()
                    observer_installed = await meet.install_caption_observer()
                    if not observer_installed:
                        logger.warning(
                            "Meet caption observer unavailable; using Deepgram fallback labels"
                        )
                        return

                    if not captions_requested:
                        logger.warning(
                            "Meet captions may be disabled; waiting for any visible captions"
                        )

                    poll_interval = max(0.2, settings.meet_caption_poll_interval_sec)
                    while not session.stop_event.is_set():
                        for event in await meet.read_caption_events():
                            speaker = str(event.get("speaker") or "").strip()
                            text = str(event.get("text") or "").strip()
                            if speaker and text:
                                transcript_coordinator.on_caption(speaker, text)
                        await asyncio.sleep(poll_interval)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.warning("Meet caption polling stopped: %s", e)

            if settings.meet_caption_capture_enabled:
                caption_task = asyncio.create_task(_caption_poll())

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
                diarize=settings.deepgram_diarize,
            )

            # Streaming LLM — emits LLMTextFrame per token, TTS synthesizes
            # per-sentence as tokens arrive (no more 1-3s wait for full response)
            llm = OpenAILLMService(
                api_key=settings.openai_api_key,
                model=settings.openai_model,
                settings=OpenAILLMService.Settings(
                    max_completion_tokens=256,
                ),
            )

            # Context management — handles conversation history automatically
            llm_context = OpenAILLMContext(
                messages=[{"role": "system", "content": system_prompt}],
            )
            llm_context.set_llm_adapter(llm.get_llm_adapter())
            assistant_params = None
            if settings.enable_context_summarization:
                assistant_params = LLMAssistantAggregatorParams(
                    enable_auto_context_summarization=True,
                    auto_context_summarization_config=LLMAutoContextSummarizationConfig(
                        max_context_tokens=settings.context_summarization_max_tokens,
                        max_unsummarized_messages=(
                            settings.context_summarization_max_unsummarized_messages
                        ),
                        summary_config=LLMContextSummaryConfig(
                            target_context_tokens=settings.context_summary_target_tokens,
                            min_messages_after_summary=settings.context_summary_keep_messages,
                        ),
                    ),
                )
            context_aggregator = LLMContextAggregatorPair(
                llm_context,
                assistant_params=assistant_params,
            )

            async def on_avatar_speaking_change(speaking: bool) -> None:
                await meet.set_avatar_speaking(speaking)

            # Transcript logging
            transcript_logger = TranscriptLogger(callback=on_heard)
            avatar_speaking_notifier = AvatarSpeakingNotifier(
                on_speaking_change=on_avatar_speaking_change,
            )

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
                llm,
                response_aggregator,
                tts,
                AudioLevelLogger("TTS_OUT"),
                resampler,
                avatar_speaking_notifier,
                AudioLevelLogger("TO_BLACKHOLE"),
                transport.output(),
                context_aggregator.assistant(),
            ])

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
                if caption_task:
                    caption_task.cancel()
                    try:
                        await caption_task
                    except asyncio.CancelledError:
                        pass
                    except Exception as e:
                        logger.debug("Caption polling task ended with error: %s", e)
                if transcript_coordinator:
                    await transcript_coordinator.close()

            # ------------------------------------------------------------------
            # 9. Cleanup
            # ------------------------------------------------------------------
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
