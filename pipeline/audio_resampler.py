"""
Callisto — Audio Resampler
Converts TTS mono output to stereo for BlackHole, with optional sample rate
conversion using scipy's polyphase FIR filter.

Why this exists:
  1. Pipecat's SOXR resampler handles sample-rate conversion but does NOT
     convert channel counts. TTS outputs mono but BlackHole 16ch is a stereo
     device. Writing mono to a stereo device via PortAudio causes CoreAudio
     to put audio on the left channel only, resulting in feeble/distorted sound.
  2. If TTS sample rate matches BlackHole (both 48kHz), no resampling occurs —
     only mono→stereo duplication. If rates differ, scipy's resample_poly
     handles the conversion with clipping detection.
"""
from __future__ import annotations

import logging
import os
import wave
from math import gcd

import numpy as np
from scipy.signal import resample_poly

from pipecat.frames.frames import Frame, TTSAudioRawFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

logger = logging.getLogger(__name__)

DEBUG_WAV_PATH = "/tmp/callisto_debug_audio.wav"


class AudioResampler(FrameProcessor):
    """Resamples TTSAudioRawFrame and converts mono→stereo for BlackHole output."""

    def __init__(self, target_rate: int = 48000, output_channels: int = 2, **kwargs):
        super().__init__(**kwargs)
        self._target_rate = target_rate
        self._output_channels = output_channels
        self._debug_audio = os.environ.get("DEBUG_AUDIO", "0") == "1"
        self._wav_file: wave.Wave_write | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if not isinstance(frame, TTSAudioRawFrame):
            await self.push_frame(frame, direction)
            return

        source_rate = frame.sample_rate
        samples = np.frombuffer(frame.audio, dtype=np.int16)

        # Resample if needed
        if source_rate != self._target_rate:
            divisor = gcd(self._target_rate, source_rate)
            up = self._target_rate // divisor
            down = source_rate // divisor
            resampled = resample_poly(samples.astype(np.float64), up, down)
            # Detect clipping before we truncate — this causes audible distortion
            peak = np.max(np.abs(resampled))
            if peak > 32767:
                logger.warning(
                    "Audio CLIPPING detected: peak=%.0f (%.1f dB over). "
                    "Resampling %d→%d Hz caused overshoot — TTS output may be too hot.",
                    peak, 20 * np.log10(peak / 32767), source_rate, self._target_rate,
                )
            samples = np.clip(resampled, -32768, 32767).astype(np.int16)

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
