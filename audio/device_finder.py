"""
Callisto — Audio Device Finder
Enumerates PyAudio devices and locates virtual audio device indices.
Platform-aware: supports BlackHole (macOS) and PulseAudio null sinks (Linux).

On Linux, PortAudio (ALSA backend) sees PulseAudio as a single "pulse" device.
Routing is controlled by setting PulseAudio default sink/source via pactl,
then using the "pulse" or "default" PyAudio device index for both I/O.
"""
from __future__ import annotations

import platform

import pyaudio


class AudioDeviceNotFoundError(RuntimeError):
    pass


# Keep backward-compatible alias
BlackHoleNotFoundError = AudioDeviceNotFoundError

IS_MAC = platform.system() == "Darwin"
IS_LINUX = platform.system() == "Linux"


def find_audio_device_pair(
    input_device_name: str = "BlackHole 2ch",
    output_device_name: str = "BlackHole 16ch",
) -> dict:
    """
    Scan PyAudio devices and return input/output indices for virtual audio routing.

    macOS: Matches BlackHole devices by name (separate input/output indices).
    Linux: Uses the PulseAudio "pulse" or "default" device (same index for both).
           Routing is controlled by pactl set-default-sink/source BEFORE calling this.

    Returns:
        {
            "input_index":  int,   # read from this (Chrome → Python)
            "output_index": int,   # write to this  (Python → Chrome mic)
        }

    Raises:
        AudioDeviceNotFoundError if devices are not found.
    """
    pa = pyaudio.PyAudio()

    try:
        if IS_LINUX:
            return _find_linux_devices(pa)
        else:
            return _find_macos_devices(pa, input_device_name, output_device_name)
    finally:
        pa.terminate()


def _find_linux_devices(pa: pyaudio.PyAudio) -> dict:
    """
    On Linux, PortAudio's ALSA backend sees PulseAudio as a single device
    named "pulse" or "default". Both input and output use the same device index.
    PulseAudio routing (which virtual sink/source to use) is set via pactl
    before this function is called.
    """
    pulse_index = None

    for i in range(pa.get_device_count()):
        info = pa.get_device_info_by_index(i)
        name = info.get("name", "").lower()
        max_in = int(info.get("maxInputChannels", 0))
        max_out = int(info.get("maxOutputChannels", 0))

        # Prefer "pulse" device, fall back to "default"
        if name == "pulse" and max_in > 0 and max_out > 0:
            pulse_index = i
            break
        if name == "default" and max_in > 0 and max_out > 0 and pulse_index is None:
            pulse_index = i

    if pulse_index is None:
        raise AudioDeviceNotFoundError(
            "PulseAudio device not found in PyAudio.\n"
            "Ensure PulseAudio is running: pulseaudio --start --exit-idle-time=-1\n"
            "Then load virtual devices: bash scripts/setup_linux.sh"
        )

    # Both input and output use the same PyAudio device; PulseAudio
    # routes based on default sink/source set via pactl.
    return {"input_index": pulse_index, "output_index": pulse_index}


def _find_macos_devices(
    pa: pyaudio.PyAudio,
    input_device_name: str,
    output_device_name: str,
) -> dict:
    """On macOS, find separate BlackHole input/output devices by name."""
    input_index = None
    output_index = None

    for i in range(pa.get_device_count()):
        info = pa.get_device_info_by_index(i)
        name: str = info.get("name", "")
        max_in = int(info.get("maxInputChannels", 0))
        max_out = int(info.get("maxOutputChannels", 0))

        if input_device_name.lower() in name.lower() and max_in > 0 and input_index is None:
            input_index = i
        if output_device_name.lower() in name.lower() and max_out > 0 and output_index is None:
            output_index = i

    if input_index is None:
        raise AudioDeviceNotFoundError(
            f"Audio input device '{input_device_name}' not found.\n"
            f"Run: brew install blackhole-2ch"
        )
    if output_index is None:
        raise AudioDeviceNotFoundError(
            f"Audio output device '{output_device_name}' not found.\n"
            f"Run: brew install blackhole-16ch\n"
            f"A reboot is required after installation."
        )

    return {"input_index": input_index, "output_index": output_index}


# Backward-compatible aliases
find_blackhole_device_pair = find_audio_device_pair

def find_blackhole_devices(device_name: str = "BlackHole 2ch") -> dict:
    """Deprecated — use find_audio_device_pair() for dual-device setup."""
    return find_audio_device_pair(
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
