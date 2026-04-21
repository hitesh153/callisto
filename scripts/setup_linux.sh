#!/usr/bin/env bash
# Callisto — Linux (Ubuntu 22.04+) Setup Script
# Installs all dependencies and configures PulseAudio virtual devices.
#
# Usage:
#   chmod +x scripts/setup_linux.sh
#   sudo ./scripts/setup_linux.sh
#
# After running, activate the venv and start the server:
#   source .venv/bin/activate
#   Xvfb :99 -screen 0 1280x720x24 &
#   export DISPLAY=:99
#   uvicorn main:app --host 0.0.0.0 --port 8765

set -euo pipefail

echo "═══════════════════════════════════════════════════════"
echo "  Callisto — Linux Setup"
echo "═══════════════════════════════════════════════════════"

# ── 1. System packages ──────────────────────────────────────
echo "[1/7] Installing system packages..."
apt-get update -qq
apt-get install -y -qq \
    python3 python3-pip python3-venv \
    portaudio19-dev libsndfile1-dev \
    pulseaudio pulseaudio-utils \
    xvfb xdg-utils \
    wget curl gnupg2 \
    libnss3 libatk-bridge2.0-0 libdrm2 libxkbcommon0 \
    libgbm1 libgtk-3-0 libasound2 \
    fonts-liberation libappindicator3-1

# ── 2. Google Chrome ────────────────────────────────────────
if ! command -v google-chrome &>/dev/null; then
    echo "[2/7] Installing Google Chrome..."
    wget -q -O /tmp/chrome.deb \
        "https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb"
    dpkg -i /tmp/chrome.deb || apt-get -f install -y -qq
    rm -f /tmp/chrome.deb
else
    echo "[2/7] Google Chrome already installed: $(google-chrome --version)"
fi

# ── 3. PulseAudio virtual devices ──────────────────────────
echo "[3/7] Configuring PulseAudio virtual devices..."

# Ensure PulseAudio is running (system-wide mode for headless)
if ! pulseaudio --check 2>/dev/null; then
    pulseaudio --start --exit-idle-time=-1 2>/dev/null || true
fi

# Create persistent PulseAudio config for virtual devices
PULSE_DEFAULT="/etc/pulse/default.pa"
CALLISTO_MARKER="### Callisto virtual audio devices ###"

if ! grep -q "$CALLISTO_MARKER" "$PULSE_DEFAULT" 2>/dev/null; then
    cat >> "$PULSE_DEFAULT" << 'PULSEEOF'

### Callisto virtual audio devices ###
# Virtual sink: bot writes TTS audio here → Chrome reads as mic input
load-module module-null-sink sink_name=callisto_output sink_properties=device.description="Callisto_Output"

# Remap the monitor of callisto_output as a source Chrome can use as mic
load-module module-remap-source source_name=callisto_mic master=callisto_output.monitor source_properties=device.description="Callisto_Mic"

# Virtual sink: Chrome plays meeting audio here → bot reads
load-module module-null-sink sink_name=callisto_input sink_properties=device.description="Callisto_Input"
### End Callisto ###
PULSEEOF
    echo "  Added virtual device config to $PULSE_DEFAULT"
else
    echo "  Virtual device config already present in $PULSE_DEFAULT"
fi

# Load modules now (without restart)
pactl load-module module-null-sink sink_name=callisto_output \
    sink_properties=device.description="Callisto_Output" 2>/dev/null || true
pactl load-module module-remap-source source_name=callisto_mic \
    master=callisto_output.monitor \
    source_properties=device.description="Callisto_Mic" 2>/dev/null || true
pactl load-module module-null-sink sink_name=callisto_input \
    sink_properties=device.description="Callisto_Input" 2>/dev/null || true

echo "  PulseAudio virtual devices loaded"

# ── 4. Xvfb (virtual display) ──────────────────────────────
echo "[4/7] Setting up Xvfb virtual display..."
# Create a systemd service for Xvfb
cat > /etc/systemd/system/xvfb.service << 'XVFBEOF'
[Unit]
Description=X Virtual Frame Buffer
After=network.target

[Service]
ExecStart=/usr/bin/Xvfb :99 -screen 0 1280x720x24 -ac +extension GLX +render -noreset
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
XVFBEOF

systemctl daemon-reload
systemctl enable xvfb
systemctl start xvfb
echo "  Xvfb running on :99"

# ── 5. Python venv + dependencies ──────────────────────────
echo "[5/7] Setting up Python virtual environment..."
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
APP_USER="${SUDO_USER:-$(logname 2>/dev/null || whoami)}"
APP_UID="$(id -u "$APP_USER")"
cd "$PROJECT_DIR"

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip -q
pip install -r requirements.txt -q
echo "  Python deps installed"

# ── 6. Playwright browsers ─────────────────────────────────
echo "[6/7] Installing Playwright browsers..."
playwright install chromium
playwright install-deps chromium
echo "  Playwright Chromium installed"

# ── 7. Systemd service for Callisto ────────────────────────
echo "[7/7] Creating Callisto systemd service..."
cat > /etc/systemd/system/callisto.service << SVCEOF
[Unit]
Description=Callisto AI Meeting Bot
After=network.target xvfb.service pulseaudio.service
Requires=xvfb.service

[Service]
Type=simple
User=$APP_USER
WorkingDirectory=$PROJECT_DIR
Environment=DISPLAY=:99
Environment=PULSE_SERVER=unix:/run/user/$APP_UID/pulse/native
ExecStart=$PROJECT_DIR/.venv/bin/uvicorn main:app --host 0.0.0.0 --port 8765
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
SVCEOF

systemctl daemon-reload
systemctl enable callisto
echo "  Callisto service created (start with: systemctl start callisto)"

echo ""
echo "═══════════════════════════════════════════════════════"
echo "  Setup complete!"
echo "═══════════════════════════════════════════════════════"
echo ""
echo "  Next steps:"
echo "  1. Copy your .env file to $PROJECT_DIR/.env"
echo "  2. Copy chrome_profile/ from your Mac:"
echo "     scp -r chrome_profile/ user@this-vm:$PROJECT_DIR/"
echo "  3. Set DISPLAY and start:"
echo "     export DISPLAY=:99"
echo "     source .venv/bin/activate"
echo "     uvicorn main:app --host 0.0.0.0 --port 8765"
echo ""
echo "  Or use systemd:"
echo "     systemctl start callisto"
echo "     journalctl -u callisto -f"
echo ""
