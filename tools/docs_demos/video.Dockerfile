# Renders a recording to a video. render.py builds and tags it.
FROM ghcr.io/charmbracelet/vhs:v2.0.1

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*
