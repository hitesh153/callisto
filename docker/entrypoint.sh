#!/usr/bin/env bash
# Replaces systemd (scripts/setup_linux.sh): PulseAudio + virtual devices, Xvfb, then the API.
set -euo pipefail

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/callisto-runtime}"
mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
export CHROME_EXECUTABLE_PATH="${CHROME_EXECUTABLE_PATH_OVERRIDE:-$(cat /etc/callisto-browser)}"

# ---- PulseAudio (user mode, never exits when idle)
pulseaudio --daemonize=yes --exit-idle-time=-1 --log-target=stderr --disallow-exit=yes \
    -n --load="module-native-protocol-unix" --load="module-always-sink"
for _ in $(seq 1 50); do pactl info >/dev/null 2>&1 && break; sleep 0.1; done
pactl info >/dev/null

# The three devices from scripts/setup_linux.sh:
#   callisto_output  bot audio is written here; its monitor is remapped as the mic
#   callisto_mic     Chrome's microphone (= callisto_output.monitor)
#   callisto_input   Chrome plays meeting audio here; the relay reads its monitor
pactl load-module module-null-sink sink_name=callisto_output rate=48000 sink_properties=device.description=Callisto_Output >/dev/null
pactl load-module module-remap-source source_name=callisto_mic master=callisto_output.monitor source_properties=device.description=Callisto_Mic >/dev/null
pactl load-module module-null-sink sink_name=callisto_input rate=48000 sink_properties=device.description=Callisto_Input >/dev/null
pactl set-default-sink callisto_input
pactl set-default-source callisto_mic
echo "[entrypoint] PulseAudio: sink=$(pactl get-default-sink) source=$(pactl get-default-source)"

# ---- Xvfb
Xvfb :99 -screen 0 1280x720x24 -ac -nolisten tcp >/tmp/xvfb.log 2>&1 &
for _ in $(seq 1 50); do [ -e /tmp/.X11-unix/X99 ] && break; sleep 0.1; done
[ -e /tmp/.X11-unix/X99 ] || { echo "[entrypoint] Xvfb failed to start"; cat /tmp/xvfb.log; exit 1; }
echo "[entrypoint] Xvfb on :99; browser=$CHROME_EXECUTABLE_PATH ($("$CHROME_EXECUTABLE_PATH" --version 2>/dev/null || echo 'version unknown'))"

if [ "$#" -gt 0 ]; then exec "$@"; fi
exec uvicorn main:app --host "${FASTAPI_HOST:-0.0.0.0}" --port "${FASTAPI_PORT:-${PORT:-8765}}"
