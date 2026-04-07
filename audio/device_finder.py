"""
Callisto — Audio Device Finder
Enumerates PyAudio devices and locates BlackHole input/output indices.
Supports dual-device setup (BlackHole 2ch for input, BlackHole 16ch for output).
"""
from __future__ import annotations

import pyaudio


class BlackHoleNotFoundError(RuntimeError):
    pass


def find_blackhole_device_pair(
    input_device_name: str = "BlackHole 2ch",
    output_device_name: str = "BlackHole 16ch",
) -> dict:
    """
    Scan PyAudio devices and return input index from one BlackHole device
    and output index from another.

    Dual-device setup eliminates audio feedback:
      - input_device_name  → reading what Chrome outputs (meeting audio)
      - output_device_name → writing bot speech that Chrome picks up as mic

    Returns:
        {
            "input_index":  int,   # read from this (Chrome → Python)
            "output_index": int,   # write to this  (Python → Chrome mic)
        }

    Raises:
        BlackHoleNotFoundError if either device is not found.
    """
    pa = pyaudio.PyAudio()
    input_index = None
    output_index = None

    try:
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            name: str = info.get("name", "")

            max_in = int(info.get("maxInputChannels", 0))
            max_out = int(info.get("maxOutputChannels", 0))

            # Match input device (need its input channels)
            if input_device_name.lower() in name.lower() and max_in > 0 and input_index is None:
                input_index = i

            # Match output device (need its output channels)
            if output_device_name.lower() in name.lower() and max_out > 0 and output_index is None:
                output_index = i
    finally:
        pa.terminate()

    if input_index is None:
        raise BlackHoleNotFoundError(
            f"BlackHole input device '{input_device_name}' not found.\n"
            f"Run: brew install blackhole-2ch"
        )
    if output_index is None:
        raise BlackHoleNotFoundError(
            f"BlackHole output device '{output_device_name}' not found.\n"
            f"Run: brew install blackhole-16ch\n"
            f"A reboot is required after installation."
        )

    return {"input_index": input_index, "output_index": output_index}


# Backward-compatible alias (deprecated)
def find_blackhole_devices(device_name: str = "BlackHole 2ch") -> dict:
    """Deprecated — use find_blackhole_device_pair() for dual-device setup."""
    return find_blackhole_device_pair(
        input_device_name=device_name,
        output_device_name=device_name,
    )


def list_all_devices() -> list[dict]:
    """Return info dicts for every PyAudio device — used by check_devices.py."""
    pa = pyaudio.PyAudio()
    devices = []
    try:
        for i in range(pa.get_device_count()):
            info = pa.get_device_info_by_index(i)
            devices.append(
                {
                    "index": i,
                    "name": info.get("name", ""),
                    "max_input_channels": int(info.get("maxInputChannels", 0)),
                    "max_output_channels": int(info.get("maxOutputChannels", 0)),
                    "default_sample_rate": int(info.get("defaultSampleRate", 0)),
                }
            )
    finally:
        pa.terminate()
    return devices
