"""
Browser audio routing selftest (Chrome <-> PulseAudio). Run inside the container:

    docker exec <ctr> python scripts/browser_audio_selftest.py

Opens the stub meeting page through the same `launch_browser` the bot uses
(served by a throwaway local HTTP server), then checks:

  1. Chrome's output reaches callisto_input: the page plays speech and
     callisto_input.monitor shows energy.
  2. Chrome's mic is callisto_mic: a tone written to callisto_output shows up
     in the page's getUserMedia level meter (window.__callistoMicRms).

Exit code 0 on success.
"""
from __future__ import annotations

import asyncio
import functools
import http.server
import math
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright  # noqa: E402

from browser.playwright_driver import close_browser, launch_browser, make_guest_profile_dir, remove_profile_dir  # noqa: E402
from config import get_settings  # noqa: E402
from pipeline.relay_session import route_browser_audio  # noqa: E402
from scripts.relay_selftest import record_rms  # noqa: E402

RATE = 48000


def serve_stub() -> tuple[http.server.ThreadingHTTPServer, int]:
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / "ui" / "stub"))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def tone_bytes(seconds: float) -> bytes:
    n = int(RATE * seconds)
    return b"".join(int(8000 * math.sin(2 * math.pi * 440 * i / RATE)).to_bytes(2, "little", signed=True) for i in range(n))


async def main() -> int:
    s = get_settings()
    route_browser_audio(s.pulse_meeting_sink, s.pulse_bot_source)
    srv, port = serve_stub()
    profile = make_guest_profile_dir()
    ok = True
    async with async_playwright() as pw:
        ctx = await launch_browser(pw, s.chrome_executable_path, profile)
        try:
            page = await ctx.new_page()
            page.on("console", lambda m: print("[page]", m.text))
            await page.goto(f"http://127.0.0.1:{port}/meet.html?wait=0", wait_until="domcontentloaded")
            await page.fill("input[placeholder*='name' i]", "Selftest")
            await page.click("button:has-text('Ask to join')")
            await page.wait_for_selector("button[aria-label='Leave call']", timeout=15000)
            await asyncio.sleep(2)

            out = await asyncio.to_thread(record_rms, f"{s.pulse_meeting_sink}.monitor", 3.0)
            print(f"[1] Chrome output -> {s.pulse_meeting_sink}.monitor max RMS {out:.0f}")
            ok &= out > 300

            await page.evaluate("document.getElementById('speech').pause()")
            pacat = subprocess.Popen(["pacat", "--playback", f"--device={s.pulse_bot_sink}", "--format=s16le",
                                      f"--rate={RATE}", "--channels=1", "--raw"], stdin=subprocess.PIPE)
            pacat.stdin.write(tone_bytes(4.0))
            pacat.stdin.flush()
            peak = 0.0
            for _ in range(30):
                await asyncio.sleep(0.1)
                peak = max(peak, await page.evaluate("window.__callistoMicRms"))
            pacat.stdin.close()
            pacat.wait(timeout=10)
            print(f"[2] {s.pulse_bot_sink} -> Chrome mic (getUserMedia) peak RMS {peak:.4f}")
            ok &= peak > 0.01
        finally:
            await close_browser(ctx)
            remove_profile_dir(profile)
            srv.shutdown()
    print("BROWSER AUDIO SELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
