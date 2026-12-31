#!/usr/bin/env bash
# Fetches the self-hosted map into public/basemap/: the outline of the world from the Protomaps
# build of OpenStreetMap and the letters its names are set in; with a box, also one city cut from
# it and the heights of its hills. The portal serves all of it from its own origin, so no map
# provider sees who looks where.
# It lies in a folder named after what is in it, which area.json tells the build, so that each file
# can be kept for good. Tiles and letters end in .bin because Cloudflare keeps only endings it knows.
#   scripts/basemap.sh [west,south,east,north]
# Inside the box there is everything down to each building; outside it, the outline of the world.
# With no box, or an empty one, there is the outline alone, and area.json says so with an empty
# box. Another city is another box. Needs the go-pmtiles command (`pmtiles`) on PATH, or Docker.
set -euo pipefail

BOX=${1:-}
OUTLINE=5
# Protomaps deletes a daily build after about a week, so none can be named here: the newest is taken.
BUILDS=https://build-metadata.protomaps.dev/builds.json
ASSETS=028c18f713baecad011301ff7a69acc39bcc2ae7
HILLS=https://s3.amazonaws.com/elevation-tiles-prod/terrarium

cd "$(dirname "$0")/.."
out=public/basemap
work=$(mktemp -d)
new="$work/new"
mkdir -p "$new/fonts"

if command -v pmtiles >/dev/null; then
  tiles() { (cd "$work" && pmtiles "$@"); }
else
  tiles() { docker run --rm -v "$work:/work" -w /work protomaps/go-pmtiles "$@"; }
fi
build=$(curl -fsS --retry 3 "$BUILDS" | grep -oE '[0-9]{8}\.pmtiles' | sort | tail -n 1)
planet="https://build.protomaps.com/$build"
tiles extract "$planet" world.pmtiles --maxzoom="$OUTLINE"
if [ -n "$BOX" ]; then
  tiles extract "$planet" detail.pmtiles --bbox="$BOX" --minzoom=$((OUTLINE + 1)) --maxzoom=15
  tiles merge world.pmtiles detail.pmtiles city.pmtiles
  mv "$work/city.pmtiles" "$new/city.bin"

  awk -v box="$BOX" 'BEGIN {
    split(box, b, ","); pi = atan2(0, -1)
    for (z = 9; z <= 13; z++) {
      n = 2 ^ z
      for (x = int((b[1] + 180) / 360 * n); x <= int((b[3] + 180) / 360 * n); x++)
        for (y = row(b[4]); y <= row(b[2]); y++) print z "/" x "/" y ".png"
    }
  }
  function row(lat, r) { r = lat * pi / 180; return int((1 - log(sin(r) / cos(r) + 1 / cos(r)) / pi) / 2 * n) }' |
    xargs -P 8 -I '{}' curl -fsS --retry 3 --create-dirs -o "$new/terrain/{}" "$HILLS/{}"
else
  mv "$work/world.pmtiles" "$new/city.bin"
fi

letters="$work/letters"
git clone --quiet --filter=blob:none --no-checkout https://github.com/protomaps/basemaps-assets.git "$letters"
git -C "$letters" sparse-checkout set "fonts/Noto Sans Medium" "fonts/Noto Sans Italic"
git -C "$letters" checkout --quiet "$ASSETS"
cp -R "$letters/fonts/." "$new/fonts/"
find "$new/fonts" -name '*.pbf' -exec sh -c 'mv "$1" "${1%.pbf}.bin"' _ {} \;

at=$(cd "$new" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -c1-12)
rm -rf "$out"
mkdir -p "$out"
mv "$new" "$out/$at"
echo "{ \"at\": \"$at\", \"detail\": [${BOX:-0,0,0,0}] }" >"$out/area.json"
# curl makes its folders private, and the file server reads them as nobody.
chmod -R a+rX "$out"
echo "the map is ready in $out"
