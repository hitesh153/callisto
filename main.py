"""
Callisto — FastAPI Application Entry Point

Start with:
    uvicorn main:app --host 127.0.0.1 --port 8765 --reload

Control panel:
    http://127.0.0.1:8765/ui
"""
from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import os
import asyncio
import subprocess
import time

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from config import check_startup_security, get_settings, is_loopback
from models.schemas import HealthResponse
from routers.bot_router import router as bot_router
from routers.ws_router import router as ws_router
from session_manager import SessionManager

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
logger = logging.getLogger("callisto")


def audio_devices_ok(settings) -> bool:
    """Relay mode: the PulseAudio sinks/source exist. Pipecat mode: PyAudio finds BlackHole/pulse."""
    if settings.pipeline_mode == "relay":
        try:
            sinks = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True, timeout=5).stdout
            sources = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True, timeout=5).stdout
        except Exception:
            return False
        names = {line.split("\t")[1] for line in (sinks + sources).splitlines() if "\t" in line}
        return {settings.pulse_meeting_sink, settings.pulse_bot_sink, settings.pulse_bot_source} <= names
    try:
        from audio.device_finder import find_blackhole_device_pair  # imports PyAudio

        find_blackhole_device_pair(
            input_device_name=settings.blackhole_input_device_name,
            output_device_name=settings.blackhole_output_device_name,
        )
        return True
    except Exception as e:
        logger.warning("Audio devices: %s", e)
        return False


# ---------------------------------------------------------------------------
# Lifespan (startup / shutdown)
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Run startup checks, then yield, then clean up on shutdown."""
    settings = get_settings()
    logger.info("═" * 60)
    logger.info("  Callisto is starting up")
    logger.info("═" * 60)

    check_startup_security(settings)  # weak key off loopback -> refuse to start
    logger.info("  pipeline_mode=%s stub_meet=%s", settings.pipeline_mode, settings.stub_meet)
    if settings.stub_meet and not is_loopback(settings.fastapi_host):
        logger.warning("STUB_MEET is on while bound to %s: dev/test only, never in production.", settings.fastapi_host)

    app.state.blackhole_ok = audio_devices_ok(settings)
    if app.state.blackhole_ok:
        logger.info("✓ Virtual audio devices found")
    else:
        logger.warning("✗ Virtual audio devices not found — the service will start but bots cannot join meetings.")

    # Create the session manager
    app.state.session_manager = SessionManager(max_sessions=settings.max_concurrent_sessions)
    logger.info("✓ Session manager ready (max %d concurrent)", settings.max_concurrent_sessions)
    logger.info("✓ Control panel → http://%s:%d/ui", settings.fastapi_host, settings.fastapi_port)
    logger.info("═" * 60)

    yield  # Server is running

    # Shutdown: terminate all active sessions
    logger.info("Shutting down — terminating active sessions...")
    await app.state.session_manager.terminate_all()
    logger.info("Callisto stopped.")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

# The OpenAPI schema and Swagger UI describe every route and are served
# without the internal key, so they are off unless CALLISTO_ENABLE_DOCS=true
# (local development only).
_docs = os.getenv("CALLISTO_ENABLE_DOCS", "").strip().lower() in ("1", "true", "yes")

app = FastAPI(
    title="Callisto — AI Meeting Bot",
    description="Self-hosted AI agent for Google Meet. No third-party infra.",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)

# Server-to-server API: no browser origins unless CALLISTO_CORS_ORIGINS lists them.
_cors = [o.strip() for o in os.getenv("CALLISTO_CORS_ORIGINS", "").split(",") if o.strip()]
if _cors:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["X-Internal-Key", "Content-Type"],
    )

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

app.include_router(bot_router, tags=["Bot"])
app.include_router(ws_router, tags=["WebSocket"])

# The old standalone control panel (ui/index.html) calls the API without the
# internal key, so it is no longer served: drive Callisto from the platform
# (or curl with X-Internal-Key).

# Dev/test only (STUB_MEET=true): a local page that mimics the Meet lobby, so
# the full join -> relay path runs without meet.google.com. Public static files.
stub_dir = Path(__file__).parent / "ui" / "stub"
if get_settings().stub_meet and stub_dir.exists():
    app.mount("/stub", StaticFiles(directory=str(stub_dir), html=True), name="stub")


AUDIO_RECHECK_SEC = 5.0


@app.get("/health", response_model=HealthResponse, tags=["System"])
async def health():
    """Service health, virtual audio devices, and active session count (no auth)."""
    settings = get_settings()
    sm: SessionManager = app.state.session_manager
    # Degraded (still HTTP 200, so the process is not restarted): without the
    # virtual audio devices the service runs but no bot can join a meeting.
    # Relay mode re-checks (two quick pactl calls, cached a few seconds), so a
    # PulseAudio that came up late -- or died -- shows on the next call.
    if settings.pipeline_mode == "relay":
        now = time.monotonic()
        if now - getattr(app.state, "audio_checked_at", 0.0) > AUDIO_RECHECK_SEC:
            app.state.blackhole_ok = await asyncio.to_thread(audio_devices_ok, settings)
            app.state.audio_checked_at = now
    audio_ok = bool(getattr(app.state, "blackhole_ok", False))
    return HealthResponse(
        status="ok" if audio_ok else "degraded",
        pipeline_mode=settings.pipeline_mode,
        audio_devices="found" if audio_ok else "not_found",
        active_sessions=sm.active_count,
        max_sessions=settings.max_concurrent_sessions,
    )
