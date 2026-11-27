"""
Callisto — Session Manager
Thread-safe registry of active BotSession objects.
Each session runs as an independent asyncio Task.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

import httpx
from fastapi import WebSocket

from models.schemas import SessionStatus, SessionStatusLiteral, TranscriptEntry

if TYPE_CHECKING:
    from browser.google_meet import GoogleMeetDriver
    from pipecat.pipeline.worker import PipelineWorker

TERMINAL_STATUSES = ("ended", "error")
CALLBACK_TIMEOUT_SEC = 10.0

logger = logging.getLogger(__name__)


class SessionControlError(RuntimeError):
    """Base error for live browser/session control failures."""


class SessionNotControllableError(SessionControlError):
    """Raised when a session cannot accept live control commands."""


@dataclass
class BotSession:
    """Represents one active meeting bot session."""

    session_id: str
    meeting_url: str
    persona_name: str
    system_prompt: Optional[str]
    context: Optional[str]

    status: SessionStatusLiteral = "joining"
    task: Optional[asyncio.Task] = field(default=None, repr=False)
    stop_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    control_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    meet_driver: Optional["GoogleMeetDriver"] = field(default=None, repr=False)
    pipeline_task: Optional["PipelineWorker"] = field(default=None, repr=False)

    joined_at: Optional[datetime] = None
    participant_count: Optional[int] = None
    last_audio_at: Optional[float] = None   # event loop time of last VAD activity
    is_muted: bool = False

    transcript: list[TranscriptEntry] = field(default_factory=list)
    ws_clients: set[WebSocket] = field(default_factory=set, repr=False)

    error_message: Optional[str] = None

    # Relay mode (LiveKit) + status callbacks
    livekit_url: Optional[str] = field(default=None, repr=False)
    livekit_token: Optional[str] = field(default=None, repr=False)
    callback_url: Optional[str] = field(default=None, repr=False)
    callback_secret: Optional[str] = field(default=None, repr=False)
    guest: bool = True
    _callback_queue: Optional[asyncio.Queue] = field(default=None, repr=False)
    _callback_task: Optional[asyncio.Task] = field(default=None, repr=False)
    _last_status_set: Optional[str] = field(default=None, repr=False)

    # ------------------------------------------------------------------
    # Helpers called from the pipeline (not async — called from callbacks)
    # ------------------------------------------------------------------

    def update_status(self, status: SessionStatusLiteral) -> None:
        if self.status in TERMINAL_STATUSES:
            return  # ended/error are final: never reopened, never reported twice
        if status == self._last_status_set:
            return  # same status again (e.g. "leaving" from /leave and the run loop)
        self._last_status_set = status
        self.status = status
        logger.info("Session %s → %s", self.session_id, status)
        self._queue_callback()

    def mark_audio(self) -> None:
        """Meeting audio was heard (relay energy or a transcript): resets the silence timer."""
        try:
            self.last_audio_at = asyncio.get_running_loop().time()
        except RuntimeError:
            pass

    # ------------------------------------------------------------------
    # Status callbacks: posted in order by one task per session, so a status
    # set from sync code still reaches the platform, and `ended` is not lost
    # when the run task is cancelled.
    # ------------------------------------------------------------------

    def _queue_callback(self) -> None:
        if not self.callback_url:
            return
        payload = {
            "session_id": self.session_id,
            "status": self.status,
            "error_message": self.error_message,
            "participant_count": self.participant_count,
        }
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._callback_queue is None:
            self._callback_queue = asyncio.Queue()
            self._callback_task = loop.create_task(self._callback_sender())
        self._callback_queue.put_nowait(payload)

    async def _callback_sender(self) -> None:
        assert self._callback_queue is not None
        headers = {"X-Callisto-Secret": self.callback_secret or ""}
        async with httpx.AsyncClient(timeout=CALLBACK_TIMEOUT_SEC) as client:
            while True:
                payload = await self._callback_queue.get()
                for attempt in range(3):
                    try:
                        r = await client.post(self.callback_url, json=payload, headers=headers)
                        logger.info("Session %s callback %s -> HTTP %s", self.session_id, payload["status"], r.status_code)
                        if r.status_code < 500:
                            break
                    except Exception as e:
                        logger.warning("Session %s callback %s failed: %s", self.session_id, payload["status"], e)
                    await asyncio.sleep(0.5 * (attempt + 1))
                self._callback_queue.task_done()

    async def flush_callbacks(self, timeout: float = 15.0) -> None:
        """Wait until every queued callback was posted (or gave up), then stop the sender."""
        if self._callback_queue is None:
            return
        try:
            await asyncio.wait_for(self._callback_queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("Session %s: callbacks not drained within %ss", self.session_id, timeout)
        if self._callback_task and not self._callback_task.done():
            self._callback_task.cancel()

    def append_transcript(self, entry: TranscriptEntry) -> None:
        self.transcript.append(entry)
        self.mark_audio()
        # Broadcast to all connected WebSocket clients (fire-and-forget)
        for ws in list(self.ws_clients):
            asyncio.create_task(self._send_to_ws(ws, entry))

    async def _send_to_ws(self, ws: WebSocket, entry: TranscriptEntry) -> None:
        try:
            await ws.send_json(entry.model_dump(mode="json"))
        except Exception:
            self.ws_clients.discard(ws)

    async def set_error(self, message: str) -> None:
        if self.status in TERMINAL_STATUSES:
            return
        self.error_message = (message or "")[:500]
        self.update_status("error")
        logger.error("Session %s error: %s", self.session_id, message)

    async def attach_meet_driver(self, meet_driver: "GoogleMeetDriver") -> None:
        async with self.control_lock:
            self.meet_driver = meet_driver

    async def clear_meet_driver(self) -> None:
        async with self.control_lock:
            self.meet_driver = None

    async def attach_pipeline_task(self, pipeline_task: "PipelineWorker") -> None:
        async with self.control_lock:
            self.pipeline_task = pipeline_task

    async def clear_pipeline_task(self) -> None:
        async with self.control_lock:
            self.pipeline_task = None

    async def refresh_mute_state(self) -> bool:
        async with self.control_lock:
            if not self.meet_driver:
                raise SessionNotControllableError("Session is not yet controllable")
            try:
                self.is_muted = await self.meet_driver.get_microphone_muted_state()
            except SessionControlError:
                raise
            except Exception as e:
                raise SessionControlError(str(e)) from e
            return self.is_muted

    async def set_muted(self, muted: bool) -> SessionStatus:
        async with self.control_lock:
            if self.status in ("joining", "waiting_admission", "leaving", "ended", "error"):
                raise SessionNotControllableError(
                    f"Session '{self.session_id}' is not controllable while {self.status}"
                )
            if not self.meet_driver:
                raise SessionNotControllableError(
                    f"Session '{self.session_id}' is not yet controllable"
                )

            try:
                if muted:
                    self.is_muted = await self.meet_driver.mute_microphone()
                else:
                    self.is_muted = await self.meet_driver.unmute_microphone()

                if muted and self.pipeline_task:
                    from pipecat.frames.frames import InterruptionFrame  # pipecat mode only

                    await self.pipeline_task.queue_frame(InterruptionFrame())
                    if self.status == "speaking":
                        self.update_status("listening")
            except SessionControlError:
                raise
            except Exception as e:
                raise SessionControlError(str(e)) from e

            return self.to_status()

    def to_status(self) -> SessionStatus:
        return SessionStatus(
            session_id=self.session_id,
            status=self.status,
            is_muted=self.is_muted,
            meeting_url=self.meeting_url,
            persona_name=self.persona_name,
            joined_at=self.joined_at,
            participant_count=self.participant_count,
            transcript=self.transcript,
            error_message=self.error_message,
        )


class SessionManager:
    """
    Singleton registry of all active BotSession objects.
    All mutating operations are protected by an asyncio.Lock.
    """

    def __init__(self, max_sessions: int = 1) -> None:
        self._sessions: dict[str, BotSession] = {}
        self._lock = asyncio.Lock()
        self._max_sessions = max_sessions

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def create_session(
        self,
        meeting_url: str,
        persona_name: str,
        system_prompt: Optional[str] = None,
        context: Optional[str] = None,
        **relay: object,
    ) -> BotSession:
        async with self._lock:
            active = [s for s in self._sessions.values() if s.status not in ("ended", "error")]
            if len(active) >= self._max_sessions:
                raise RuntimeError(
                    f"Max concurrent sessions ({self._max_sessions}) reached. "
                    "Leave the current session before starting a new one."
                )

            session_id = str(uuid.uuid4())[:8]  # short ID for readability
            session = BotSession(
                session_id=session_id,
                meeting_url=meeting_url,
                persona_name=persona_name,
                system_prompt=system_prompt,
                context=context,
                **relay,
            )
            self._sessions[session_id] = session
            logger.info("Created session %s for %s", session_id, meeting_url)
            return session

    async def get_session(self, session_id: str) -> Optional[BotSession]:
        return self._sessions.get(session_id)

    async def set_session_muted(self, session_id: str, muted: bool) -> SessionStatus:
        session = self._sessions.get(session_id)
        if not session:
            raise KeyError(session_id)
        return await session.set_muted(muted)

    async def terminate_session(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if not session:
            return False

        if session.status not in TERMINAL_STATUSES:
            session.update_status("leaving")
        session.stop_event.set()

        if session.task and not session.task.done():
            # Give the pipeline 10s to clean up gracefully
            try:
                await asyncio.wait_for(asyncio.shield(session.task), timeout=10)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                session.task.cancel()
                try:
                    await asyncio.wait_for(session.task, timeout=5)
                except BaseException:
                    pass
        # Whatever happened inside, the platform hears a terminal status.
        session.update_status("ended")
        await session.flush_callbacks()
        return True

    def get_all_statuses(self) -> list[SessionStatus]:
        return [s.to_status() for s in self._sessions.values()]

    async def terminate_all(self) -> None:
        """Called on server shutdown to clean up all active sessions."""
        session_ids = list(self._sessions.keys())
        for sid in session_ids:
            await self.terminate_session(sid)

    @property
    def active_count(self) -> int:
        return sum(
            1 for s in self._sessions.values()
            if s.status not in ("ended", "error")
        )
