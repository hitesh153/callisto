"""
Callisto — Audio Resampler
Resamples TTS audio from source rate (e.g. 24kHz) to BlackHole's native 48kHz
using scipy's high-quality polyphase FIR filter, then normalizes to -3dBFS.

PortAudio's built-in resampling uses linear interpolation which causes
aliasing artifacts (robotic/muffled sound). This processor bypasses that
by resampling before the audio reaches the output transport.
"""
from __future__ import annotations

import logging
import os
import struct
import wave
from math import gcd

import numpy as np
from scipy.signal import resample_poly

from pipecat.frames.frames import Frame, TTSAudioRawFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

logger = logging.getLogger(__name__)

# -3dBFS target for peak normalization (0.708 of full scale)
NORMALIZE_TARGET = 0.708
DEBUG_WAV_PATH = "/tmp/callisto_debug_audio.wav"


class AudioResampler(FrameProcessor):
    """Resamples TTSAudioRawFrame from source_rate to target_rate with normalization."""

    def __init__(self, target_rate: int = 48000, **kwargs):
        super().__init__(**kwargs)
        self._target_rate = target_rate
        self._debug_audio = os.environ.get("DEBUG_AUDIO", "0") == "1"
        self._wav_file: wave.Wave_write | None = None

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if not isinstance(frame, TTSAudioRawFrame):
            await self.push_frame(frame, direction)
            return

        source_rate = frame.sample_rate
        if source_rate == self._target_rate:
            normalized = self._normalize(
                np.frombuffer(frame.audio, dtype=np.int16).astype(np.float64)
            )
            frame = TTSAudioRawFrame(
                audio=normalized.tobytes(),
                sample_rate=self._target_rate,
                num_channels=frame.num_channels,
            )
            self._debug_write(normalized)
            await self.push_frame(frame, direction)
            return

        # Compute up/down ratio (e.g. 24000→48000 = up=2, down=1)
        divisor = gcd(self._target_rate, source_rate)
        up = self._target_rate // divisor
        down = source_rate // divisor

        # Decode PCM int16
        samples = np.frombuffer(frame.audio, dtype=np.int16).astype(np.float64)

        # High-quality polyphase FIR resampling
        resampled = resample_poly(samples, up, down)

        # Normalize to -3dBFS peak
        resampled = self._normalize(resampled)

        # Debug: write to WAV before it hits BlackHole
        self._debug_write(resampled)

        # Create new frame at target rate
        new_frame = TTSAudioRawFrame(
            audio=resampled.tobytes(),
            sample_rate=self._target_rate,
            num_channels=frame.num_channels,
        )
        if hasattr(frame, 'context_id'):
            new_frame.context_id = frame.context_id

        await self.push_frame(new_frame, direction)

    @staticmethod
    def _normalize(samples: np.ndarray) -> np.ndarray:
        """Peak-normalize to -3dBFS to ensure strong signal for Opus encoder."""
        peak = np.max(np.abs(samples))
        if peak < 1.0:
            return np.zeros_like(samples, dtype=np.int16)
        target_peak = 32767 * NORMALIZE_TARGET  # ~23197
        gain = target_peak / peak
        if gain > 4.0:
            gain = 4.0  # Cap gain to avoid amplifying noise
        normalized = samples * gain
        return np.clip(normalized, -32768, 32767).astype(np.int16)

    def _debug_write(self, samples: np.ndarray) -> None:
        """Append audio to debug WAV file if DEBUG_AUDIO=1."""
        if not self._debug_audio:
            return
        try:
            if self._wav_file is None:
                self._wav_file = wave.open(DEBUG_WAV_PATH, "wb")
                self._wav_file.setnchannels(1)
                self._wav_file.setsampwidth(2)
                self._wav_file.setframerate(self._target_rate)
                logger.info("Debug WAV: writing to %s", DEBUG_WAV_PATH)
            self._wav_file.writeframes(samples.tobytes())
        except Exception as e:
            logger.warning("Debug WAV write error: %s", e)
