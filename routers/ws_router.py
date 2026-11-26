"""
Callisto — WebSocket Router
Streams real-time transcript entries to connected browser clients.

WS /ws/transcript/{session_id}
  - Replays all existing transcript entries on connect
  - Pushes new entries as they arrive (via session.ws_clients set)
  - Handles disconnects and session-not-found gracefully
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Request

from auth import websocket_key_ok
from session_manager import SessionManager

logger = logging.getLogger(__name__)
router = APIRouter()


def get_session_manager(request: Request) -> SessionManager:
    return request.app.state.session_manager


@router.websocket("/ws/transcript/{session_id}")
async def transcript_websocket(
    websocket: WebSocket,
    session_id: str,
):
    """
    WebSocket endpoint for real-time transcript streaming.

    The client connects here after receiving a session_id from POST /join.
    On connect:
      1. Replay all past transcript entries (so the UI catches up)
      2. Register the WebSocket in session.ws_clients
      3. Wait for disconnect (new entries are pushed by session.append_transcript)
    """
    # Manually get session manager from app state since WS endpoints
    # don't support Depends() the same way HTTP endpoints do
    sm: SessionManager = websocket.app.state.session_manager

    if not websocket_key_ok(websocket):
        await websocket.close(code=1008, reason="Invalid internal key")
        return

    session = await sm.get_session(session_id)
    if not session:
        await websocket.close(code=1008, reason=f"Session '{session_id}' not found")
        return

    await websocket.accept()
    logger.info("WS client connected for session %s", session_id)

    # Replay existing transcript
    for entry in session.transcript:
        try:
            await websocket.send_json(entry.model_dump(mode="json"))
        except Exception:
            await websocket.close()
            return

    # Register for future entries
    session.ws_clients.add(websocket)

    try:
        # Keep the connection alive; the client can send pings/heartbeats
        while True:
            data = await websocket.receive_text()
            # Echo pings back as pongs
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        logger.info("WS client disconnected from session %s", session_id)
    except Exception as e:
        logger.warning("WS error for session %s: %s", session_id, e)
    finally:
        session.ws_clients.discard(websocket)
