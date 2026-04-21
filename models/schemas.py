"""
Callisto — Pydantic request/response schemas for the HTTP API.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, HttpUrl


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------

class JoinRequest(BaseModel):
    meeting_url: str  # e.g. https://meet.google.com/abc-defg-hij
    persona_name: Optional[str] = None          # overrides BOT_PERSONA_NAME
    system_prompt: Optional[str] = None         # fully replaces default prompt
    context: Optional[str] = None               # appended to default prompt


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
    blackhole: str          # "found" | "not_found"
    active_sessions: int
    max_sessions: int
