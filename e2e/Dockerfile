FROM rust:1.93.1-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3-pyte python3-pil tesseract-ocr xauth xvfb xdotool libgl1-mesa-dri libgl1 \
    libxkbcommon-x11-0 libxcursor1 libxi6 libxrandr2 libxinerama1 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /clients
COPY Cargo.toml Cargo.lock ./
COPY sdk sdk
COPY turul turul
RUN --mount=type=cache,id=turul-e2e-registry,target=/usr/local/cargo/registry \
    --mount=type=cache,id=turul-e2e-target,target=/clients/target,sharing=locked \
    cargo build --locked --workspace --all-features --bins && \
    cp target/debug/turul target/debug/turul-desktop /usr/local/bin/

RUN apt-get update && apt-get install -y --no-install-recommends dbus-daemon dbus-bin gnome-keyring \
    && rm -rf /var/lib/apt/lists/*
ENV TURUL_URL=http://127.0.0.1:8000 TERM=xterm-256color LIBGL_ALWAYS_SOFTWARE=1
CMD ["timeout", "240", "dbus-run-session", "--", "xvfb-run", "-a", "python3", "/journey.py"]
