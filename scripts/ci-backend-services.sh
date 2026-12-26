#!/usr/bin/env bash
# What a machine of backend tests needs. No part uses another, so it waits only for the slowest.
set -euo pipefail

redis() {
  bash scripts/ci-apt-baseline.sh
  bash scripts/install-redis.sh
  # Draws a chart as a picture. One apt at a time, and the line above has read its lists.
  sudo apt-get install -y --no-install-recommends librsvg2-bin
}

media() {
  # A static build of the release Debian ships in our images; .github/ci-images.txt pins its bytes.
  local image container tool
  image="$(python3 -m scripts.ci_images ref mwader/static-ffmpeg:7.1.1)"
  docker pull --quiet "$image"
  container="$(docker create "$image")"
  for tool in ffmpeg ffprobe; do
    sudo docker cp "$container:/$tool" "/usr/local/bin/$tool"
    "$tool" -version | sed -n 1p
  done
  docker rm "$container"
}

browser() {
  npm ci --prefix app
  # The runner image has Chromium's libraries; --with-deps only re-fetches them through a slow mirror.
  npm exec --prefix app -- playwright install chromium
}

ory() {
  docker compose -p nora-ory-contract -f deploy/ory/compose.yaml up -d --wait --wait-timeout 90
}

names=(redis browser ory media)
pids=()
for name in "${names[@]}"; do
  # Each line is printed as it comes, so a part that hangs still shows how far it got.
  bash -euo pipefail -c "$(declare -f "$name"); $name" 2>&1 | sed -u "s/^/$name | /" &
  pids+=("$!")
done

failed=0
for index in "${!pids[@]}"; do
  wait "${pids[$index]}" || { echo "${names[$index]} | FAILED"; failed=1; }
done
exit "$failed"
