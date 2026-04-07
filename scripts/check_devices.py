#!/usr/bin/env python3
"""
Callisto — Audio Device Checker
Run this before starting the server to verify BlackHole is installed and
confirm the correct device indices will be used.

Usage:
    python scripts/check_devices.py
"""
import sys
import os

# Allow running from project root
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from audio.device_finder import list_all_devices, find_blackhole_devices, BlackHoleNotFoundError


def main():
    devices = list_all_devices()

    print("\n╔══════════════════════════════════════════════════════════════════╗")
    print("║              Callisto — Audio Device Report                      ║")
    print("╚══════════════════════════════════════════════════════════════════╝\n")

    print(f"{'Idx':<5} {'In':>4} {'Out':>4} {'Rate':>7}   Name")
    print("─" * 70)

    for d in devices:
        marker = "  ◄── BlackHole" if "blackhole" in d["name"].lower() else ""
        print(
            f"{d['index']:<5} {d['max_input_channels']:>4} {d['max_output_channels']:>4} "
            f"{d['default_sample_rate']:>7}   {d['name'][:40]}{marker}"
        )

    print("\n─" * 70)
    print("\nBlackHole device lookup:\n")

    try:
        bh = find_blackhole_devices()
        print(f"  ✓  Input  index (reading meeting audio):  {bh['input_index']}")
        print(f"  ✓  Output index (writing bot speech):     {bh['output_index']}")
        print(f"  ✓  Sample rate:                           {bh['sample_rate']} Hz")
        print(f"  ✓  Channels:                              {bh['input_channels']}")
        print("\n  All good! You can start Callisto.\n")
    except BlackHoleNotFoundError as e:
        print(f"  ✗  {e}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
