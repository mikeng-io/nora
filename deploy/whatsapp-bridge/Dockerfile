FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6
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
