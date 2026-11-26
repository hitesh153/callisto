"""
Callisto — Bot HTTP Router
REST endpoints: /join, /leave, /status/:id, /sessions
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from auth import require_internal_key
from config import get_settings
from meet_url import InvalidMeetingUrl, canonical_meet_url
from models.schemas import (
    JoinRequest,
    JoinResponse,
    LeaveRequest,
    SessionStatus,
)
from session_manager import SessionControlError, SessionManager, SessionNotControllableError

logger = logging.getLogger(__name__)
# Every route here needs X-Internal-Key (only /health in main.py is open).
router = APIRouter(dependencies=[Depends(require_internal_key)])


def _runner(mode: str):
    """The session coroutine for the configured pipeline (Pipecat imported lazily)."""
    if mode == "pipecat":
        from pipeline.bot_pipeline import run_bot_session  # needs requirements.txt (Pipecat, PyAudio)

        return run_bot_session
    from pipeline.relay_session import run_relay_session

    return run_relay_session


def get_session_manager(request: Request) -> SessionManager:
    return request.app.state.session_manager


# ---------------------------------------------------------------------------
# POST /join
# ---------------------------------------------------------------------------

@router.post("/join", response_model=JoinResponse)
async def join_meeting(
    body: JoinRequest,
    sm: SessionManager = Depends(get_session_manager),
):
    """
    Deploy a bot to a Google Meet URL.
    Returns a session_id immediately; the bot joins asynchronously.
    """
    settings = get_settings()
    try:
        meeting_url = canonical_meet_url(body.meeting_url)
    except InvalidMeetingUrl as e:
        raise HTTPException(status_code=422, detail=str(e))

    relay = {}
    if settings.pipeline_mode == "relay":
        if not body.livekit_token or not (body.livekit_url or settings.livekit_url):
            raise HTTPException(status_code=422, detail="relay mode needs livekit_url and livekit_token")
        if body.callback_url and not body.callback_url.startswith(("http://", "https://")):
            raise HTTPException(status_code=422, detail="callback_url must be http(s)")
        relay = {
            "livekit_url": body.livekit_url or settings.livekit_url,
            "livekit_token": body.livekit_token,
            "callback_url": body.callback_url,
            "callback_secret": body.callback_secret,
            "guest": body.guest,
        }
    try:
        runner = _runner(settings.pipeline_mode)
    except ImportError as e:
        raise HTTPException(status_code=500, detail=f"pipeline '{settings.pipeline_mode}' is not installed: {e}")

    name = (body.persona_name or settings.bot_persona_name).strip()[:60] or settings.bot_persona_name
    try:
        session = await sm.create_session(
            meeting_url=meeting_url,
            persona_name=name,
            system_prompt=body.system_prompt,
            context=body.context,
            **relay,
        )
    except RuntimeError as e:
        raise HTTPException(status_code=429, detail=str(e))

    # Fire-and-forget: pipeline runs in background task
    session.task = asyncio.create_task(runner(session))

    logger.info("Session %s dispatched", session.session_id)
    return JoinResponse(session_id=session.session_id, status="joining")


# ---------------------------------------------------------------------------
# POST /leave
# ---------------------------------------------------------------------------

@router.post("/leave")
async def leave_meeting(
    body: LeaveRequest,
    sm: SessionManager = Depends(get_session_manager),
):
    """Tell the bot to leave a meeting gracefully."""
    success = await sm.terminate_session(body.session_id)
    if not success:
        raise HTTPException(status_code=404, detail=f"Session '{body.session_id}' not found")
    return {"status": "leaving", "session_id": body.session_id}


# ---------------------------------------------------------------------------
# GET /status/{session_id}
# ---------------------------------------------------------------------------

@router.get("/status/{session_id}", response_model=SessionStatus)
async def get_status(
    session_id: str,
    sm: SessionManager = Depends(get_session_manager),
):
    """Poll session status (participant count, transcript, state)."""
    session = await sm.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found")
    return session.to_status()


# ---------------------------------------------------------------------------
# GET /sessions
# ---------------------------------------------------------------------------

@router.get("/sessions", response_model=list[SessionStatus])
async def list_sessions(sm: SessionManager = Depends(get_session_manager)):
    """List all sessions (active, ended, errored)."""
    return sm.get_all_statuses()


# ---------------------------------------------------------------------------
# POST /sessions/{session_id}/mute
# ---------------------------------------------------------------------------

@router.post("/sessions/{session_id}/mute", response_model=SessionStatus)
async def mute_session(
    session_id: str,
    sm: SessionManager = Depends(get_session_manager),
):
    """Mute the bot in the active Google Meet UI."""
    try:
        return await sm.set_session_muted(session_id, True)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found")
    except SessionNotControllableError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except SessionControlError as e:
        raise HTTPException(status_code=500, detail=str(e))


# ---------------------------------------------------------------------------
# POST /sessions/{session_id}/unmute
# ---------------------------------------------------------------------------

@router.post("/sessions/{session_id}/unmute", response_model=SessionStatus)
async def unmute_session(
    session_id: str,
    sm: SessionManager = Depends(get_session_manager),
):
    """Unmute the bot in the active Google Meet UI."""
    try:
        return await sm.set_session_muted(session_id, False)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Session '{session_id}' not found")
    except SessionNotControllableError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except SessionControlError as e:
        raise HTTPException(status_code=500, detail=str(e))
