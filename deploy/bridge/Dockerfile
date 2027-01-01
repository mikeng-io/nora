# The one image of every bridge but Signal's, and of the projection publisher. Each still runs in
# a container of its own: Compose says which, by `entrypoint` and `working_dir`. Nothing here
# starts by itself.
#
# No change to Nora alone may rebuild this, or a release of hers would restart the bridges
# (scripts/release_bundle.py, `build_inputs`). What is copied below is what is fingerprinted there.

# ── Instagram: one static Go binary ─────────────────────────────────────────────────────────────
FROM golang:1.27.5-bookworm@sha256:d545147393d9f53226bb60624f0f53a6173493c9d3eb456ec800e15b9152036e AS go-build
WORKDIR /src

# First, so that the downloaded modules outlive a code edit. go.mod's `replace` for
# github.com/imroc/req/v3 is NOT optional; the comment on the directive says why.
COPY deploy/instagram-bridge/go.mod deploy/instagram-bridge/go.sum ./
RUN go mod download

COPY deploy/instagram-bridge/cmd ./cmd
COPY deploy/instagram-bridge/internal ./internal

# Nothing in this bridge can be verified against the live account, so its tests are the only gate
# there is, and they run HERE: a gate that has to be remembered is none. IG_BRIDGE_IMAGE_BUILD=1
# tells one test that the shared contract fixtures (tests/fixtures/instagram_bridge) are absent.
# CGO off: a static binary, with no libc to match.
RUN go vet ./... && IG_BRIDGE_IMAGE_BUILD=1 go test ./... && \
    CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/instagram-bridge ./cmd/instagram-bridge

# ── WhatsApp: its locked packages and its source ────────────────────────────────────────────────
FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6 AS node-deps
WORKDIR /opt/whatsapp-bridge
COPY deploy/whatsapp-bridge/package.json deploy/whatsapp-bridge/package-lock.json ./
RUN npm ci --omit=dev
COPY deploy/whatsapp-bridge/*.js deploy/whatsapp-bridge/contract.json ./

# ── What runs ───────────────────────────────────────────────────────────────────────────────────
FROM python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76

# curl runs every healthcheck. ca-certificates: without them Instagram's first request fails with
# an error that reads like a refused session. ffmpeg plays Discord's music. libatomic1 is node's.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg libatomic1 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.4@sha256:9f130421e930bfbdc563c00740466603f8723158e90297d07957c2294640262b /uv /uvx /usr/local/bin/

# uid/gid 1000, as every other service of this project, so the mounted sessions and journals need
# no change of owner. The folders are made here: an empty named volume takes the owner it finds.
RUN groupadd --gid 1000 nora \
 && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/nora \
    --shell /usr/sbin/nologin nora \
 && install -d -o nora -g nora /app /app/session /bridge-projection /data /data/bridge

COPY --from=node-deps /usr/local/bin/node /usr/local/bin/node
COPY --from=node-deps --chown=nora:nora /opt/whatsapp-bridge /opt/whatsapp-bridge
COPY --from=go-build /out/instagram-bridge /usr/local/bin/instagram-bridge
# Both come from other base images: a library that is missing here stops the build, not a host.
RUN node --version && instagram-bridge --help

USER nora
WORKDIR /app

COPY --chown=nora:nora pyproject.toml uv.lock ./
COPY --chown=nora:nora nora/ ./nora/
COPY --chown=nora:nora plugins/ ./plugins/
# The plugin too: the publisher and Discord's bridge validate the same config.toml as Nora, and a
# config that enables a plugin does not load where the plugin is not installed.
RUN uv sync --frozen --no-dev --extra hk
COPY --chown=nora:nora deploy/bridge-projection/entry.py ./bridge-projection/entry.py
COPY --chown=nora:nora deploy/discord-bridge/entry.py ./discord-bridge/entry.py
COPY --chown=nora:nora deploy/telegram-bridge/entry.py ./telegram-bridge/entry.py

# `node bridge.js --pair` by hand names no session, and has to write where the volume is.
ENV NORA_BRIDGE_SESSION_DIR=/app/session
ARG NORA_VERSION=""
ENV OTEL_SERVICE_VERSION=${NORA_VERSION}
