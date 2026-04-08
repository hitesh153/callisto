"""
Callisto — Audio Level Logger
Lightweight pipeline processor that logs audio volume at regular intervals.
Insert at any point in the pipeline to verify audio is flowing.
"""
from __future__ import annotations

import asyncio
import logging

import numpy as np

from pipecat.frames.frames import Frame, InputAudioRawFrame, TTSAudioRawFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

logger = logging.getLogger(__name__)


class AudioLevelLogger(FrameProcessor):
    """Logs audio frame count and RMS level every N seconds."""

    def __init__(self, label: str, log_interval_sec: float = 5.0, **kwargs):
        super().__init__(**kwargs)
        self._label = label
        self._log_interval = log_interval_sec
        self._last_log_time: float = 0.0
        self._frame_count: int = 0
        self._peak_rms: float = 0.0

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        if isinstance(frame, (InputAudioRawFrame, TTSAudioRawFrame)):
            self._frame_count += 1

            # Compute RMS for this chunk
            samples = np.frombuffer(frame.audio, dtype=np.int16).astype(np.float64)
            if len(samples) > 0:
                rms = np.sqrt(np.mean(samples ** 2))
                self._peak_rms = max(self._peak_rms, rms)

            now = asyncio.get_event_loop().time()
            if now - self._last_log_time >= self._log_interval:
                logger.info(
                    "[%s] %d frames, peak_rms=%.0f, rate=%dHz, ch=%d",
                    self._label,
                    self._frame_count,
                    self._peak_rms,
                    frame.sample_rate,
                    frame.num_channels,
                )
                self._frame_count = 0
                self._peak_rms = 0.0
                self._last_log_time = now

        await self.push_frame(frame, direction)
