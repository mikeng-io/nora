#!/usr/bin/env bash
# What a machine of backend tests needs. No part uses another, so it waits only for the slowest.
set -euo pipefail

logs="$(mktemp -d)"
pids=()
names=()

part() {
  local name="$1"
  shift
  "$@" > "$logs/$name" 2>&1 &
  pids+=("$!")
  names+=("$name")
}

redis() {
  bash scripts/ci-apt-baseline.sh
  bash scripts/install-redis.sh
}

browser() {
  npm ci --prefix app
  # The runner image has Chromium's libraries; --with-deps only re-fetches them through a slow mirror.
  npm exec --prefix app -- playwright install chromium
}

ory() {
  docker compose -p nora-ory-contract -f deploy/ory/compose.yaml up -d --wait --wait-timeout 90
}

for name in redis browser ory; do
  part "$name" bash -euo pipefail -c "$(declare -f "$name"); $name"
done

failed=0
for index in "${!pids[@]}"; do
  wait "${pids[$index]}" && result=ready || { result=FAILED; failed=1; }
  echo "::group::${names[$index]}: $result"
  cat "$logs/${names[$index]}"
  echo "::endgroup::"
done
exit "$failed"
