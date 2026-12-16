FROM node:24-trixie-slim@sha256:dba4ec110a0d6a2f5c030319586a231e634325e344b80577e25f9cbf303aa6f7
WORKDIR /app
ARG NORA_VERSION=""
ENV OTEL_SERVICE_VERSION=${NORA_VERSION}
# curl is load-bearing, not decoration: node:24-trixie-slim ships neither curl nor
# wget, and the compose healthcheck curls /health. Without it the container
# boots but reports unhealthy forever (design 01; review B1).
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY *.js ./
ENV NORA_BRIDGE_SESSION_DIR=/app/session
# Non-root, matching every other container in this compose project (M-1).
USER node
EXPOSE 18081
CMD ["node", "bridge.js", "--port", "18081", "--session", "/app/session"]
