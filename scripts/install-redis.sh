#!/usr/bin/env bash
# From a pinned image, of the version our compose file runs: a package server that is slow or down
# holds no machine up.
set -euo pipefail

image="$(python3 -m scripts.ci_images ref redis:7.4-bookworm)"
docker pull --quiet "$image"
container="$(docker create "$image")"
sudo docker cp "$container:/usr/local/bin/redis-server" /usr/local/bin/redis-server
docker rm "$container"
redis-server --version
