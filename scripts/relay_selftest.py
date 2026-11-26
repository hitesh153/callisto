"""
Relay selftest (sinks only, no browser). Run inside the container:

    docker exec <ctr> python scripts/relay_selftest.py

Needs LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET. Creates a throwaway
room, then checks both directions of the relay and that the agent's audio
does not leak back into the meeting capture:

  1. meeting -> room: a WAV played into callisto_input reaches a second
     LiveKit participant as non-silent frames on track "meeting-audio".
  2. room -> meeting: a tone published by that participant is heard on
     callisto_output.monitor (= Chrome's mic).
  3. no echo: while only the tone plays, callisto_input.monitor stays silent.

Exit code 0 on success. The room is deleted at the end.
"""
from __future__ import annotations

import asyncio
import math
import os
import secrets
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from livekit import api, rtc  # noqa: E402

from pipeline.livekit_relay import LiveKitRelay, rms_int16  # noqa: E402

WAV = Path(__file__).resolve().parents[1] / "ui" / "stub" / "speech_en.wav"
RATE = 48000
THRESH = 300.0


def token(identity: str, room: str) -> str:
    return (api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
            .with_identity(identity).with_name(identity)
            .with_grants(api.VideoGrants(room_join=True, room=room, can_publish=True, can_subscribe=True))
            .to_jwt())


def record_rms(device: str, seconds: float) -> float:
    """Max per-20ms RMS recorded from a PulseAudio source."""
    n = int(RATE * seconds) * 2
    proc = subprocess.Popen(["parec", f"--device={device}", "--format=s16le", f"--rate={RATE}", "--channels=1", "--raw"],
                            stdout=subprocess.PIPE)
    data = b""
    try:
        while len(data) < n:
            chunk = proc.stdout.read(min(65536, n - len(data)))
            if not chunk:
                break
            data += chunk
    finally:
        proc.kill()
        proc.wait()
    step = RATE // 50 * 2
    return max((rms_int16(data[i:i + step]) for i in range(0, len(data) - step, step)), default=0.0)


async def main() -> int:
    url = os.environ["LIVEKIT_URL"]
    room_name = f"callisto-selftest-{secrets.token_hex(4)}"
    lk = api.LiveKitAPI(url, os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
    relay = LiveKitRelay(url, token("callisto-relay", room_name), sample_rate=RATE)
    probe = rtc.Room()
    ok = True
    try:
        await relay.start()

        heard = {"max": 0.0, "frames": 0}

        async def consume(track: rtc.Track):
            async for ev in rtc.AudioStream(track, sample_rate=RATE, num_channels=1):
                heard["frames"] += 1
                heard["max"] = max(heard["max"], rms_int16(ev.frame.data.tobytes()))

        @probe.on("track_subscribed")
        def _on_sub(track, pub, participant):
            if pub.name == "meeting-audio":
                asyncio.ensure_future(consume(track))

        await probe.connect(url, token("selftest-probe", room_name))
        await asyncio.sleep(2)

        # 1. meeting -> room
        player = subprocess.Popen(["paplay", "--device=callisto_input", str(WAV)])
        await asyncio.sleep(6)
        player.kill()
        player.wait()
        print(f"[1] meeting->room: probe got {heard['frames']} frames, max RMS {heard['max']:.0f}")
        ok &= heard["frames"] > 50 and heard["max"] > THRESH
        await asyncio.sleep(1)

        # 2 + 3. room -> meeting, and no echo back into the capture
        src = rtc.AudioSource(RATE, 1)
        await probe.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("agent-tone", src))
        stop = asyncio.Event()

        async def tone():
            n, i = RATE // 100, 0
            while not stop.is_set():
                buf = bytearray()
                for k in range(n):
                    v = int(8000 * math.sin(2 * math.pi * 440 * (i + k) / RATE))
                    buf += v.to_bytes(2, "little", signed=True)
                i += n
                await src.capture_frame(rtc.AudioFrame(bytes(buf), RATE, 1, n))

        t = asyncio.create_task(tone())
        await asyncio.sleep(2)
        mic = await asyncio.to_thread(record_rms, "callisto_output.monitor", 2.0)
        echo = await asyncio.to_thread(record_rms, "callisto_input.monitor", 2.0)
        stop.set()
        await t
        print(f"[2] room->meeting: callisto_output.monitor max RMS {mic:.0f} (relay played {relay.frames_played} frames)")
        print(f"[3] no echo: callisto_input.monitor max RMS {echo:.0f} while only the agent tone plays")
        ok &= mic > THRESH and echo < THRESH
    finally:
        await probe.disconnect()
        await relay.stop()
        try:
            await lk.room.delete_room(api.DeleteRoomRequest(room=room_name))
        except Exception as e:
            print("room delete:", e)
        await lk.aclose()
    print("RELAY SELFTEST", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
