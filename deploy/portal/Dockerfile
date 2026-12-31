# The portal's files and the Caddy that sends them. The context is the repository's root, because
# the app takes its emblem from assets/ and its version from the release manifest.
FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6 AS map
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/protomaps/go-pmtiles:v1.31.2@sha256:06574f01f55a78f78f887bc7ebf729a5c093c0d6e17d9876300cfcb0758b59d3 /go-pmtiles /usr/local/bin/pmtiles
WORKDIR /portal
# The city whose streets and hills the map holds, as west,south,east,north. Empty: the outline of
# the world alone.
ARG BASEMAP_BBOX=""
# Fetched again only when this script or the box changes: the publisher keeps the layer in its cache.
COPY portal/scripts/basemap.sh scripts/
RUN scripts/basemap.sh "$BASEMAP_BBOX"

FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6 AS app
WORKDIR /nora/portal
COPY portal/package.json portal/package-lock.json ./
RUN npm ci
COPY .release-please-manifest.json /nora/
COPY assets/nora-emblem.svg assets/nora-emblem-small.svg /nora/assets/
COPY portal/ ./
COPY deploy/portal/Caddyfile /nora/deploy/portal/
# The build is told which map is beside it.
COPY --from=map /portal/public/basemap/area.json public/basemap/
# Without this the app shows invented people.
ENV VITE_NORA_DATA=api
# A checkout under a strict umask gives files that only their owner can read, and Caddy is another.
RUN npm run build && chmod -R a+rX dist

FROM caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
COPY --chmod=644 deploy/portal/Caddyfile deploy/portal/issuer.caddy deploy/portal/issuer-host.caddy /etc/caddy/
COPY --from=map /portal/public/basemap /srv/basemap
COPY --from=app /nora/portal/dist /srv
USER 65532:65532
EXPOSE 8080
