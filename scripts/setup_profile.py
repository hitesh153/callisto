"""
One-time setup: Launch Chrome via Playwright (same way the bot does)
and navigate to Google sign-in. Sign in manually, then press Enter
in this terminal to save the profile and exit.
"""
import asyncio
from pathlib import Path
from playwright.async_api import async_playwright
from playwright_stealth import Stealth

import platform
CHROME_PATH = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if platform.system() == "Darwin"
    else "/usr/bin/google-chrome"
)
PROFILE_DIR = str(Path(__file__).resolve().parent.parent / "chrome_profile")

CHROME_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--profile-directory=Profile 1",
    "--no-first-run",
    "--no-default-browser-check",
    "--no-sandbox",
    "--disable-infobars",
    "--disable-notifications",
    "--use-fake-ui-for-media-stream",
]


async def main():
    Path(PROFILE_DIR).mkdir(parents=True, exist_ok=True)
    print(f"Profile dir: {PROFILE_DIR}")

    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            user_data_dir=PROFILE_DIR,
            executable_path=CHROME_PATH,
            headless=False,
            args=CHROME_ARGS,
            ignore_default_args=["--enable-automation"],
            permissions=["microphone", "camera", "notifications"],
            ignore_https_errors=True,
            viewport={"width": 1280, "height": 720},
        )
        await Stealth().apply_stealth_async(context)

        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto("https://accounts.google.com", wait_until="domcontentloaded")

        print("\n" + "=" * 50)
        print("  Sign into your Google account in the Chrome window.")
        print("  When done, come back here and press ENTER to save.")
        print("=" * 50 + "\n")

        await asyncio.get_event_loop().run_in_executor(None, input)

        await context.close()
        print("Profile saved. You can now run the bot.")


asyncio.run(main())
