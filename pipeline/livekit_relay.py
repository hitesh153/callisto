"""
Callisto — LiveKit relay (replaces the Pipecat pipeline in relay mode).

    Chrome (Meet) --plays--> callisto_input sink
        callisto_input.monitor --parec--> rtc.AudioSource --> track "meeting-audio"  --> LiveKit room
    LiveKit room --> every subscribed remote audio track --> rtc.AudioStream(48k mono)
        --pacat (one per track)--> callisto_output sink --> callisto_mic (its monitor) --> Chrome mic

No PyAudio and no AI keys: all agent logic runs in the platform worker that
joins the same room. The participant identity (`callisto-relay`) comes from
the token the platform minted.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from array import array
from typing import Callable, Dict, Optional

from livekit import rtc

logger = logging.getLogger(__name__)

FRAME_MS = 20
ENERGY_THRESHOLD = 300.0   # int16 RMS that counts as "audio is flowing"


def rms_int16(data: bytes) -> float:
    """Root-mean-square of little-endian int16 PCM."""
    if len(data) < 2:
        return 0.0
    samples = array("h")
    samples.frombytes(data[: len(data) - (len(data) % 2)])
    if not samples:
        return 0.0
    return (sum(s * s for s in samples) / len(samples)) ** 0.5


def parec_cmd(device: str, rate: int) -> list[str]:
    return ["parec", f"--device={device}", "--format=s16le", f"--rate={rate}", "--channels=1",
            "--raw", f"--latency-msec={FRAME_MS}"]


def pacat_cmd(device: str, rate: int) -> list[str]:
    return ["pacat", "--playback", f"--device={device}", "--format=s16le", f"--rate={rate}", "--channels=1",
            "--raw", "--latency-msec=60"]


class LiveKitRelay:
    def __init__(
        self,
        url: str,
        token: str,
        *,
        sample_rate: int = 48000,
        capture_device: str = "callisto_input.monitor",
        playback_device: str = "callisto_output",
        track_name: str = "meeting-audio",
        on_meeting_audio: Optional[Callable[[], None]] = None,
        on_agent_audio: Optional[Callable[[], None]] = None,
    ) -> None:
        self._url = url
        self._token = token
        self._rate = sample_rate
        self._capture_device = capture_device
        self._playback_device = playback_device
        self._track_name = track_name
        self._on_meeting_audio = on_meeting_audio
        self._on_agent_audio = on_agent_audio

        self.room = rtc.Room()
        self.disconnected = asyncio.Event()
        self._source: Optional[rtc.AudioSource] = None
        self._capture_task: Optional[asyncio.Task] = None
        self._capture_proc: Optional[asyncio.subprocess.Process] = None
        self._playback: Dict[str, asyncio.Task] = {}
        self._stopping = False
        self.frames_published = 0
        self.frames_played = 0

    # ------------------------------------------------------------------
    async def start(self) -> None:
        self.room.on("track_subscribed", self._on_track_subscribed)
        self.room.on("track_unsubscribed", self._on_track_unsubscribed)
        self.room.on("disconnected", self._on_disconnected)

        await self.room.connect(self._url, self._token, rtc.RoomOptions(auto_subscribe=True))
        logger.info("Relay connected to LiveKit room %s as %s",
                    self.room.name, self.room.local_participant.identity)

        self._source = rtc.AudioSource(self._rate, 1)
        track = rtc.LocalAudioTrack.create_audio_track(self._track_name, self._source)
        opts = rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        await self.room.local_participant.publish_track(track, opts)
        logger.info("Relay published track %r", self._track_name)

        # tracks that were already there before we connected
        for participant in self.room.remote_participants.values():
            for pub in participant.track_publications.values():
                if pub.track is not None and pub.kind == rtc.TrackKind.KIND_AUDIO:
                    self._on_track_subscribed(pub.track, pub, participant)

        self._capture_task = asyncio.create_task(self._capture_loop(), name="callisto-relay-capture")

    async def stop(self) -> None:
        self._stopping = True
        if self._capture_task:
            self._capture_task.cancel()
            with contextlib.suppress(BaseException):
                await self._capture_task
        await self._kill(self._capture_proc)
        for sid in list(self._playback):
            await self._stop_playback(sid)
        with contextlib.suppress(Exception):
            await self.room.disconnect()
        if self._source is not None:
            with contextlib.suppress(Exception):
                await self._source.aclose()
        logger.info("Relay stopped (published %d frames, played %d frames)",
                    self.frames_published, self.frames_played)

    # ------------------------------------------------------------------
    # Meeting -> room
    # ------------------------------------------------------------------
    async def _capture_loop(self) -> None:
        bytes_per_frame = self._rate * FRAME_MS // 1000 * 2
        samples_per_frame = bytes_per_frame // 2
        while not self._stopping:
            self._capture_proc = await asyncio.create_subprocess_exec(
                *parec_cmd(self._capture_device, self._rate),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            proc = self._capture_proc
            try:
                while not self._stopping:
                    data = await proc.stdout.readexactly(bytes_per_frame)
                    frame = rtc.AudioFrame(data, self._rate, 1, samples_per_frame)
                    await self._source.capture_frame(frame)
                    self.frames_published += 1
                    if self._on_meeting_audio and self.frames_published % 5 == 0 and rms_int16(data) > ENERGY_THRESHOLD:
                        self._on_meeting_audio()
            except asyncio.IncompleteReadError:
                err = (await proc.stderr.read()).decode(errors="replace")[:300] if proc.stderr else ""
                logger.warning("parec exited (%s): %s", proc.returncode, err)
            finally:
                await self._kill(proc)
            if not self._stopping:
                await asyncio.sleep(1)  # restart capture

    # ------------------------------------------------------------------
    # Room -> meeting
    # ------------------------------------------------------------------
    def _on_track_subscribed(self, track: rtc.Track, publication: rtc.RemoteTrackPublication,
                             participant: rtc.RemoteParticipant) -> None:
        if track.kind != rtc.TrackKind.KIND_AUDIO or publication.sid in self._playback:
            return
        logger.info("Relay playing %s/%s (%s) into %s", participant.identity, publication.name,
                    publication.sid, self._playback_device)
        self._playback[publication.sid] = asyncio.create_task(
            self._play(track, publication.sid), name=f"callisto-relay-play-{publication.sid}")

    def _on_track_unsubscribed(self, track: rtc.Track, publication: rtc.RemoteTrackPublication,
                               participant: rtc.RemoteParticipant) -> None:
        if publication.sid in self._playback:
            asyncio.create_task(self._stop_playback(publication.sid))

    def _on_disconnected(self, reason=None) -> None:
        logger.info("Relay disconnected from LiveKit (%s)", reason)
        self.disconnected.set()

    async def _stop_playback(self, sid: str) -> None:
        task = self._playback.pop(sid, None)
        if task:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task

    async def _play(self, track: rtc.Track, sid: str) -> None:
        proc = await asyncio.create_subprocess_exec(
            *pacat_cmd(self._playback_device, self._rate),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        stream = rtc.AudioStream(track, sample_rate=self._rate, num_channels=1)
        try:
            async for ev in stream:
                data = ev.frame.data.tobytes()
                proc.stdin.write(data)
                await proc.stdin.drain()
                self.frames_played += 1
                if self._on_agent_audio and self.frames_played % 5 == 0 and rms_int16(data) > ENERGY_THRESHOLD:
                    self._on_agent_audio()
        except (BrokenPipeError, ConnectionResetError) as e:
            logger.warning("pacat for %s closed: %s", sid, e)
        finally:
            with contextlib.suppress(Exception):
                await stream.aclose()
            await self._kill(proc)

    @staticmethod
    async def _kill(proc: Optional[asyncio.subprocess.Process]) -> None:
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=2)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
