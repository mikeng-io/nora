#!/usr/bin/env bash
# What a machine of backend tests needs. No part uses another, so it waits only for the slowest.
set -euo pipefail

twice() {
  # A registry drops a connection now and then, and one lost download held a release back.
  "$@" || { echo "once more: $*"; sleep 5; "$@"; }
}

drawing() {
  # Ubuntu's server is slow now and then, so only the machine whose tests draw a chart asks it.
  local found=0
  if [ -n "${SHARDS:-}" ]; then
    jq -e --argjson shard "$SHARD" '.[$shard] | index("tests/unit/test_nora_render.py")' \
      <<< "$SHARDS" > /dev/null || found=$?
  fi
  [ "$found" -ne 1 ] || return 0  # Any other status is an error, and no answer.
  bash scripts/ci-apt-baseline.sh
  sudo apt-get install -y --no-install-recommends librsvg2-bin
}

media() {
  # A static build of the release Debian ships in our images; .github/ci-images.txt pins its bytes.
  local image container tool
  image="$(python3 -m scripts.ci_images ref mwader/static-ffmpeg:7.1.1)"
  twice docker pull --quiet "$image"
  container="$(docker create "$image")"
  for tool in ffmpeg ffprobe; do
    sudo docker cp "$container:/$tool" "/usr/local/bin/$tool"
    "$tool" -version | sed -n 1p
  done
  docker rm "$container"
}

browser() {
  # The runner image has Chromium's libraries; --with-deps only re-fetches them through a slow mirror.
  bash scripts/ci-chromium.sh
}

ory() {
  local compose=(docker compose -p nora-ory-contract -f deploy/ory/compose.yaml)
  twice "${compose[@]}" pull --quiet
  "${compose[@]}" up -d --wait --wait-timeout 90
}

images() {
  # Nearly every machine needs them. Fetched here, a lost download is not a red test.
  local image
  for image in $(grep -oE '^(pgvector|rustfs)/[^@]+' .github/ci-images.txt); do
    image="$(python3 -m scripts.ci_images ref "$image")"
    twice docker pull --quiet "$image"
  done
}

names=(drawing browser ory media images)
pids=()
for name in "${names[@]}"; do
  # Each line is printed as it comes, so a part that hangs still shows how far it got.
  bash -euo pipefail -c "$(declare -f twice "$name"); $name" 2>&1 | sed -u "s/^/$name | /" &
  pids+=("$!")
done

failed=0
for index in "${!pids[@]}"; do
  wait "${pids[$index]}" || { echo "${names[$index]} | FAILED"; failed=1; }
done
exit "$failed"
