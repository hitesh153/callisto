"""
Callisto — Custom Pipecat Transports for BlackHole

We implement thin FrameProcessor wrappers that target specific BlackHole
device indices, rather than using LocalAudioTransport which uses the
system default device.
"""
from __future__ import annotations

import asyncio
import logging

from pipecat.frames.frames import AudioRawFrame, Frame, EndFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from audio.audio_bridge import AudioBridge, TARGET_SAMPLE_RATE

logger = logging.getLogger(__name__)


class BlackHoleInputTransport(FrameProcessor):
    """
    Continuously reads raw PCM audio from AudioBridge
    (meeting audio that Chrome routed to BlackHole) and emits
    AudioRawFrame objects downstream into the Pipecat pipeline.

    Format: 16kHz mono int16 PCM
    """

    def __init__(self, bridge: AudioBridge, **kwargs) -> None:
        super().__init__(**kwargs)
        self._bridge = bridge
        self._running = False
        self._task: asyncio.Task | None = None

    async def start(self, frame: Frame) -> None:
        self._running = True
        self._task = asyncio.create_task(self._read_loop())

    async def stop(self, frame: Frame) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _read_loop(self) -> None:
        """Continuously read audio chunks and push them downstream."""
        while self._running:
            try:
                pcm = await self._bridge.read_audio_chunk()
                frame = AudioRawFrame(
                    audio=pcm,
                    sample_rate=TARGET_SAMPLE_RATE,
                    num_channels=1,
                )
                await self.push_frame(frame)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("BlackHoleInputTransport read error: %s", e)
                await asyncio.sleep(0.01)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        # Input transport only emits frames from its read loop.
        # Pass through anything else (e.g. EndFrame, control frames).
        await self.push_frame(frame, direction)


class BlackHoleOutputTransport(FrameProcessor):
    """
    Receives AudioRawFrame from the TTS processor and writes the PCM
    to AudioBridge, which routes it to Chrome's microphone via BlackHole.

    Expects: 16kHz mono int16 PCM (Cartesia outputs at configured sample_rate)
    """

    def __init__(self, bridge: AudioBridge, **kwargs) -> None:
        super().__init__(**kwargs)
        self._bridge = bridge

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        if isinstance(frame, AudioRawFrame):
            await self._bridge.write_audio_chunk(frame.audio)
        else:
            await self.push_frame(frame, direction)
