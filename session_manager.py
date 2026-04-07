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
from typing import Optional

from fastapi import WebSocket

from models.schemas import SessionStatus, SessionStatusLiteral, TranscriptEntry

logger = logging.getLogger(__name__)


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

    joined_at: Optional[datetime] = None
    participant_count: Optional[int] = None
    last_audio_at: Optional[float] = None   # event loop time of last VAD activity

    transcript: list[TranscriptEntry] = field(default_factory=list)
    ws_clients: set[WebSocket] = field(default_factory=set, repr=False)

    error_message: Optional[str] = None

    # ------------------------------------------------------------------
    # Helpers called from the pipeline (not async — called from callbacks)
    # ------------------------------------------------------------------

    def update_status(self, status: SessionStatusLiteral) -> None:
        self.status = status
        logger.info("Session %s → %s", self.session_id, status)

    def append_transcript(self, entry: TranscriptEntry) -> None:
        self.transcript.append(entry)
        self.last_audio_at = asyncio.get_event_loop().time()
        # Broadcast to all connected WebSocket clients (fire-and-forget)
        for ws in list(self.ws_clients):
            asyncio.create_task(self._send_to_ws(ws, entry))

    async def _send_to_ws(self, ws: WebSocket, entry: TranscriptEntry) -> None:
        try:
            await ws.send_json(entry.model_dump(mode="json"))
        except Exception:
            self.ws_clients.discard(ws)

    async def set_error(self, message: str) -> None:
        self.error_message = message
        self.update_status("error")
        logger.error("Session %s error: %s", self.session_id, message)

    def to_status(self) -> SessionStatus:
        return SessionStatus(
            session_id=self.session_id,
            status=self.status,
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
            )
            self._sessions[session_id] = session
            logger.info("Created session %s for %s", session_id, meeting_url)
            return session

    async def get_session(self, session_id: str) -> Optional[BotSession]:
        return self._sessions.get(session_id)

    async def terminate_session(self, session_id: str) -> bool:
        session = self._sessions.get(session_id)
        if not session:
            return False

        session.update_status("leaving")
        session.stop_event.set()

        if session.task and not session.task.done():
            # Give the pipeline 10s to clean up gracefully
            try:
                await asyncio.wait_for(session.task, timeout=10)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                session.task.cancel()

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
