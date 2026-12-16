#!/usr/bin/env bash
# Run after the host's environment loader, which may have changed directories.
set -eu
cd -- "${1:?expected checkout path}"
head=$(git rev-parse HEAD)
if [[ "$head" != "${2:?expected commit}" ]]; then
    echo "refusing eval checkout at $head, expected $2" >&2
    exit 1
fi
shift 2
: "${1:?expected command}"
exec "$@"
