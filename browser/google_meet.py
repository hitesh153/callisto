"""
Callisto — Google Meet Automation
Handles the full join/leave lifecycle for Google Meet using Playwright.
"""
from __future__ import annotations

import asyncio
import logging
import random
from typing import Optional

from playwright._impl._errors import TargetClosedError
from playwright.async_api import BrowserContext, Page, TimeoutError as PlaywrightTimeout

logger = logging.getLogger(__name__)

# Timeouts
JOIN_TIMEOUT_MS = 60_000      # max time to wait for the meeting room to load
LOBBY_TIMEOUT_MS = 20_000     # max time to wait for the pre-join lobby
POLL_INTERVAL_SEC = 5

DEBUG_SCREENSHOT_PATH = "/tmp/callisto_meet_debug.png"


class GoogleMeetError(RuntimeError):
    pass


class GoogleMeetDriver:
    def __init__(self, context: BrowserContext) -> None:
        self._context = context
        self._page: Optional[Page] = None

    @property
    def page(self) -> Optional[Page]:
        return self._page

    # ------------------------------------------------------------------
    # Join
    # ------------------------------------------------------------------

    async def join(self, url: str, bot_name: str) -> None:
        self._page = await self._context.new_page()
        page = self._page

        # Inject BEFORE navigation — override getUserMedia + WebRTC for maximum audio quality
        # Must run before Meet captures the audio stream, otherwise it's too late
        await page.add_init_script("""
            // === 1. Disable audio processing in getUserMedia constraints ===
            const origGetUserMedia = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
            navigator.mediaDevices.getUserMedia = async (constraints) => {
                if (constraints && constraints.audio) {
                    const audioConstraints = typeof constraints.audio === 'object' ? constraints.audio : {};
                    constraints.audio = {
                        ...audioConstraints,
                        // Standard WebRTC constraints
                        autoGainControl: false,
                        noiseSuppression: false,
                        echoCancellation: false,
                        // Legacy Chrome-specific constraints (still checked by APM)
                        googEchoCancellation: false,
                        googAutoGainControl: false,
                        googAutoGainControl2: false,
                        googNoiseSuppression: false,
                        googHighpassFilter: false,
                        googTypingNoiseDetection: false,
                    };
                }
                const stream = await origGetUserMedia(constraints);
                // Mark audio tracks as "music" content — W3C spec says this
                // defaults AGC, noise suppression, and echo cancellation to false
                stream.getAudioTracks().forEach(track => {
                    if ('contentHint' in track) {
                        track.contentHint = 'music';
                        console.log('[Callisto] Set audio track contentHint = music');
                    }
                });
                return stream;
            };

            // === 1b. Prevent Meet from re-enabling processing via applyConstraints ===
            const origApply = MediaStreamTrack.prototype.applyConstraints;
            MediaStreamTrack.prototype.applyConstraints = function(constraints) {
                if (this.kind === 'audio' && constraints) {
                    constraints.echoCancellation = false;
                    constraints.noiseSuppression = false;
                    constraints.autoGainControl = false;
                }
                return origApply.call(this, constraints);
            };

            // === 2. Force high Opus bitrate via RTCPeerConnection override ===
            // Chrome defaults to ~20kbps for speech Opus — we need 128kbps for clean TTS
            const OrigRTCPC = window.RTCPeerConnection;

            // Helper: modify SDP to set high Opus bitrate
            function boostOpusBitrate(sdp) {
                if (!sdp) return sdp;
                // Find Opus fmtp line and add maxaveragebitrate
                // Typical: a=fmtp:111 minptime=10;useinbandfec=1
                let matched = false;
                sdp = sdp.replace(
                    /a=fmtp:(\\d+) (.+)/g,
                    (match, pt, params) => {
                        if (params.includes('minptime')) {
                            matched = true;
                            // This is the Opus fmtp line
                            if (!params.includes('maxaveragebitrate')) {
                                params += ';maxaveragebitrate=128000';
                            }
                            if (!params.includes('stereo')) {
                                params += ';stereo=0;sprop-stereo=0';
                            }
                        }
                        return 'a=fmtp:' + pt + ' ' + params;
                    }
                );
                if (!matched) {
                    console.warn('[Callisto] WARNING: Opus fmtp line NOT found in SDP — bitrate boost FAILED. Audio will use Chrome default (~20kbps). SDP snippet:', sdp.substring(0, 500));
                }
                return sdp;
            }

            // Override createOffer to modify SDP
            const origCreateOffer = OrigRTCPC.prototype.createOffer;
            OrigRTCPC.prototype.createOffer = async function(...args) {
                const offer = await origCreateOffer.apply(this, args);
                if (offer && offer.sdp) {
                    offer.sdp = boostOpusBitrate(offer.sdp);
                    console.log('[Callisto] Boosted Opus bitrate in offer SDP');
                }
                return offer;
            };

            // Override createAnswer to modify SDP
            const origCreateAnswer = OrigRTCPC.prototype.createAnswer;
            OrigRTCPC.prototype.createAnswer = async function(...args) {
                const answer = await origCreateAnswer.apply(this, args);
                if (answer && answer.sdp) {
                    answer.sdp = boostOpusBitrate(answer.sdp);
                    console.log('[Callisto] Boosted Opus bitrate in answer SDP');
                }
                return answer;
            };

            // Override setLocalDescription to ensure our SDP mods stick
            const origSetLocal = OrigRTCPC.prototype.setLocalDescription;
            OrigRTCPC.prototype.setLocalDescription = async function(desc, ...args) {
                if (desc && desc.sdp) {
                    desc = new RTCSessionDescription({
                        type: desc.type,
                        sdp: boostOpusBitrate(desc.sdp),
                    });
                }
                return origSetLocal.call(this, desc, ...args);
            };

            // Override addTrack to set maxBitrate on audio senders
            const origAddTrack = OrigRTCPC.prototype.addTrack;
            OrigRTCPC.prototype.addTrack = function(track, ...streams) {
                // Ensure contentHint stays set when track is added to peer connection
                if (track.kind === 'audio' && 'contentHint' in track) {
                    track.contentHint = 'music';
                }
                const sender = origAddTrack.call(this, track, ...streams);
                if (track.kind === 'audio') {
                    // Retry setting params (needs a moment after addTrack)
                    const setSenderBitrate = async () => {
                        for (let attempt = 0; attempt < 5; attempt++) {
                            await new Promise(r => setTimeout(r, 1000));
                            try {
                                const params = sender.getParameters();
                                if (!params.encodings || params.encodings.length === 0) {
                                    params.encodings = [{}];
                                }
                                params.encodings[0].maxBitrate = 128000;
                                await sender.setParameters(params);
                                console.log('[Callisto] Audio sender maxBitrate set to 128kbps');
                                return;
                            } catch (e) {
                                console.log('[Callisto] Retry setting audio bitrate (attempt ' + (attempt+1) + '/5):', e.message);
                            }
                        }
                        console.error('[Callisto] FAILED to set audio sender maxBitrate after 5 attempts — output audio will use Chrome default bitrate');
                    };
                    setSenderBitrate();
                }
                return sender;
            };

            console.log('[Callisto] Audio quality overrides installed (getUserMedia + contentHint=music + applyConstraints guard + WebRTC Opus bitrate)');
        """)
        logger.info("Injected audio + WebRTC quality overrides (pre-navigation)")

        logger.info("Navigating to Meet: %s", url)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=JOIN_TIMEOUT_MS)
        except Exception as e:
            await self._debug_screenshot(page, "after_goto")
            raise GoogleMeetError(f"Failed to load Meet URL: {e}")

        # Give JS time to render
        await asyncio.sleep(3)

        # Check if we got redirected to Google sign-in
        current_url = page.url
        logger.info("Current URL after navigation: %s", current_url)
        if "accounts.google.com" in current_url:
            await self._debug_screenshot(page, "signin_redirect")
            raise GoogleMeetError(
                "Redirected to Google sign-in. "
                "Open Chrome manually at chrome_profile/, sign into a Google account, then retry."
            )

        # Wait for the lobby to appear (any of several known selectors)
        lobby_ready = await self._wait_for_lobby(page)
        if not lobby_ready:
            await self._debug_screenshot(page, "no_lobby")
            logger.warning("Lobby not detected — debug screenshot saved to %s", DEBUG_SCREENSHOT_PATH)

        # Check for rejection screen ("You can't join this video call")
        await self._check_rejection(page)

        await self._set_display_name(page, bot_name)
        await self._configure_av(page)
        await self._click_join(page)
        # Give Meet time to transition out of the lobby
        await asyncio.sleep(4)
        await self._wait_for_room(page)

        logger.info("Bot '%s' successfully joined the meeting", bot_name)

    async def _check_rejection(self, page: Page) -> None:
        """Raise a clean error if Meet is showing a rejection/blocked screen."""
        try:
            rejection_selectors = [
                "text=You can't join this video call",
                "text=can't join",
                "text=not allowed to join",
            ]
            for sel in rejection_selectors:
                el = page.locator(sel)
                if await el.is_visible(timeout=1500):
                    await self._debug_screenshot(page, "rejected")
                    raise GoogleMeetError(
                        "Meet rejected the bot: 'You can't join this video call'. "
                        "The meeting may require host admission — have the host admit the bot from the People panel, "
                        "or use a meeting link where the bot's account (hgoyal@ruh.ai) is the host."
                    )
        except GoogleMeetError:
            raise
        except Exception:
            pass

    async def _wait_for_lobby(self, page: Page) -> bool:
        """
        Wait for any known lobby element to appear.
        Returns True if lobby was detected, False if timed out.
        Uses text-based selectors (resilient to Meet UI changes).
        """
        selectors = [
            "text=Join now",
            "text=Ask to join",
            "text=Ready to join",
            "text=Switch here",
            "input[placeholder*='name' i]",
        ]
        for sel in selectors:
            try:
                await page.wait_for_selector(sel, timeout=8000)
                logger.info("Lobby detected via: %s", sel)
                return True
            except (PlaywrightTimeout, TargetClosedError):
                continue
        return False

    async def _set_display_name(self, page: Page, name: str) -> None:
        name_selectors = [
            "input[placeholder*='name' i]",
            "input[aria-label*='name' i]",
            "input[jsname='YPqjbf']",
            "[data-initial-value] input",
            "input[autocomplete='given-name']",
            "input[autocomplete='name']",
        ]
        for selector in name_selectors:
            try:
                el = await page.wait_for_selector(selector, timeout=3000)
                if el:
                    await el.click(click_count=3)
                    await self._human_delay(50, 120)
                    await el.type(name, delay=random.randint(40, 90))
                    logger.info("Display name set to '%s'", name)
                    return
            except PlaywrightTimeout:
                continue
        logger.info("No name field found — Meet may use Google account name")

    async def _configure_av(self, page: Page) -> None:
        await self._human_delay()

        # Turn off camera
        camera_selectors = [
            "[data-is-muted='false'][aria-label*='camera' i]",
            "[jsname='R3Eqxd']",
            "button[aria-label*='Turn off camera' i]",
            "button[aria-label*='camera' i][data-is-muted='false']",
        ]
        for sel in camera_selectors:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    await self._human_delay()
                    logger.info("Camera disabled")
                    break
            except Exception:
                continue

        # Ensure mic is ON
        mic_selectors = [
            "button[aria-label*='Turn on microphone' i]",
            "[jsname='BOHaEe'][data-is-muted='true']",
        ]
        for sel in mic_selectors:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    await self._human_delay()
                    logger.info("Microphone enabled")
                    break
            except Exception:
                continue

    async def _click_join(self, page: Page) -> None:
        join_selectors = [
            # Text-based first — most reliable across Meet UI updates
            "button:has-text('Join now')",
            "button:has-text('Ask to join')",
            "button:has-text('Switch here')",
            "button:has-text('Join')",
            # Attribute-based fallbacks
            "button[jsname='Qx7uuf']",
            "button[jsname='CQylAd']",
            "button[aria-label='Join now']",
            "button[aria-label='Ask to join']",
            "button[aria-label='Switch here']",
        ]
        for sel in join_selectors:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=3000):
                    await self._human_delay(100, 300)
                    await btn.click()
                    logger.info("Clicked join button (%s)", sel)
                    return
            except Exception:
                continue

        # Take screenshot so we can see what's on screen
        await self._debug_screenshot(page, "no_join_button")
        raise GoogleMeetError(
            "Could not find Join button — debug screenshot saved to "
            + DEBUG_SCREENSHOT_PATH
        )

    async def _wait_for_room(self, page: Page) -> None:
        # The leave button only appears when actually inside the call room
        room_selectors = [
            "button[aria-label='Leave call']",
            "button[aria-label*='Leave call']",
            "button[jsname='x8esHd']",   # leave call icon button
        ]
        for sel in room_selectors:
            try:
                await page.wait_for_selector(sel, timeout=JOIN_TIMEOUT_MS)
                logger.info("Meeting room confirmed via: %s", sel)
                return
            except TargetClosedError:
                raise GoogleMeetError(
                    "Browser page closed during join — Meet may require sign-in"
                )
            except PlaywrightTimeout:
                continue

        # Fallback: if lobby join button is gone, we're probably in
        try:
            await page.wait_for_selector(
                "button[jsname='CQylAd']:not(:visible), button[jsname='Qx7uuf']:not(:visible)",
                timeout=10_000,
            )
            logger.info("Lobby disappeared — assuming in meeting")
            return
        except Exception:
            pass

        logger.warning("Could not confirm room entry — proceeding anyway")
        await asyncio.sleep(5)

    # ------------------------------------------------------------------
    # Leave
    # ------------------------------------------------------------------

    async def leave(self) -> None:
        if not self._page:
            return

        page = self._page
        logger.info("Leaving meeting...")

        leave_selectors = [
            "button[jsname='CQylAd'][aria-label*='Leave']",
            "button[aria-label*='Leave call' i]",
            "button:has-text('Leave call')",
        ]
        for sel in leave_selectors:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    await asyncio.sleep(1)
                    break
            except Exception:
                continue

        try:
            await page.close()
        except Exception:
            pass

        self._page = None
        logger.info("Left the meeting")

    # ------------------------------------------------------------------
    # Meeting state polling
    # ------------------------------------------------------------------

    async def get_participant_count(self) -> int:
        if not self._page:
            return 0
        try:
            tiles = await self._page.query_selector_all("[data-participant-id]")
            return max(0, len(tiles) - 1)
        except Exception:
            return 0

    async def detect_meeting_ended(self) -> bool:
        if not self._page:
            return True
        try:
            current_url = self._page.url
            if "meet.google.com/lookup" in current_url or current_url == "https://meet.google.com/":
                return True

            end_selectors = [
                "h1:has-text('meeting has ended')",
                "h1:has-text('left the call')",
                "[jsname='r4nke'] h1",
                "text=You've been removed",
                "text=This call has ended",
            ]
            for sel in end_selectors:
                el = self._page.locator(sel)
                if await el.is_visible(timeout=500):
                    logger.info("Meeting end detected via: %s", sel)
                    return True
        except Exception:
            return True
        return False

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    async def _debug_screenshot(page: Page, label: str = "") -> None:
        try:
            path = DEBUG_SCREENSHOT_PATH.replace(".png", f"_{label}.png") if label else DEBUG_SCREENSHOT_PATH
            await page.screenshot(path=path, full_page=False)
            logger.info("Debug screenshot → %s", path)
        except Exception as e:
            logger.warning("Could not take debug screenshot: %s", e)

    @staticmethod
    async def _human_delay(min_ms: int = 80, max_ms: int = 250) -> None:
        await asyncio.sleep(random.randint(min_ms, max_ms) / 1000)
