#!/usr/bin/env bash
set -euo pipefail

sudo apt-get update

candidate="$(apt-cache policy redis-server | awk '/Candidate:/ {print $2; exit}')"
if [[ -z "$candidate" || "$candidate" == "(none)" ]]; then
  echo "redis-server has no installation candidate; enabling Ubuntu universe."
  sudo add-apt-repository -y universe
  sudo apt-get update
fi

for attempt in 1 2 3; do
  if sudo apt-get install -y redis-server; then
    exit 0
  fi
  if ((attempt < 3)); then
    echo "redis-server installation failed on attempt ${attempt}; retrying after 5 seconds."
    sleep 5
  fi
done

echo "redis-server could not be installed after 3 attempts." >&2
exit 1
