"""
Callisto — Pydantic request/response schemas for the HTTP API.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------

class JoinRequest(BaseModel):
    meeting_url: str = Field(..., max_length=200)  # https://meet.google.com/abc-defg-hij only
    persona_name: Optional[str] = Field(None, max_length=60)   # display name in the meeting
    system_prompt: Optional[str] = Field(None, max_length=8000)  # pipecat mode only
    context: Optional[str] = Field(None, max_length=8000)        # pipecat mode only

    # Relay mode: the LiveKit room the meeting audio is bridged into.
    livekit_url: Optional[str] = Field(None, max_length=500)
    livekit_token: Optional[str] = Field(None, max_length=4000)
    # Status callbacks: POST callback_url {session_id, status, error_message,
    # participant_count} with header X-Callisto-Secret: callback_secret.
    callback_url: Optional[str] = Field(None, max_length=1000)
    callback_secret: Optional[str] = Field(None, max_length=200)
    guest: bool = True   # fresh temporary browser profile, join as a named guest


class LeaveRequest(BaseModel):
    session_id: str


# ---------------------------------------------------------------------------
# Response building blocks
# ---------------------------------------------------------------------------

class TranscriptEntry(BaseModel):
    speaker: str                                # "bot" or participant display name
    text: str
    timestamp: datetime
    direction: Literal["in", "out"]             # "in" = heard, "out" = spoken by bot


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------

class JoinResponse(BaseModel):
    session_id: str
    status: str = "joining"


SessionStatusLiteral = Literal[
    "joining",
    "waiting_admission",   # guest asked to join; waiting for the host
    "in_meeting",
    "listening",
    "speaking",
    "leaving",
    "ended",
    "error",
]


class SessionStatus(BaseModel):
    session_id: str
    status: SessionStatusLiteral
    is_muted: bool = False
    meeting_url: str
    persona_name: str
    joined_at: Optional[datetime] = None
    participant_count: Optional[int] = None
    transcript: list[TranscriptEntry] = []
    error_message: Optional[str] = None


class HealthResponse(BaseModel):
    status: str
    pipeline_mode: str
    audio_devices: str      # "found" | "not_found" (PulseAudio sinks or BlackHole)
    active_sessions: int
    max_sessions: int
