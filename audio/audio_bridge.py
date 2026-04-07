"""
Callisto — Audio Bridge
Async-friendly read/write bridge between PyAudio (BlackHole) and asyncio queues.

Flow:
  Chrome outputs audio → BlackHole input side → PyAudio input stream
      → in_queue → Pipecat pipeline reads chunks

  Pipecat TTS output → out_queue → PyAudio output stream
      → BlackHole output side → Chrome picks up as microphone input
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Optional

import numpy as np
import pyaudio

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024          # frames per PyAudio callback
SAMPLE_FORMAT = pyaudio.paInt16
SAMPLE_WIDTH = 2           # bytes per sample (int16)
TARGET_SAMPLE_RATE = 16000 # Deepgram works best at 16kHz


class AudioBridge:
    """
    Opens two PyAudio streams targeting BlackHole by device index.
    Exposes async read/write methods for use inside the Pipecat pipeline.
    """

    def __init__(
        self,
        input_index: int,
        output_index: int,
        device_sample_rate: int = 48000,
        channels: int = 2,
    ) -> None:
        self._input_index = input_index
        self._output_index = output_index
        self._device_rate = device_sample_rate
        self._channels = channels

        self._pa: Optional[pyaudio.PyAudio] = None
        self._in_stream: Optional[pyaudio.Stream] = None
        self._out_stream: Optional[pyaudio.Stream] = None

        self._in_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)
        self._out_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._running = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Open PyAudio streams and start the bridge."""
        self._loop = asyncio.get_running_loop()
        self._pa = pyaudio.PyAudio()
        self._running = True

        self._in_stream = self._pa.open(
            format=SAMPLE_FORMAT,
            channels=self._channels,
            rate=self._device_rate,
            input=True,
            input_device_index=self._input_index,
            frames_per_buffer=CHUNK_SIZE,
            stream_callback=self._input_callback,
        )

        self._out_stream = self._pa.open(
            format=SAMPLE_FORMAT,
            channels=self._channels,
            rate=self._device_rate,
            output=True,
            output_device_index=self._output_index,
            frames_per_buffer=CHUNK_SIZE,
            stream_callback=self._output_callback,
        )

        self._in_stream.start_stream()
        self._out_stream.start_stream()
        logger.info("AudioBridge started (in=%d, out=%d, rate=%d Hz)", self._input_index, self._output_index, self._device_rate)

    async def stop(self) -> None:
        """Close streams gracefully."""
        self._running = False
        for stream in (self._in_stream, self._out_stream):
            if stream and stream.is_active():
                stream.stop_stream()
                stream.close()
        if self._pa:
            self._pa.terminate()
        self._pa = self._in_stream = self._out_stream = None
        logger.info("AudioBridge stopped")

    # ------------------------------------------------------------------
    # PyAudio callbacks (run in a C thread — must not use await)
    # ------------------------------------------------------------------

    def _input_callback(self, in_data, frame_count, time_info, status):
        """Called by PyAudio when new audio arrives from BlackHole (meeting audio)."""
        if self._running and self._loop and not self._in_queue.full():
            # Downsample from device rate (48kHz) to TARGET_SAMPLE_RATE (16kHz)
            pcm = self._downsample(in_data)
            self._loop.call_soon_threadsafe(self._in_queue.put_nowait, pcm)
        return (None, pyaudio.paContinue)

    def _output_callback(self, in_data, frame_count, time_info, status):
        """Called by PyAudio when it needs audio to write to BlackHole (bot speech → Chrome mic)."""
        try:
            # Non-blocking get from queue
            pcm_16k = self._out_queue.get_nowait()
            # Upsample from 16kHz back to device rate for BlackHole
            pcm = self._upsample(pcm_16k)
            # Pad or trim to exactly frame_count * channels * SAMPLE_WIDTH bytes
            needed = frame_count * self._channels * SAMPLE_WIDTH
            if len(pcm) < needed:
                pcm = pcm + b'\x00' * (needed - len(pcm))
            else:
                pcm = pcm[:needed]
            return (pcm, pyaudio.paContinue)
        except asyncio.QueueEmpty:
            # No audio ready — output silence
            silence = b'\x00' * frame_count * self._channels * SAMPLE_WIDTH
            return (silence, pyaudio.paContinue)

    # ------------------------------------------------------------------
    # Async interface for the pipeline
    # ------------------------------------------------------------------

    async def read_audio_chunk(self) -> bytes:
        """
        Await the next chunk of meeting audio (16kHz, mono, int16 PCM).
        Called by BlackHoleInputTransport.
        """
        return await self._in_queue.get()

    async def write_audio_chunk(self, pcm: bytes) -> None:
        """
        Queue a chunk of bot speech (16kHz, mono, int16 PCM) to play into the meeting.
        Called by BlackHoleOutputTransport.
        """
        if not self._out_queue.full():
            await self._out_queue.put(pcm)

    # ------------------------------------------------------------------
    # Sample rate conversion helpers
    # ------------------------------------------------------------------

    def _downsample(self, pcm_bytes: bytes) -> bytes:
        """Convert stereo 48kHz int16 PCM → mono 16kHz int16 PCM."""
        arr = np.frombuffer(pcm_bytes, dtype=np.int16)

        # Stereo → mono by averaging channels
        if self._channels == 2:
            arr = arr.reshape(-1, 2).mean(axis=1).astype(np.int16)

        # Downsample 48kHz → 16kHz (factor of 3)
        ratio = self._device_rate // TARGET_SAMPLE_RATE
        if ratio > 1:
            arr = arr[::ratio]

        return arr.tobytes()

    def _upsample(self, pcm_bytes: bytes) -> bytes:
        """Convert mono 16kHz int16 PCM → stereo 48kHz int16 PCM."""
        arr = np.frombuffer(pcm_bytes, dtype=np.int16)

        # Upsample 16kHz → 48kHz by repeating samples
        ratio = self._device_rate // TARGET_SAMPLE_RATE
        if ratio > 1:
            arr = np.repeat(arr, ratio)

        # Mono → stereo
        if self._channels == 2:
            arr = np.column_stack([arr, arr]).flatten()

        return arr.astype(np.int16).tobytes()
