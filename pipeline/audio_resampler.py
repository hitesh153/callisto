"""
Callisto — Audio Resampler (soxr streaming)
Converts TTS mono output to stereo for BlackHole, with stateful sample rate
conversion using soxr's streaming API.

Why this exists:
  1. Pipecat's SOXR resampler handles sample-rate conversion but does NOT
     convert channel counts. TTS outputs mono but BlackHole 16ch is a stereo
     device. Writing mono to a stereo device via PortAudio causes CoreAudio
     to put audio on the left channel only, resulting in feeble/distorted sound.
  2. The soxr streaming resampler maintains internal state across chunks,
     eliminating clicks/pops at chunk boundaries that the old stateless
     scipy.signal.resample_poly approach caused.
"""
from __future__ import annotations

import logging
import os
import wave

import numpy as np
import soxr

from pipecat.frames.frames import Frame, TTSAudioRawFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

logger = logging.getLogger(__name__)

DEBUG_WAV_PATH = "/tmp/callisto_debug_audio.wav"


class AudioResampler(FrameProcessor):
    """Resamples TTSAudioRawFrame and converts mono→stereo for BlackHole output.

    Uses soxr streaming API to maintain filter state across chunks, avoiding
    boundary artifacts (clicks, phase discontinuities) that occur with
    stateless per-chunk resampling.
    """

    def __init__(self, target_rate: int = 48000, output_channels: int = 2, **kwargs):
        super().__init__(**kwargs)
        self._target_rate = target_rate
        self._output_channels = output_channels
        self._debug_audio = os.environ.get("DEBUG_AUDIO", "0") == "1"
        self._wav_file: wave.Wave_write | None = None
        # Lazy-initialized soxr resampler (needs source rate from first frame)
        self._resampler: soxr.ResampleStream | None = None
        self._source_rate: int | None = None

    def _get_resampler(self, source_rate: int) -> soxr.ResampleStream:
        """Get or create a stateful soxr resampler for the given source rate."""
        if self._resampler is None or self._source_rate != source_rate:
            if self._resampler is not None:
                logger.info(
                    "Resampler source rate changed %d→%d, re-creating",
                    self._source_rate, source_rate,
                )
            self._source_rate = source_rate
            self._resampler = soxr.ResampleStream(
                source_rate,
                self._target_rate,
                num_channels=1,  # resample mono, then duplicate to stereo
                dtype=np.float32,
                quality="VHQ",  # Very High Quality — best for music/TTS
            )
            logger.info(
                "Created soxr streaming resampler: %dHz → %dHz (VHQ)",
                source_rate, self._target_rate,
            )
        return self._resampler

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if not isinstance(frame, TTSAudioRawFrame):
            await self.push_frame(frame, direction)
            return

        source_rate = frame.sample_rate
        samples = np.frombuffer(frame.audio, dtype=np.int16).astype(np.float32)

        # Resample if needed (stateful — maintains filter history across chunks)
        if source_rate != self._target_rate:
            resampler = self._get_resampler(source_rate)
            resampled = resampler.resample_chunk(samples)
            # Detect clipping before conversion
            peak = np.max(np.abs(resampled)) if len(resampled) > 0 else 0
            if peak > 32767:
                logger.warning(
                    "Audio CLIPPING detected: peak=%.0f (%.1f dB over). "
                    "Resampling %d→%d Hz caused overshoot.",
                    peak, 20 * np.log10(peak / 32767), source_rate, self._target_rate,
                )
            samples = np.clip(resampled, -32768, 32767).astype(np.int16)
        else:
            samples = samples.astype(np.int16)

        # Convert mono → stereo by duplicating to both channels
        if frame.num_channels == 1 and self._output_channels == 2:
            stereo = np.column_stack([samples, samples]).flatten().astype(np.int16)
            audio_bytes = stereo.tobytes()
            out_channels = 2
        else:
            audio_bytes = samples.tobytes()
            out_channels = frame.num_channels

        self._debug_write(audio_bytes, out_channels)

        new_frame = TTSAudioRawFrame(
            audio=audio_bytes,
            sample_rate=self._target_rate,
            num_channels=out_channels,
        )
        if hasattr(frame, 'context_id'):
            new_frame.context_id = frame.context_id

        await self.push_frame(new_frame, direction)

    def _debug_write(self, pcm_bytes: bytes, channels: int) -> None:
        """Append audio to debug WAV file if DEBUG_AUDIO=1."""
        if not self._debug_audio:
            return
        try:
            if self._wav_file is None:
                self._wav_file = wave.open(DEBUG_WAV_PATH, "wb")
                self._wav_file.setnchannels(channels)
                self._wav_file.setsampwidth(2)
                self._wav_file.setframerate(self._target_rate)
                logger.info("Debug WAV: writing to %s", DEBUG_WAV_PATH)
            self._wav_file.writeframes(pcm_bytes)
        except Exception as e:
            logger.warning("Debug WAV write error: %s", e)
