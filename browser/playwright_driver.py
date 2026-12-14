"""
Callisto — Playwright Driver
Launches a real Chrome instance with a persistent profile.
Platform-aware: supports macOS (SwitchAudioSource) and Linux (pactl).
"""
from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

from playwright.async_api import (
    Browser,
    BrowserContext,
    Playwright,
    async_playwright,
)

logger = logging.getLogger(__name__)

IS_MAC = platform.system() == "Darwin"
IS_LINUX = platform.system() == "Linux"

# Chrome flags that suppress automation fingerprints and auto-grant permissions
CHROME_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--profile-directory=Default",
    "--no-first-run",
    "--no-default-browser-check",
    "--no-sandbox",
    "--disable-infobars",
    "--disable-notifications",
    "--autoplay-policy=no-user-gesture-required",
    # Auto-grant mic + camera so Meet doesn't show a permission dialog. Real
    # devices are still used (PulseAudio callisto_mic on Linux); only the
    # permission prompt is faked.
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

# Linux VMs have no GPU — add flags to prevent GPU process crashes
if IS_LINUX:
    CHROME_ARGS.extend([
        "--disable-gpu",
        "--disable-software-rasterizer",
        "--disable-dev-shm-usage",
    ])


def make_guest_profile_dir() -> str:
    """A fresh, empty profile for one guest session (removed by the caller)."""
    return tempfile.mkdtemp(prefix="callisto-guest-")


def remove_profile_dir(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


async def launch_browser(
    playwright: Playwright,
    chrome_path: str,
    profile_dir: str,
) -> BrowserContext:
    """
    Launch Chrome with a persistent profile.

    We use launch_persistent_context so that cookies, sessions, and local
    storage survive across bot restarts — this is important for Google Meet
    to not treat the bot as a brand-new fingerprint every time.
    """
    profile_path = Path(profile_dir).resolve()
    profile_path.mkdir(parents=True, exist_ok=True)

    logger.info("Launching Chrome from: %s", chrome_path)
    logger.info("Using profile:         %s", profile_path)

    # On Linux without a display, run under Xvfb (virtual framebuffer)
    headless_mode = False
    if IS_LINUX and not os.environ.get("DISPLAY"):
        logger.warning("No DISPLAY set — Chrome needs Xvfb on Linux. Set DISPLAY=:99")

    context: BrowserContext = await playwright.chromium.launch_persistent_context(
        user_data_dir=str(profile_path),
        executable_path=chrome_path,
        headless=headless_mode,   # Must be non-headless for Google Meet WebRTC
        args=CHROME_ARGS,
        ignore_default_args=["--enable-automation"],
        permissions=["microphone", "camera", "notifications"],
        ignore_https_errors=True,
        viewport={"width": 1280, "height": 720},
    )

    # No playwright-stealth: Google Meet refuses guests whose page carries its
    # patches ("You can't join this video call", Dec 2026). The
    # AutomationControlled flag above is enough to hide navigator.webdriver.

    # Bring Chrome to the foreground (macOS only — not needed on Linux/headless)
    if IS_MAC:
        try:
            subprocess.run(
                ["osascript", "-e", 'tell application "Google Chrome" to activate'],
                timeout=3,
            )
        except Exception:
            pass

    logger.info("Browser launched successfully")
    return context


def load_google_cookies(path: str) -> list[dict]:
    """Cookies from a Playwright storage_state file, or [] when there is no
    usable file. Never logs cookie values."""
    import json

    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        cookies = [c for c in state.get("cookies", []) if "google" in c.get("domain", "")]
    except Exception as e:
        logger.warning("Google sign-in file %s is unreadable (%s); joining as a guest", path, type(e).__name__)
        return []
    return cookies


async def close_browser(context: BrowserContext) -> None:
    """Gracefully close the browser context."""
    try:
        await context.close()
        logger.info("Browser closed")
    except Exception as e:
        logger.warning("Error closing browser: %s", e)


# ---------------------------------------------------------------------------
# System audio device switching (platform-aware)
# ---------------------------------------------------------------------------

def _find_switchaudio() -> str:
    """Locate SwitchAudioSource on macOS."""
    for path in ["/opt/homebrew/bin/SwitchAudioSource", "/usr/local/bin/SwitchAudioSource"]:
        if os.path.exists(path):
            return path
    found = shutil.which("SwitchAudioSource")
    return found or "SwitchAudioSource"


def get_current_audio_output() -> str:
    """Return the current system default audio output device name."""
    try:
        if IS_MAC:
            result = subprocess.run(
                [_find_switchaudio(), "-c", "-t", "output"],
                capture_output=True, text=True, timeout=5,
            )
            return result.stdout.strip()
        elif IS_LINUX:
            result = subprocess.run(
                ["pactl", "get-default-sink"],
                capture_output=True, text=True, timeout=5,
            )
            return result.stdout.strip()
    except Exception:
        pass
    return ""


def get_current_audio_input() -> str:
    """Return the current system default audio input device name."""
    try:
        if IS_MAC:
            result = subprocess.run(
                [_find_switchaudio(), "-c", "-t", "input"],
                capture_output=True, text=True, timeout=5,
            )
            return result.stdout.strip()
        elif IS_LINUX:
            result = subprocess.run(
                ["pactl", "get-default-source"],
                capture_output=True, text=True, timeout=5,
            )
            return result.stdout.strip()
    except Exception:
        pass
    return ""


def set_audio_output(device_name: str) -> None:
    """Set the system default audio output device."""
    try:
        if IS_MAC:
            subprocess.run(
                [_find_switchaudio(), "-s", device_name, "-t", "output"],
                check=True, timeout=5,
            )
        elif IS_LINUX:
            subprocess.run(
                ["pactl", "set-default-sink", device_name],
                check=True, timeout=5,
            )
        logger.info("System audio output → %s", device_name)
    except Exception as e:
        logger.error("Failed to switch audio output: %s", e)


def set_audio_input(device_name: str) -> None:
    """Set the system default audio input device."""
    try:
        if IS_MAC:
            subprocess.run(
                [_find_switchaudio(), "-s", device_name, "-t", "input"],
                check=True, timeout=5,
            )
        elif IS_LINUX:
            subprocess.run(
                ["pactl", "set-default-source", device_name],
                check=True, timeout=5,
            )
        logger.info("System audio input → %s", device_name)
    except Exception as e:
        logger.error("Failed to switch audio input: %s", e)
