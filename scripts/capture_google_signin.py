"""
Save a Google sign-in for the Callisto bot account.

Opens a plain Chrome window (fresh profile, no automation) at the Google
sign-in page. Sign in to the bot's Google account yourself. The script watches
for the sign-in cookies, waits until Google Meet's home page has loaded, then
writes the Google cookies as Playwright storage_state JSON to OUTPUT (mode 600)
and closes the window. It never types into the page.

Upload OUTPUT to the Callisto service as the secret file
`google-auth-state.json` (Render: Environment > Secret Files), which Callisto
reads from /etc/secrets/google-auth-state.json.

The file is a credential for that Google account: do not commit it, paste it
into chat, or share it. Use a spare account, not a personal one.

Usage:
    python scripts/capture_google_signin.py ~/.config/converscient-deploy/google-auth-state.json
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import time

from playwright.async_api import async_playwright

CHROME = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if platform.system() == "Darwin"
    else "/usr/bin/google-chrome"
)
SIGNIN_URL = "https://accounts.google.com/ServiceLogin?continue=https://meet.google.com/"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


SIGNED_IN = {"SID", "__Secure-1PSID"}


async def google_cookies(pw, port: int) -> tuple[list[dict], str]:
    browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
    try:
        ctx = browser.contexts[0]
        state = await ctx.storage_state()
        url = ctx.pages[0].url if ctx.pages else ""
    finally:
        await browser.close()  # detaches; Chrome keeps running
    return [c for c in state.get("cookies", []) if "google" in c.get("domain", "")], url


async def wait_and_export(port: int, output: str, chrome: subprocess.Popen, timeout: int) -> int:
    deadline = time.monotonic() + timeout
    async with async_playwright() as pw:
        while time.monotonic() < deadline:
            if chrome.poll() is not None:
                print("Chrome was closed before the sign-in finished. Nothing saved.")
                return 1
            await asyncio.sleep(3)
            try:
                cookies, url = await google_cookies(pw, port)
            except Exception:
                continue
            if SIGNED_IN & {c["name"] for c in cookies} and url.startswith("https://meet.google.com"):
                await asyncio.sleep(3)  # let the last cookies land
                cookies, _ = await google_cookies(pw, port)
                os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
                fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"cookies": cookies, "origins": []}, f)
                os.chmod(output, 0o600)
                print(f"Saved {len(cookies)} Google cookies to {output} (mode 600).")
                return 0
    print("Timed out waiting for the sign-in. Nothing saved.")
    return 1


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    output = os.path.expanduser(sys.argv[1])
    profile = tempfile.mkdtemp(prefix="callisto-signin-")
    port = free_port()
    chrome = subprocess.Popen(
        [CHROME, f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
         "--no-first-run", "--no-default-browser-check", SIGNIN_URL],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    print("A Chrome window is open: sign in to the bot's Google account there (10 minutes).")
    try:
        return asyncio.run(wait_and_export(port, output, chrome, timeout=600))
    finally:
        chrome.terminate()
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
