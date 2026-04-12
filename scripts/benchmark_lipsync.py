#!/usr/bin/env python3
"""Benchmark a local lip-sync backend without importing heavy ML into Callisto.

This wrapper is intentionally backend-agnostic: point it at a local Wav2Lip,
OpenVINO Wav2Lip, or equivalent command and it measures whether that command is
fast enough for the cached self-video avatar plan.

Example:
    python scripts/benchmark_lipsync.py \
      --reference .local/avatar/reference/input.mp4 \
      --audio .local/avatar/test/tts-short.wav \
      --output .local/avatar/generated/test.mp4 \
      --backend-command 'python /path/to/Wav2Lip/inference.py --face {reference} --audio {audio} --outfile {output}'
"""
from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import time
import wave
from pathlib import Path
from string import Formatter

DEFAULT_WORKSPACE = Path(".local/avatar")
ALLOWED_PLACEHOLDERS = {
    "reference",
    "audio",
    "output",
    "cache_dir",
    "width",
    "height",
    "fps",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark a local Wav2Lip-style command for Callisto's self-avatar feasibility gate.",
    )
    parser.add_argument(
        "--reference",
        default=str(DEFAULT_WORKSPACE / "reference" / "input.mp4"),
        help="Private local reference video/image path. Should be git-ignored.",
    )
    parser.add_argument(
        "--audio",
        default=str(DEFAULT_WORKSPACE / "test" / "tts-short.wav"),
        help="Input TTS WAV file to lip-sync.",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_WORKSPACE / "generated" / "benchmark-output.mp4"),
        help="Generated clip output path.",
    )
    parser.add_argument(
        "--cache-dir",
        default=str(DEFAULT_WORKSPACE / "cache"),
        help="Private local cache directory for backend preprocessing.",
    )
    parser.add_argument(
        "--backend-command",
        required=True,
        help=(
            "Command template to run. Supported placeholders: {reference}, "
            "{audio}, {output}, {cache_dir}, {width}, {height}, {fps}."
        ),
    )
    parser.add_argument(
        "--width",
        type=int,
        default=384,
        help="Target generation width passed to the backend template when used.",
    )
    parser.add_argument(
        "--height",
        type=int,
        default=384,
        help="Target generation height passed to the backend template when used.",
    )
    parser.add_argument(
        "--fps",
        type=int,
        default=20,
        help="Target fps passed to the backend template when used.",
    )
    parser.add_argument(
        "--timeout-sec",
        type=float,
        default=120.0,
        help="Backend command timeout in seconds.",
    )
    parser.add_argument(
        "--json-out",
        default="",
        help="Optional path to write the benchmark JSON summary.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs and print the command without running it.",
    )
    return parser.parse_args()


def audio_duration_sec(path: Path) -> float | None:
    try:
        with wave.open(str(path), "rb") as wav:
            frames = wav.getnframes()
            rate = wav.getframerate()
            return frames / rate if rate else None
    except Exception:
        return None


def validate_template(command: str) -> None:
    names = {name for _, name, _, _ in Formatter().parse(command) if name}
    unknown = names - ALLOWED_PLACEHOLDERS
    if unknown:
        raise SystemExit(
            "Unsupported backend-command placeholders: " + ", ".join(sorted(unknown))
        )


def build_command(
    args: argparse.Namespace,
    reference: Path,
    audio: Path,
    output: Path,
    cache_dir: Path,
) -> list[str]:
    validate_template(args.backend_command)
    rendered = args.backend_command.format(
        reference=str(reference),
        audio=str(audio),
        output=str(output),
        cache_dir=str(cache_dir),
        width=args.width,
        height=args.height,
        fps=args.fps,
    )
    return shlex.split(rendered)


def classify_ratio(ratio: float | None, generation_sec: float | None) -> str:
    if generation_sec is None:
        return "failed"
    if ratio is None:
        return "unknown"
    if generation_sec <= 5.0:
        return "green"
    if generation_sec <= 15.0:
        return "yellow"
    return "red"


def main() -> int:
    args = parse_args()
    reference = Path(args.reference)
    audio = Path(args.audio)
    output = Path(args.output)
    cache_dir = Path(args.cache_dir)

    result: dict[str, object] = {
        "backend_command_template": args.backend_command,
        "reference": str(reference),
        "audio": str(audio),
        "output_path": str(output),
        "cache_dir": str(cache_dir),
        "target": {"width": args.width, "height": args.height, "fps": args.fps},
        "success": False,
        "error": None,
    }

    duration = audio_duration_sec(audio)
    result["audio_duration_sec"] = duration

    missing = [str(path) for path in (reference, audio) if not path.exists()]
    if missing:
        result["error"] = "Missing input file(s): " + ", ".join(missing)
        print(json.dumps(result, indent=2))
        return 2

    output.parent.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    command = build_command(args, reference, audio, output, cache_dir)
    result["command"] = command

    if args.dry_run:
        result["success"] = True
        result["dry_run"] = True
        print(json.dumps(result, indent=2))
        return 0

    started = time.perf_counter()
    try:
        completed = subprocess.run(
            command,
            cwd=Path.cwd(),
            capture_output=True,
            text=True,
            timeout=args.timeout_sec,
            check=False,
        )
        generation_sec = time.perf_counter() - started
        result.update(
            {
                "returncode": completed.returncode,
                "generation_sec": generation_sec,
                "stdout_tail": completed.stdout[-4000:],
                "stderr_tail": completed.stderr[-4000:],
                "output_exists": output.exists(),
                "output_size_bytes": output.stat().st_size if output.exists() else 0,
            }
        )
        if duration:
            result["generation_to_audio_ratio"] = generation_sec / duration
        else:
            result["generation_to_audio_ratio"] = None
        result["decision_band"] = classify_ratio(
            result.get("generation_to_audio_ratio"),
            generation_sec,
        )
        result["success"] = completed.returncode == 0 and output.exists()
        if not result["success"]:
            result["error"] = "Backend command failed or did not create output."
    except subprocess.TimeoutExpired as e:
        result.update(
            {
                "generation_sec": time.perf_counter() - started,
                "decision_band": "failed",
                "error": f"Backend command timed out after {args.timeout_sec}s.",
                "stdout_tail": (e.stdout or "")[-4000:] if isinstance(e.stdout, str) else "",
                "stderr_tail": (e.stderr or "")[-4000:] if isinstance(e.stderr, str) else "",
            }
        )

    if args.json_out:
        json_path = Path(args.json_out)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
