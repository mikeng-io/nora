# bridge-projection — the standalone admission-projection publisher
# (design/platform-bridges §02). Writes /bridge-projection/{platform}.json
# from the canonical config/policy/identity files, atomically, on the existing
# 3s reload cadence — and keeps publishing while the app process is down:
# it reads files, never a live app.
#
# Same base + uv bootstrap + uid 1000 convention as Dockerfile and
# deploy/stt/Dockerfile.
FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# curl: the compose healthcheck curls /health when NORA_BRIDGE_PROJECTION_PORT
# is set.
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
COPY plugins/ ./plugins/
COPY deploy/bridge-projection/entry.py /app/entry.py
# The plugin too: this process validates the same config.toml as Nora, and a config
# that enables a plugin does not load where the plugin is not installed.
RUN uv sync --frozen --no-dev --extra hk \
    && mkdir -p /bridge-projection && chown nora:nora /bridge-projection

USER nora

# The publisher carries no secrets and no credential mounts: config.toml is
# mounted read-only (require_secrets=False — secret.toml is never opened), the
# projection volume is its only write. account_key arrives via
# NORA_BRIDGE_ACCOUNT_KEY; the bearer token envs only matter if --self-url is
# pointed at a bridge's /v1/self. entry.py is the composition root: it wires
# the real config loader into nora.platform.bridge.projection, which stays
# layer-pure (no config/policy/engagement imports from nora.platform).
ENTRYPOINT ["/app/.venv/bin/python", "/app/entry.py"]
