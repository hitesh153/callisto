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

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from audio.device_finder import find_blackhole_device_pair, BlackHoleNotFoundError
from config import get_settings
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

    # Validate BlackHole devices are available (dual-device setup)
    try:
        bh = find_blackhole_device_pair(
            input_device_name=settings.blackhole_input_device_name,
            output_device_name=settings.blackhole_output_device_name,
        )
        app.state.blackhole_ok = True
        logger.info(
            "✓ BlackHole found — input: %d (%s), output: %d (%s)",
            bh["input_index"], settings.blackhole_input_device_name,
            bh["output_index"], settings.blackhole_output_device_name,
        )
    except BlackHoleNotFoundError as e:
        app.state.blackhole_ok = False
        logger.warning("✗ BlackHole not found: %s", e)
        logger.warning("  The service will start but bots cannot join meetings.")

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

app = FastAPI(
    title="Callisto — AI Meeting Bot",
    description="Self-hosted AI agent for Google Meet. No third-party infra.",
    version="1.0.0",
    lifespan=lifespan,
)

# Allow requests from the browser (both local and any frontend)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

app.include_router(bot_router, tags=["Bot"])
app.include_router(ws_router, tags=["WebSocket"])

# Serve the standalone control panel UI
ui_dir = Path(__file__).parent / "ui"
if ui_dir.exists():
    app.mount("/ui", StaticFiles(directory=str(ui_dir), html=True), name="ui")


@app.get("/", include_in_schema=False)
async def root():
    """Redirect root to the control panel."""
    return FileResponse(str(ui_dir / "index.html"))


@app.get("/health", response_model=HealthResponse, tags=["System"])
async def health():
    """Check service health, BlackHole status, and active session count."""
    settings = get_settings()
    sm: SessionManager = app.state.session_manager
    return HealthResponse(
        status="ok",
        blackhole="found" if getattr(app.state, "blackhole_ok", False) else "not_found",
        active_sessions=sm.active_count,
        max_sessions=settings.max_concurrent_sessions,
    )
