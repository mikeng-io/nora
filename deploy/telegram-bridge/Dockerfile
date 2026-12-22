# telegram-bridge — the Telegram bot's only reader: nora package + the bridge entry,
# on the repo's own image approach (deploy/discord-bridge/Dockerfile): pinned
# python:3.12-slim-trixie, the pinned uv binary, and a FROZEN `uv sync`.
FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# curl runs the compose healthcheck.
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.4@sha256:9f130421e930bfbdc563c00740466603f8723158e90297d07957c2294640262b /uv /uvx /usr/local/bin/

RUN groupadd --gid 1000 nora \
 && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/nora \
    --shell /usr/sbin/nologin nora

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY nora/ ./nora/
COPY deploy/telegram-bridge/entry.py /app/entry.py
ARG NORA_VERSION=""
ENV OTEL_SERVICE_VERSION=${NORA_VERSION}
RUN uv sync --frozen --no-dev \
 && mkdir -p /data/bridge && chown -R nora:nora /data /app

USER nora

ENV NORA_BRIDGE_JOURNAL=/data/bridge/journal/telegram.jsonl

EXPOSE 18094

ENTRYPOINT ["/app/.venv/bin/python", "/app/entry.py"]
