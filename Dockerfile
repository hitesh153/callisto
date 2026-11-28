# Callisto meeting connector: Chrome + Xvfb + PulseAudio + LiveKit relay.
#
#   docker build --platform linux/amd64 -t callisto:relay .                     # Render / VPS (Google Chrome)
#   docker build --build-arg BROWSER=chromium -t callisto:relay-arm64 .         # local Apple Silicon fallback
#   docker build --build-arg WITH_PIPECAT=true ...                              # adds the legacy Pipecat pipeline
#
# Run: docker run --shm-size=1g -p 127.0.0.1:8765:8765 -e CALLISTO_INTERNAL_KEY=... callisto:relay
# Debian 13 trixie: t64 library renames (libasound2 -> libasound2t64); Chrome's .deb resolves them itself.
FROM python:3.13-slim-trixie

ARG BROWSER=chrome
ARG WITH_PIPECAT=false
ARG TARGETARCH

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    DISPLAY=:99

RUN apt-get update && apt-get install -y --no-install-recommends \
        pulseaudio pulseaudio-utils xvfb xauth \
        ca-certificates curl gnupg fonts-liberation fonts-noto-color-emoji \
        procps tini \
        libatomic1 libasound2t64 \
    && rm -rf /var/lib/apt/lists/*

# Google Chrome (amd64 only; Google ships no Linux arm64 build).
RUN if [ "$BROWSER" = "chrome" ]; then \
        if [ "$TARGETARCH" != "amd64" ]; then echo "BROWSER=chrome needs --platform linux/amd64 (use BROWSER=chromium on arm64)"; exit 1; fi; \
        curl -fsSL -o /tmp/chrome.deb https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
        && apt-get update && apt-get install -y --no-install-recommends /tmp/chrome.deb \
        && rm -rf /tmp/chrome.deb /var/lib/apt/lists/*; \
    fi

WORKDIR /app
COPY requirements-relay.txt requirements.txt ./
RUN pip install -r requirements-relay.txt \
    && if [ "$WITH_PIPECAT" = "true" ]; then \
         apt-get update && apt-get install -y --no-install-recommends portaudio19-dev build-essential && rm -rf /var/lib/apt/lists/* \
         && pip install -r requirements.txt; \
       fi

# Playwright's Chromium (native arm64) as the local fallback browser.
RUN if [ "$BROWSER" = "chromium" ]; then \
        playwright install --with-deps chromium \
        && ln -s "$(find /opt/ms-playwright -path '*chrome-linux/chrome' | head -1)" /usr/local/bin/callisto-chromium; \
    fi

ENV CHROME_EXECUTABLE_PATH=/usr/bin/google-chrome
RUN if [ "$BROWSER" = "chromium" ]; then echo "/usr/local/bin/callisto-chromium" > /etc/callisto-browser; \
    else echo "/usr/bin/google-chrome" > /etc/callisto-browser; fi

RUN useradd --create-home --uid 1000 callisto
COPY --chown=callisto:callisto . /app
RUN chmod +x /app/docker/entrypoint.sh

USER callisto
ENV HOME=/home/callisto XDG_RUNTIME_DIR=/tmp/callisto-runtime \
    FASTAPI_HOST=0.0.0.0 PIPELINE_MODE=relay
# Port: FASTAPI_PORT, else the platform's PORT, else 8765 (docker/entrypoint.sh).

EXPOSE 8765
ENTRYPOINT ["/usr/bin/tini", "--", "/app/docker/entrypoint.sh"]
