#!/usr/bin/env bash
# Fetches the self-hosted map into public/basemap/: one city cut from the Protomaps build of
# OpenStreetMap, the heights of its hills, and the letters its names are set in. The portal
# serves all of it from its own origin, so no map provider sees who looks where.
#   scripts/basemap.sh [west,south,east,north]
# Another city is another box. Needs the go-pmtiles command (`pmtiles`) on PATH, or Docker.
set -euo pipefail

BOX=${1:-114.04,22.18,114.30,22.39}
BUILD=20261221
ASSETS=028c18f713baecad011301ff7a69acc39bcc2ae7
HILLS=https://s3.amazonaws.com/elevation-tiles-prod/terrarium

cd "$(dirname "$0")/.."
out=public/basemap
mkdir -p "$out/fonts"

city="https://build.protomaps.com/$BUILD.pmtiles"
if command -v pmtiles >/dev/null; then
  pmtiles extract "$city" "$out/city.pmtiles" --bbox="$BOX" --maxzoom=15
else
  docker run --rm -v "$PWD/$out:/out" protomaps/go-pmtiles extract "$city" /out/city.pmtiles --bbox="$BOX" --maxzoom=15
fi

awk -v box="$BOX" 'BEGIN {
  split(box, b, ","); pi = atan2(0, -1)
  for (z = 9; z <= 13; z++) {
    n = 2 ^ z
    for (x = int((b[1] + 180) / 360 * n); x <= int((b[3] + 180) / 360 * n); x++)
      for (y = row(b[4]); y <= row(b[2]); y++) print z "/" x "/" y ".png"
  }
}
function row(lat, r) { r = lat * pi / 180; return int((1 - log(sin(r) / cos(r) + 1 / cos(r)) / pi) / 2 * n) }' |
  xargs -P 8 -I '{}' curl -fsS --retry 3 --create-dirs -o "$out/terrain/{}" "$HILLS/{}"

work=$(mktemp -d)
git clone --quiet --filter=blob:none --no-checkout https://github.com/protomaps/basemaps-assets.git "$work"
git -C "$work" sparse-checkout set "fonts/Noto Sans Medium" "fonts/Noto Sans Italic"
git -C "$work" checkout --quiet "$ASSETS"
cp -R "$work/fonts/." "$out/fonts/"
echo "the map is ready in $out"
