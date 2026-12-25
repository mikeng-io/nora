# Separate audio-controller image with its own dependency set, on the same
# Node 24 / Debian trixie family as the other Node services.
FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6

# curl runs the healthcheck; ffmpeg transcodes playback. Native audio
# packages may lack a prebuild for the selected Node ABI, architecture or
# glibc, so retain python3/make/g++ for @discordjs/opus's source fallback.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl python3 make g++ ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# node:24-trixie-slim already ships user `node` (uid/gid 1000 — the SAME uid the
# top-level Dockerfile and deploy/stt use) AND a pre-existing system group
# named `voice` (gid 22). A groupadd/useradd here would collide on both the
# group name and uid 1000, so the container simply runs as the base image's
# own `node` user — same uid convention, zero extra accounts.
WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci --omit=dev

COPY contract.json ./
COPY src/ ./src/
COPY spike.mjs consume.mjs smoke_test.mjs ./

RUN chown -R node:node /app

# Durable desired-state dir (design/voice/README.md §12.1): the compose
# volume mounts /var/lib/audio-controller and the runtime user is `node` —
# create + chown it here or every desired-state write fails with EACCES.
RUN mkdir -p /var/lib/audio-controller && chown node:node /var/lib/audio-controller

USER node

# 4600 serves the `voice` contract, internal only — docker-compose.yml has NO
# `ports:` entry, so the surface is reachable only on the private `nora`
# network (same posture as stt:8000).
EXPOSE 4600

# /ready needs no credential and tells nothing but what is missing (README.md
# "Probes"). $PORT matches the service's own env.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS -m 5 "http://127.0.0.1:${PORT:-4600}/ready" || exit 1

# Nothing about the build or this command waits on DISCORD_BOT_TOKEN: the
# service starts and answers, and joins Discord when it is asked to.
ENTRYPOINT ["node", "src/service.mjs"]
