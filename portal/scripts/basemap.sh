#!/usr/bin/env bash
# Fetches the self-hosted basemap into public/basemap/: a Hong Kong extract of the
# Protomaps OpenStreetMap build, and the fonts and sprites its style names. The portal
# serves all of it from its own origin, so no map provider sees who looks where.
# Needs the go-pmtiles command (`pmtiles`) on PATH, or Docker.
set -euo pipefail

BUILD=20261221
ASSETS=028c18f713baecad011301ff7a69acc39bcc2ae7
BBOX=114.10,22.24,114.23,22.32

cd "$(dirname "$0")/.."
out=public/basemap
mkdir -p "$out"

if command -v pmtiles >/dev/null; then
  pmtiles extract "https://build.protomaps.com/$BUILD.pmtiles" "$out/hongkong.pmtiles" --bbox="$BBOX" --maxzoom=15
else
  docker run --rm -v "$PWD/$out:/out" protomaps/go-pmtiles \
    extract "https://build.protomaps.com/$BUILD.pmtiles" /out/hongkong.pmtiles --bbox="$BBOX" --maxzoom=15
fi

work=$(mktemp -d)
git clone --quiet --filter=blob:none --no-checkout https://github.com/protomaps/basemaps-assets.git "$work"
git -C "$work" sparse-checkout set sprites/v4 "fonts/Noto Sans Regular" "fonts/Noto Sans Medium" "fonts/Noto Sans Italic"
git -C "$work" checkout --quiet "$ASSETS"
mkdir -p "$out/fonts" "$out/sprites"
cp -R "$work/fonts/." "$out/fonts/"
cp "$work"/sprites/v4/light* "$work"/sprites/v4/dark* "$out/sprites/"
echo "basemap ready in $out"
