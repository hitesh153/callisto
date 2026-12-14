"""
Callisto — relay-mode session run loop.

Same lifecycle as `bot_pipeline.run_bot_session` up to and including the
browser launch, default sink/source switching and the Meet join; the Pipecat
pipeline is replaced by `LiveKitRelay`.

    joining -> (waiting_admission) -> in_meeting -> leaving -> ended
                                   \\-> error (sign-in wall, denied, timeout, LiveKit failure)
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from browser.google_meet import GoogleMeetDriver, GoogleMeetError
from browser.playwright_driver import (
    close_browser,
    launch_browser,
    load_google_cookies,
    make_guest_profile_dir,
    remove_profile_dir,
)
from config import get_settings
from meet_url import meet_code
from pipeline.livekit_relay import LiveKitRelay

if TYPE_CHECKING:
    from session_manager import BotSession

logger = logging.getLogger(__name__)

WATCHDOG_INTERVAL_SEC = 2


class AudioRoutingError(RuntimeError):
    pass


def _pactl(*args: str) -> str:
    r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5)
    if r.returncode != 0:
        raise AudioRoutingError(f"pactl {' '.join(args)} failed: {r.stderr.strip()[:200]}")
    return r.stdout.strip()


def route_browser_audio(sink: str, source: str) -> None:
    """Point Chrome's default output at the meeting sink and its default input
    at the bot mic, then read both back (a silent mismatch would relay nothing)."""
    _pactl("set-default-sink", sink)
    _pactl("set-default-source", source)
    got_sink, got_source = _pactl("get-default-sink"), _pactl("get-default-source")
    if got_sink != sink or got_source != source:
        raise AudioRoutingError(f"PulseAudio defaults are {got_sink}/{got_source}, expected {sink}/{source}")


def stub_url_for(meeting_url: str, port: int) -> str:
    return f"http://127.0.0.1:{port}/stub/meet.html?code={meet_code(meeting_url)}"


async def run_relay_session(session: "BotSession") -> None:
    settings = get_settings()
    relay: Optional[LiveKitRelay] = None
    context = None
    meet: Optional[GoogleMeetDriver] = None
    profile_dir: Optional[str] = None
    end_reason = "left"

    try:
        session.update_status("joining")
        route_browser_audio(settings.pulse_meeting_sink, settings.pulse_bot_source)

        # 1. LiveKit first: a bad token fails fast, before a browser is started.
        relay = LiveKitRelay(
            session.livekit_url or settings.livekit_url,
            session.livekit_token or "",
            sample_rate=settings.relay_sample_rate,
            capture_device=f"{settings.pulse_meeting_sink}.monitor",
            playback_device=settings.pulse_bot_sink,
            track_name=settings.relay_track_name,
            on_meeting_audio=session.mark_audio,
            on_agent_audio=session.mark_audio,
        )
        try:
            await relay.start()
        except Exception as e:
            raise RuntimeError(f"Could not connect to the LiveKit room: {e}") from e

        # 2. Browser + Meet join (guest: a fresh temporary profile).
        from playwright.async_api import async_playwright

        profile_dir = make_guest_profile_dir() if session.guest else settings.chrome_profile_dir
        async with async_playwright() as pw:
            try:
                context = await launch_browser(pw, settings.chrome_executable_path, profile_dir)
                # A saved Google sign-in turns the guest into a signed-in bot
                # account (fresh profile each session, cookies added).
                signed_in = False
                if session.guest:
                    cookies = load_google_cookies(settings.google_auth_state_file)
                    if cookies:
                        await context.add_cookies(cookies)
                        signed_in = True
                        logger.info("Session %s joins signed in (%d Google cookies)", session.session_id, len(cookies))
                meet = GoogleMeetDriver(context)
                navigate_url = stub_url_for(session.meeting_url, settings.fastapi_port) if settings.stub_meet else None
                try:
                    await meet.join(
                        session.meeting_url,
                        session.persona_name,
                        guest=session.guest and not signed_in,
                        admission_timeout_sec=settings.guest_admission_timeout_sec,
                        on_waiting=lambda: session.update_status("waiting_admission"),
                        navigate_url=navigate_url,
                    )
                except GoogleMeetError as e:
                    await session.set_error(str(e))
                    return

                await session.attach_meet_driver(meet)
                session.joined_at = datetime.now(timezone.utc)
                session.mark_audio()
                session.update_status("in_meeting")
                logger.info("Session %s is in the meeting; relaying audio", session.session_id)

                # 3. Watchdog: meeting end, platform closed the room, silence, hard cap.
                loop = asyncio.get_running_loop()
                started = loop.time()
                while not session.stop_event.is_set():
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(session.stop_event.wait(), timeout=WATCHDOG_INTERVAL_SEC)
                    if session.stop_event.is_set():
                        break
                    if await meet.detect_meeting_ended():
                        end_reason = "meeting ended"
                        break
                    if relay.disconnected.is_set():
                        end_reason = "LiveKit room closed"
                        break
                    session.participant_count = await meet.get_participant_count()
                    now = loop.time()
                    if session.last_audio_at is not None and now - session.last_audio_at > settings.silence_timeout_sec:
                        end_reason = "silence timeout"
                        break
                    if now - started > settings.max_session_sec:
                        end_reason = "max session duration"
                        break
                logger.info("Session %s leaving: %s", session.session_id, end_reason)
                session.update_status("leaving")
            finally:
                # inside `async with`: Playwright is still running here
                await session.clear_meet_driver()
                if meet is not None:
                    with contextlib.suppress(Exception):
                        await meet.leave()
                if context is not None:
                    with contextlib.suppress(Exception):
                        await close_browser(context)

    except Exception as e:
        logger.exception("Relay session %s failed: %s", session.session_id, e)
        await session.set_error(str(e))
    finally:
        if relay is not None:
            with contextlib.suppress(Exception):
                await relay.stop()
        if profile_dir and session.guest:
            remove_profile_dir(profile_dir)
        session.update_status("ended")  # no-op after an error
        await session.flush_callbacks()
