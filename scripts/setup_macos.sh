#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# Callisto — macOS Setup Script
# Run once before starting the service for the first time.
#
# Usage:
#   chmod +x scripts/setup_macos.sh
#   ./scripts/setup_macos.sh
# ─────────────────────────────────────────────────────────────────────────────
set -e

BOLD="\033[1m"
GREEN="\033[32m"
YELLOW="\033[33m"
RED="\033[31m"
RESET="\033[0m"

ok()   { echo -e "${GREEN}✓${RESET} $1"; }
warn() { echo -e "${YELLOW}⚠${RESET} $1"; }
err()  { echo -e "${RED}✗${RESET} $1"; }
step() { echo -e "\n${BOLD}$1${RESET}"; }

echo ""
echo -e "${BOLD}═══════════════════════════════════════════════════${RESET}"
echo -e "${BOLD}   Callisto — macOS Setup                          ${RESET}"
echo -e "${BOLD}═══════════════════════════════════════════════════${RESET}"

# ── Step 1: Homebrew ──────────────────────────────────────────────────────────
step "[1/6] Checking Homebrew..."
if command -v brew &>/dev/null; then
  ok "Homebrew found: $(brew --version | head -1)"
else
  err "Homebrew not installed. Install it first: https://brew.sh"
  exit 1
fi

# ── Step 2: BlackHole virtual audio device ────────────────────────────────────
step "[2/6] Installing BlackHole 2ch (virtual audio loopback)..."
if brew list blackhole-2ch &>/dev/null; then
  ok "BlackHole 2ch already installed"
else
  brew install blackhole-2ch
  ok "BlackHole 2ch installed"
fi

echo ""
warn "MANUAL STEP REQUIRED — Set BlackHole as your audio devices:"
echo "  1. Open 'Audio MIDI Setup' (Spotlight → Audio MIDI Setup)"
echo "  2. Click '+' → Create Multi-Output Device"
echo "     → Check: BlackHole 2ch + your speakers (e.g. MacBook Pro Speakers)"
echo "     → This lets you hear the meeting while the bot listens"
echo "  3. Open System Settings → Sound → Output"
echo "     → Select 'BlackHole 2ch' as output"
echo "  4. Open System Settings → Sound → Input"
echo "     → Select 'BlackHole 2ch' as input"
echo ""
echo "  Callisto will temporarily switch to BlackHole when a bot session starts,"
echo "  and restore your previous devices when the session ends."

# ── Step 3: SwitchAudioSource ─────────────────────────────────────────────────
step "[3/6] Installing SwitchAudioSource (programmatic audio device switching)..."
if brew list switchaudio-osx &>/dev/null; then
  ok "switchaudio-osx already installed"
else
  brew install switchaudio-osx
  ok "switchaudio-osx installed"
fi

# ── Step 4: Python 3.11+ ──────────────────────────────────────────────────────
step "[4/6] Checking Python version..."
PYTHON=$(command -v python3.11 || command -v python3.12 || command -v python3.13 || command -v python3)
PYVER=$($PYTHON --version 2>&1 | awk '{print $2}')
MAJOR=$(echo $PYVER | cut -d. -f1)
MINOR=$(echo $PYVER | cut -d. -f2)

if [ "$MAJOR" -ge 3 ] && [ "$MINOR" -ge 11 ]; then
  ok "Python $PYVER ($PYTHON)"
else
  err "Python 3.11+ is required (found $PYVER)"
  echo "  Install: brew install python@3.11"
  exit 1
fi

# ── Step 5: Virtual environment + dependencies ────────────────────────────────
step "[5/6] Creating Python virtual environment and installing dependencies..."
cd "$(dirname "$0")/.."   # move to project root

if [ ! -d ".venv" ]; then
  $PYTHON -m venv .venv
  ok "Virtual environment created at .venv/"
else
  ok "Virtual environment already exists"
fi

source .venv/bin/activate
pip install --upgrade pip --quiet
pip install -r requirements.txt --quiet
ok "Python dependencies installed"

# Playwright: install browser deps only (we use system Chrome, not Playwright's Chrome)
python -m playwright install-deps chromium 2>/dev/null || true
ok "Playwright system deps installed"

# ── Step 6: .env file ─────────────────────────────────────────────────────────
step "[6/6] Checking .env configuration..."
if [ ! -f ".env" ]; then
  cp .env.example .env
  warn ".env created from .env.example — fill in your API keys before starting"
  echo ""
  echo "  Required:"
  echo "    ANTHROPIC_API_KEY  → https://console.anthropic.com"
  echo "    DEEPGRAM_API_KEY   → https://deepgram.com (free \$200 credit)"
  echo "    CARTESIA_API_KEY   → https://cartesia.ai (free trial)"
  echo "    CARTESIA_VOICE_ID  → https://play.cartesia.ai/voices"
else
  ok ".env already exists"
fi

# ── Verify BlackHole ──────────────────────────────────────────────────────────
echo ""
step "Verifying audio devices..."
python scripts/check_devices.py || warn "Run 'python scripts/check_devices.py' after completing the Audio MIDI Setup steps above."

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}═══════════════════════════════════════════════════${RESET}"
echo -e "${GREEN}${BOLD}   Setup complete!${RESET}"
echo -e "${BOLD}═══════════════════════════════════════════════════${RESET}"
echo ""
echo "  Start Callisto:"
echo "    source .venv/bin/activate"
echo "    uvicorn main:app --host 127.0.0.1 --port 8765 --reload"
echo ""
echo "  Then open:  http://127.0.0.1:8765/ui"
echo ""
