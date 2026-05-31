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

CAPTION_OBSERVER_SCRIPT = r"""
(() => {
    if (window.__callistoCaptions?.installed) {
        return true;
    }

    const state = {
        installed: true,
        queue: [],
        seen: new Map(),
    };

    function clean(value) {
        return String(value || '').replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim();
    }

    function visible(element) {
        if (!element || !(element instanceof HTMLElement)) return false;
        const style = window.getComputedStyle(element);
        if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
            return false;
        }
        const rect = element.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
    }

    function looksLikeControlText(text) {
        const lowered = text.toLowerCase();
        return [
            'captions',
            'turn on captions',
            'turn off captions',
            'show captions',
            'hide captions',
            'more options',
            'leave call',
            'microphone',
            'camera',
            'present now',
        ].some((phrase) => lowered === phrase || lowered.includes(phrase));
    }

    function validSpeaker(speaker) {
        const value = clean(speaker).replace(/:$/, '');
        if (!value || value.length > 80) return false;
        if (looksLikeControlText(value)) return false;
        return value.split(/\s+/).length <= 8;
    }

    function validText(text) {
        const value = clean(text);
        if (value.length < 3 || value.length > 500) return false;
        return !looksLikeControlText(value);
    }

    function parseRawText(rawText) {
        const raw = String(rawText || '').replace(/\u00a0/g, ' ').trim();
        if (!raw) return null;

        const lines = raw.split(/\n+/).map(clean).filter(Boolean);
        if (lines.length >= 2) {
            return {
                speaker: lines[0].replace(/:$/, ''),
                text: clean(lines.slice(1).join(' ')),
            };
        }

        const colonMatch = clean(raw).match(/^([^:]{1,80}):\s+(.{3,})$/);
        if (colonMatch) {
            return {
                speaker: colonMatch[1].replace(/:$/, ''),
                text: clean(colonMatch[2]),
            };
        }

        return null;
    }

    function parseStructuredElement(element) {
        const childTexts = Array.from(element.children || [])
            .filter(visible)
            .map((child) => clean(child.innerText || child.textContent))
            .filter(Boolean);

        const unique = [];
        for (const text of childTexts) {
            if (!unique.includes(text)) {
                unique.push(text);
            }
        }

        if (unique.length >= 2) {
            return {
                speaker: unique[0].replace(/:$/, ''),
                text: clean(unique.slice(1).join(' ')),
            };
        }

        return parseRawText(element.innerText || element.textContent);
    }

    function remember(candidate) {
        if (!candidate) return;
        const speaker = clean(candidate.speaker).replace(/:$/, '');
        const text = clean(candidate.text);
        if (!validSpeaker(speaker) || !validText(text)) return;

        const now = Date.now();
        const key = `${speaker}|${text}`.toLowerCase();
        const seenAt = state.seen.get(key);
        if (seenAt && now - seenAt < 15000) return;

        state.seen.set(key, now);
        for (const [oldKey, oldAt] of state.seen.entries()) {
            if (now - oldAt > 30000) {
                state.seen.delete(oldKey);
            }
        }

        state.queue.push({
            speaker,
            text,
            timestamp: new Date().toISOString(),
        });
        console.debug('[Callisto Captions]', speaker, text);
    }

    function candidateElements() {
        const elements = new Set();
        const liveRoots = Array.from(
            document.querySelectorAll('[aria-live], [role="status"], [role="log"]')
        ).filter(visible);

        for (const root of liveRoots) {
            elements.add(root);
            root.querySelectorAll('div, span').forEach((element) => elements.add(element));
        }

        document.querySelectorAll('div').forEach((element) => {
            if (!visible(element)) return;
            const rect = element.getBoundingClientRect();
            const text = clean(element.innerText || element.textContent);
            if (
                rect.top < window.innerHeight * 0.35 ||
                rect.width < 120 ||
                rect.height < 18 ||
                text.length < 6 ||
                text.length > 500 ||
                element.querySelector('button, input, textarea, select')
            ) {
                return;
            }
            elements.add(element);
        });

        return Array.from(elements);
    }

    function scan() {
        try {
            for (const element of candidateElements()) {
                remember(parseStructuredElement(element));
            }
        } catch (error) {
            console.debug('[Callisto Captions] scan failed:', error);
        }
    }

    state.observer = new MutationObserver(scan);
    state.observer.observe(document.body, {
        childList: true,
        subtree: true,
        characterData: true,
    });
    state.interval = window.setInterval(scan, 700);

    window.__callistoCaptions = state;
    window.__callistoReadCaptions = () => state.queue.splice(0, state.queue.length);

    scan();
    console.log('[Callisto Captions] observer installed');
    return true;
})()
"""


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
            // === 1. Disable audio processing + provide a lightweight avatar camera ===
            const origGetUserMedia = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
            const AVATAR_WIDTH = 1280;
            const AVATAR_HEIGHT = 720;
            const AVATAR_FPS = 20;
            let avatarCanvas = null;
            let avatarStream = null;
            let avatarSpeaking = false;
            let avatarStartedAt = performance.now();

            function hardenAudioConstraints(audio) {
                const audioConstraints = typeof audio === 'object' ? audio : {};
                return {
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

            function drawAvatarFrame() {
                if (!avatarCanvas) return;
                const ctx = avatarCanvas.getContext('2d');
                const now = performance.now();
                const t = (now - avatarStartedAt) / 1000;
                const mouthPulse = avatarSpeaking
                    ? 0.5 + 0.5 * Math.sin(t * 22)
                    : 0.15 + 0.05 * Math.sin(t * 2.5);
                const blink = Math.sin(t * 1.7) > 0.985;
                const breathe = Math.sin(t * 1.5) * 5;

                const bg = ctx.createLinearGradient(0, 0, AVATAR_WIDTH, AVATAR_HEIGHT);
                bg.addColorStop(0, '#16213e');
                bg.addColorStop(0.55, '#2b4162');
                bg.addColorStop(1, '#0f0c29');
                ctx.fillStyle = bg;
                ctx.fillRect(0, 0, AVATAR_WIDTH, AVATAR_HEIGHT);

                // Soft studio backdrop.
                ctx.fillStyle = 'rgba(255, 255, 255, 0.08)';
                ctx.beginPath();
                ctx.ellipse(640, 700, 430, 95, 0, 0, Math.PI * 2);
                ctx.fill();
                ctx.fillStyle = 'rgba(255, 255, 255, 0.05)';
                ctx.beginPath();
                ctx.arc(640, 260, 230, 0, Math.PI * 2);
                ctx.fill();

                // Shoulders/jacket.
                ctx.fillStyle = '#1f2937';
                ctx.beginPath();
                ctx.ellipse(640, 720 + breathe, 300, 185, 0, Math.PI, 0);
                ctx.fill();
                ctx.fillStyle = '#f8fafc';
                ctx.beginPath();
                ctx.moveTo(565, 590 + breathe);
                ctx.lineTo(715, 590 + breathe);
                ctx.lineTo(675, 720);
                ctx.lineTo(605, 720);
                ctx.closePath();
                ctx.fill();

                // Neck and head.
                ctx.fillStyle = '#d7a77c';
                ctx.fillRect(590, 460 + breathe, 100, 140);
                const skin = ctx.createLinearGradient(500, 160, 750, 540);
                skin.addColorStop(0, '#f3c6a2');
                skin.addColorStop(0.65, '#d79b72');
                skin.addColorStop(1, '#b97955');
                ctx.fillStyle = skin;
                ctx.beginPath();
                ctx.ellipse(640, 330 + breathe, 165, 205, 0, 0, Math.PI * 2);
                ctx.fill();

                // Hair.
                ctx.fillStyle = '#25170f';
                ctx.beginPath();
                ctx.ellipse(640, 170 + breathe, 165, 95, 0, Math.PI, Math.PI * 2);
                ctx.fill();
                ctx.beginPath();
                ctx.ellipse(520, 300 + breathe, 40, 120, -0.15, Math.PI * 0.6, Math.PI * 1.5);
                ctx.fill();
                ctx.beginPath();
                ctx.ellipse(755, 300 + breathe, 38, 120, 0.15, Math.PI * 1.5, Math.PI * 0.4);
                ctx.fill();

                // Eyes and brows.
                ctx.strokeStyle = '#2f1f19';
                ctx.lineWidth = 7;
                ctx.beginPath();
                ctx.moveTo(565, 285 + breathe);
                ctx.quadraticCurveTo(600, 268 + breathe, 635, 282 + breathe);
                ctx.moveTo(645, 282 + breathe);
                ctx.quadraticCurveTo(682, 268 + breathe, 717, 285 + breathe);
                ctx.stroke();
                ctx.fillStyle = '#1f2937';
                if (blink) {
                    ctx.strokeStyle = '#1f2937';
                    ctx.lineWidth = 4;
                    ctx.beginPath();
                    ctx.moveTo(580, 320 + breathe);
                    ctx.lineTo(625, 320 + breathe);
                    ctx.moveTo(655, 320 + breathe);
                    ctx.lineTo(700, 320 + breathe);
                    ctx.stroke();
                } else {
                    ctx.beginPath();
                    ctx.ellipse(602, 322 + breathe, 18, 12, 0, 0, Math.PI * 2);
                    ctx.ellipse(678, 322 + breathe, 18, 12, 0, 0, Math.PI * 2);
                    ctx.fill();
                    ctx.fillStyle = '#f8fafc';
                    ctx.beginPath();
                    ctx.arc(608, 317 + breathe, 4, 0, Math.PI * 2);
                    ctx.arc(684, 317 + breathe, 4, 0, Math.PI * 2);
                    ctx.fill();
                }

                // Nose.
                ctx.strokeStyle = 'rgba(95, 55, 38, 0.55)';
                ctx.lineWidth = 4;
                ctx.beginPath();
                ctx.moveTo(640, 335 + breathe);
                ctx.quadraticCurveTo(625, 390 + breathe, 645, 405 + breathe);
                ctx.stroke();

                // Mouth: idle line vs speaking open shape.
                const mouthHeight = avatarSpeaking ? 18 + mouthPulse * 42 : 7;
                ctx.fillStyle = '#5b1d1c';
                ctx.beginPath();
                ctx.ellipse(640, 458 + breathe, 58, mouthHeight, 0, 0, Math.PI * 2);
                ctx.fill();
                if (avatarSpeaking) {
                    ctx.fillStyle = 'rgba(255, 216, 200, 0.9)';
                    ctx.fillRect(603, 438 + breathe, 74, 8);
                }

                // Lower-third identity cue.
                ctx.fillStyle = 'rgba(15, 23, 42, 0.62)';
                ctx.fillRect(36, 590, 390, 86);
                ctx.fillStyle = '#e5e7eb';
                ctx.font = '600 34px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
                ctx.fillText('Callisto AI', 66, 640);
                ctx.fillStyle = avatarSpeaking ? '#34d399' : '#93c5fd';
                ctx.font = '24px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
                ctx.fillText(avatarSpeaking ? 'Speaking' : 'Listening', 66, 670);

                requestAnimationFrame(drawAvatarFrame);
            }

            function markAudioTracksAsMusic(stream) {
                stream.getAudioTracks().forEach(track => {
                    if ('contentHint' in track) {
                        track.contentHint = 'music';
                        console.log('[Callisto] Set audio track contentHint = music');
                    }
                });
            }

            function getAvatarStream() {
                if (avatarStream) return avatarStream;
                avatarCanvas = document.createElement('canvas');
                avatarCanvas.width = AVATAR_WIDTH;
                avatarCanvas.height = AVATAR_HEIGHT;
                avatarCanvas.style.display = 'none';
                document.documentElement.appendChild(avatarCanvas);
                drawAvatarFrame();
                avatarStream = avatarCanvas.captureStream(AVATAR_FPS);
                avatarStream.getVideoTracks().forEach(track => {
                    track.contentHint = 'motion';
                    console.log('[Callisto Avatar] Canvas video track ready:', track.label, track.getSettings?.());
                });
                return avatarStream;
            }

            window.__callistoSetAvatarSpeaking = (speaking) => {
                avatarSpeaking = Boolean(speaking);
                console.log('[Callisto Avatar] speaking =', avatarSpeaking);
            };

            navigator.mediaDevices.getUserMedia = async (constraints = {}) => {
                const wantsVideo = Boolean(constraints && constraints.video);
                const wantsAudio = Boolean(constraints && constraints.audio);

                if (wantsAudio) {
                    constraints = {
                        ...constraints,
                        audio: hardenAudioConstraints(constraints.audio),
                    };
                }

                if (!wantsVideo) {
                    const stream = await origGetUserMedia(constraints);
                    markAudioTracksAsMusic(stream);
                    return stream;
                }

                let audioTracks = [];
                if (wantsAudio) {
                    const audioStream = await origGetUserMedia({ audio: constraints.audio, video: false });
                    markAudioTracksAsMusic(audioStream);
                    audioTracks = audioStream.getAudioTracks();
                }

                const avatarTrack = getAvatarStream().getVideoTracks()[0];
                console.log('[Callisto Avatar] Supplying canvas video track to Meet');
                return new MediaStream([...audioTracks, avatarTrack]);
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
        await self._check_same_account_conflict(page)

        await self._set_display_name(page, bot_name)
        await self._configure_av(page)
        await self._click_join(page)
        # Give Meet time to transition out of the lobby
        await asyncio.sleep(4)
        await self._wait_for_room(page)

        logger.info("Bot '%s' successfully joined the meeting", bot_name)

    async def set_avatar_speaking(self, speaking: bool) -> None:
        """Toggle the browser-side avatar speaking animation if the page is alive."""
        page = self._page
        if page is None or page.is_closed():
            return

        try:
            await asyncio.wait_for(
                page.evaluate(
                    "speaking => window.__callistoSetAvatarSpeaking?.(speaking)",
                    speaking,
                ),
                timeout=0.5,
            )
        except TargetClosedError:
            return
        except Exception as e:
            logger.debug("Could not update avatar speaking state: %s", e)

    async def enable_captions(self) -> bool:
        """Turn on Meet captions when the control is available."""
        page = self._page
        if page is None or page.is_closed():
            return False

        already_on_selectors = [
            "button[aria-label*='Turn off captions' i]",
            "button[aria-label*='Hide captions' i]",
            "button[aria-label*='Captions' i][aria-pressed='true']",
        ]
        for selector in already_on_selectors:
            try:
                if await page.locator(selector).first.is_visible(timeout=700):
                    logger.info("Meet captions already enabled")
                    return True
            except Exception:
                continue

        turn_on_selectors = [
            "button[aria-label*='Turn on captions' i]",
            "button[aria-label*='Show captions' i]",
            "button[aria-label*='Captions' i][aria-pressed='false']",
            "button:has-text('Turn on captions')",
        ]
        for selector in turn_on_selectors:
            try:
                button = page.locator(selector).first
                if await button.is_visible(timeout=1000):
                    await button.click()
                    await asyncio.sleep(0.5)
                    logger.info("Meet captions enabled via: %s", selector)
                    return True
            except Exception:
                continue

        try:
            await page.keyboard.press("c")
            await asyncio.sleep(0.5)
            logger.info("Requested Meet captions via keyboard shortcut")
            return True
        except Exception as e:
            logger.debug("Could not toggle Meet captions: %s", e)
            return False

    async def install_caption_observer(self) -> bool:
        """Install the browser-side caption observer."""
        page = self._page
        if page is None or page.is_closed():
            return False

        try:
            return bool(await page.evaluate(CAPTION_OBSERVER_SCRIPT))
        except TargetClosedError:
            return False
        except Exception as e:
            logger.warning("Could not install Meet caption observer: %s", e)
            return False

    async def read_caption_events(self) -> list[dict]:
        """Drain caption events collected by the browser-side observer."""
        page = self._page
        if page is None or page.is_closed():
            return []

        try:
            events = await page.evaluate(
                "() => window.__callistoReadCaptions?.() || []"
            )
            return events if isinstance(events, list) else []
        except TargetClosedError:
            return []
        except Exception as e:
            logger.debug("Could not read Meet caption events: %s", e)
            return []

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

    async def _check_same_account_conflict(self, page: Page) -> None:
        """Raise a clean error if Meet offers to switch from another active tab/session."""
        try:
            switch_button = page.locator("button:has-text('Switch here')").first
            if await switch_button.is_visible(timeout=1500):
                await self._debug_screenshot(page, "same_account_conflict")
                raise GoogleMeetError(
                    "Meet is showing 'Switch here', which usually means this Google account is "
                    "already in the meeting somewhere else. Use a separate bot Google account, "
                    "or leave the meeting from the other browser before joining."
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

        # Ensure camera is ON so Meet publishes the canvas-backed avatar track.
        camera_selectors = [
            "button[aria-label*='Turn on camera' i]",
            "[data-is-muted='true'][aria-label*='camera' i]",
            "button[aria-label*='camera' i][data-is-muted='true']",
        ]
        for sel in camera_selectors:
            try:
                btn = page.locator(sel).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    await self._human_delay()
                    logger.info("Camera enabled for avatar video")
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
            "button:has-text('Join')",
            # Attribute-based fallbacks
            "button[jsname='Qx7uuf']",
            "button[jsname='CQylAd']",
            "button[aria-label='Join now']",
            "button[aria-label='Ask to join']",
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

        await self.set_avatar_speaking(False)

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
