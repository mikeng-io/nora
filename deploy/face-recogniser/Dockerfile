# Same base and posture as deploy/voice-wake: a separate image with its own dependency set.
# No apt-get: the models are fetched by Python's standard library and the health check is
# Python too, so the image carries no curl.
FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS models

# Fetched at build with their licences, never committed (SFace is 39 MB), and kept only if each
# file's sha256 is the one pinned in facerec/models.py; a mismatch deletes them and fails the build.
COPY facerec/models.py /fetch/models.py
RUN python /fetch/models.py /models

# The locked dependencies, built where uv is; the runtime image takes only the venv.
FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS deps

# Patched embedded TLS roots; avoid the base image pip network bootstrap.
COPY --from=ghcr.io/astral-sh/uv:0.13.4@sha256:9f130421e930bfbdc563c00740466603f8723158e90297d07957c2294640262b /uv /uvx /usr/local/bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN groupadd --gid 1000 face \
    && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/face \
       --shell /usr/sbin/nologin face

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=deps /app/.venv ./.venv

COPY facerec ./facerec
# MODELS.md; the models and their licences come from the fetch stage.
COPY models ./models
COPY --from=models /models/ ./models/

USER face

# Reachable only on compose's internal face-recogniser network; compose publishes nothing.
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["/app/.venv/bin/python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

# The venv's interpreter directly, not `uv run`: the root filesystem is read-only.
ENTRYPOINT ["/app/.venv/bin/python", "-m", "facerec"]
