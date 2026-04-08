"""
Callisto — Playwright Driver
Launches a real Chrome instance with a persistent profile and stealth patches
to avoid bot detection on Google Meet.
"""
from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from playwright.async_api import (
    Browser,
    BrowserContext,
    Playwright,
    async_playwright,
)
from playwright_stealth import Stealth

logger = logging.getLogger(__name__)

# Chrome flags that suppress automation fingerprints and auto-grant permissions
CHROME_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--profile-directory=Profile 1",
    "--no-first-run",
    "--no-default-browser-check",
    "--no-sandbox",
    "--disable-infobars",
    "--disable-notifications",
    "--autoplay-policy=no-user-gesture-required",
    # Auto-grant mic + camera so Meet doesn't show a permission dialog
    "--use-fake-ui-for-media-stream",
    # Disable hardware-accelerated video encoding (stability on headless infra)
    "--disable-accelerated-video-encode",
    # Disable WebRTC audio processing — prevents Chrome from treating TTS as noise
    "--disable-features=WebRtcHideLocalIpsWithMdns,AudioServiceAudioProcessing",
    # Disable all WebRTC audio processing (AGC, AEC, NS) at the engine level
    "--disable-webrtc-apm-in-audio-service",
    "--agc-startup-min-volume=0",
    # Disable hardware-level noise suppression globally
    "--enable-blink-features=DisableHardwareNoiseSuppression",
]


async def launch_browser(
    playwright: Playwright,
    chrome_path: str,
    profile_dir: str,
) -> BrowserContext:
    """
    Launch Chrome with a persistent profile and stealth patches.

    We use launch_persistent_context so that cookies, sessions, and local
    storage survive across bot restarts — this is important for Google Meet
    to not treat the bot as a brand-new fingerprint every time.
    """
    profile_path = Path(profile_dir).resolve()
    profile_path.mkdir(parents=True, exist_ok=True)

    logger.info("Launching Chrome from: %s", chrome_path)
    logger.info("Using profile:         %s", profile_path)

    context: BrowserContext = await playwright.chromium.launch_persistent_context(
        user_data_dir=str(profile_path),
        executable_path=chrome_path,
        headless=False,          # Must be non-headless for Google Meet WebRTC
        args=CHROME_ARGS,
        ignore_default_args=["--enable-automation"],
        permissions=["microphone", "camera", "notifications"],
        ignore_https_errors=True,
        viewport={"width": 1280, "height": 720},
    )

    # Apply stealth patches to all pages in this context
    await Stealth().apply_stealth_async(context)

    # Bring Chrome to the foreground so it's visible
    subprocess.run(["osascript", "-e", 'tell application "Google Chrome" to activate'], timeout=3)

    logger.info("Browser launched successfully")
    return context


async def close_browser(context: BrowserContext) -> None:
    """Gracefully close the browser context."""
    try:
        await context.close()
        logger.info("Browser closed")
    except Exception as e:
        logger.warning("Error closing browser: %s", e)


# ---------------------------------------------------------------------------
# System audio device switching (macOS only)
# ---------------------------------------------------------------------------

def get_current_audio_output() -> str:
    """Return the current system default audio output device name."""
    try:
        result = subprocess.run(
            ["/opt/homebrew/bin/SwitchAudioSource", "-c", "-t", "output"],
            capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip()
    except Exception:
        return ""


def get_current_audio_input() -> str:
    """Return the current system default audio input device name."""
    try:
        result = subprocess.run(
            ["/opt/homebrew/bin/SwitchAudioSource", "-c", "-t", "input"],
            capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip()
    except Exception:
        return ""


def set_audio_output(device_name: str) -> None:
    """Set the system default audio output device (requires switchaudio-osx)."""
    try:
        subprocess.run(
            ["/opt/homebrew/bin/SwitchAudioSource", "-s", device_name, "-t", "output"],
            check=True, timeout=5,
        )
        logger.info("System audio output → %s", device_name)
    except Exception as e:
        logger.error("Failed to switch audio output: %s", e)


def set_audio_input(device_name: str) -> None:
    """Set the system default audio input device."""
    try:
        subprocess.run(
            ["/opt/homebrew/bin/SwitchAudioSource", "-s", device_name, "-t", "input"],
            check=True, timeout=5,
        )
        logger.info("System audio input → %s", device_name)
    except Exception as e:
        logger.error("Failed to switch audio input: %s", e)
