"""Rebuilds `nora_hk/transit/rail_lines.json`, the MTR's lines with their stations and track, from
OpenStreetMap (ODbL): `uv run python plugins/hk/scripts/rail_lines.py`. Nothing is sent but the
fixed question below."""

from __future__ import annotations

import json
import math
import sys
import urllib.parse
import urllib.request
from itertools import pairwise
from pathlib import Path
from typing import Any

OVERPASS = "https://overpass-api.de/api/interpreter"
OUT = Path(__file__).parents[1] / "nora_hk/transit/rail_lines.json"
#: How far the drawn track may lie from OpenStreetMap's, in metres.
TOLERANCE_M = 12.0
#: The route relation of each service, one direction of it, with its name and a speed
#: between stations in km/h. The speed is an estimate, for a stop of 35 s at each station.
SERVICES = (
    (5317238, "Airport Express", "機場快綫", "机场快线", 95),
    (4709540, "Disneyland Resort Line", "迪士尼綫", "迪士尼线", 60),
    (4248590, "East Rail Line", "東鐵綫", "东铁线", 60),
    (4248589, "East Rail Line", "東鐵綫", "东铁线", 60),
    (4432665, "Island Line", "港島綫", "港岛线", 55),
    (272125, "Kwun Tong Line", "觀塘綫", "观塘线", 55),
    (6827211, "South Island Line", "南港島綫", "南港岛线", 55),
    (5317706, "Tung Chung Line", "東涌綫", "东涌线", 75),
    (9736611, "Tseung Kwan O Line", "將軍澳綫", "将军澳线", 55),
    (13352938, "Tseung Kwan O Line", "將軍澳綫", "将军澳线", 55),
    (6102298, "Tuen Ma Line", "屯馬綫", "屯马线", 60),
    (269669, "Tsuen Wan Line", "荃灣綫", "荃湾线", 55),
)
#: Of the characters in the stations' names, those that simplified Chinese writes otherwise.
SIMPLIFIED = str.maketrans(
    "啟圍堅場學寶將島嶺廟徑恆會東樂機灣烏營環興臺茘藍覽觀調車軍運銅錦鐘鑼鑽長門馬魚鰂黃龍頭顯館紅羅奧園硤盤窩",
    "启围坚场学宝将岛岭庙径恒会东乐机湾乌营环兴台荔蓝览观调车军运铜锦钟锣钻长门马鱼鲗黄龙头显馆红罗奥园硖盘窝")

Point = tuple[float, float]


def _fetch(question: str) -> bytes:
    asked = urllib.request.Request(
        OVERPASS, data=urllib.parse.urlencode({"data": question}).encode(),
        headers={"User-Agent": "rail-lines/1.0"})
    with urllib.request.urlopen(asked, timeout=90) as answer:  # noqa: S310
        return bytes(answer.read())


def _metres(a: Point, b: Point) -> float:
    return math.hypot((a[0] - b[0]) * 111_320,
                      (a[1] - b[1]) * 111_320 * math.cos(math.radians(a[0])))


def _track(ways: list[list[Point]]) -> list[Point]:
    """The relation's ways as one line, each turned to follow the one before."""
    line = ways[0]
    if min(_metres(line[0], end) for end in (ways[1][0], ways[1][-1])) < min(
            _metres(line[-1], end) for end in (ways[1][0], ways[1][-1])):
        line = line[::-1]
    for way in ways[1:]:
        way = way if _metres(line[-1], way[0]) <= _metres(line[-1], way[-1]) else way[::-1]
        if _metres(line[-1], way[0]) > 2:
            raise ValueError(f"a break of {_metres(line[-1], way[0]):.0f} m in the track")
        line = line + way[1:]
    return line


def _thinned(line: list[Point]) -> list[Point]:
    """Douglas and Peucker: no point left out lies further than the tolerance from the line."""
    if len(line) < 3:
        return line
    (ay, ax), (by, bx), east = line[0], line[-1], math.cos(math.radians(line[0][0]))

    def off(p: Point) -> float:
        dx, dy = (bx - ax) * east, by - ay
        px, py = (p[1] - ax) * east, p[0] - ay
        u = max(0.0, min(1.0, (px * dx + py * dy) / (dx * dx + dy * dy or 1)))
        return math.hypot(px - u * dx, py - u * dy) * 111_320

    far = max(range(1, len(line) - 1), key=lambda i: off(line[i]))
    if off(line[far]) <= TOLERANCE_M:
        return [line[0], line[-1]]
    return _thinned(line[:far + 1])[:-1] + _thinned(line[far:])


def _service(relation: dict[str, Any], names: dict[int, str], line: tuple[str, str, str],
             kmh: int) -> dict[str, Any]:
    ways = [[(p["lat"], p["lon"]) for p in m["geometry"]] for m in relation["members"]
            if m["type"] == "way" and m["role"] == ""]
    track = _track(ways)
    stops = [(names[m["ref"]], (m["lat"], m["lon"]))
             for m in relation["members"] if m["type"] == "node" and "stop" in m["role"]]
    at = [min(range(len(track)), key=lambda i: _metres(track[i], spot)) for _, spot in stops]
    if at != sorted(set(at)) or any(
            _metres(track[i], spot) > 60 for i, (_, spot) in zip(at, stops, strict=True)):
        raise ValueError(f"the stations of the {line[0]} do not follow its track")
    rounded = [(round(a, 5), round(b, 5)) for a, b in track]
    return {
        "name": dict(zip(("en", "zh-Hant", "zh-Hans"), line, strict=True)),
        "colour": relation["tags"]["colour"].lower(), "kmh": kmh,
        "stops": [key for key, _ in stops],
        "ways": [_thinned(rounded[a:b + 1]) for a, b in pairwise(at)],
    }


def main() -> int:
    ids = ",".join(str(relation) for relation, *_ in SERVICES)
    found = json.loads(_fetch(
        f"[out:json][timeout:80];relation(id:{ids});out geom;node(r);out tags;"))["elements"]
    relations = {e["id"]: e for e in found if e["type"] == "relation"}
    # A station's name is its key: each line has a stop of its own in it.
    names = {e["id"]: e["tags"]["name:zh"] for e in found
             if e["type"] == "node" and "name:zh" in e.get("tags", {})}
    english = {e["tags"]["name:zh"]: e["tags"]["name:en"] for e in found
               if e["type"] == "node" and {"name:zh", "name:en"} <= e.get("tags", {}).keys()}
    lines = [_service(relations[relation], names, (en, hant, hans), kmh)
             for relation, en, hant, hans, kmh in SERVICES]
    used = {key for line in lines for key in line["stops"]}
    stations = {key: {"en": english[key], "zh-Hant": key, "zh-Hans": key.translate(SIMPLIFIED)}
                for key in sorted(used)}
    head = json.dumps({
        "source": "© OpenStreetMap contributors, ODbL 1.0 (openstreetmap.org/copyright). "
                  "Rebuilt by plugins/hk/scripts/rail_lines.py.",
        "stations": stations}, ensure_ascii=False, separators=(",", ":"))
    body = ",\n".join(json.dumps(line, ensure_ascii=False, separators=(",", ":"))
                      for line in lines)
    OUT.write_text(f'{head[:-1]},"lines":[\n{body}\n]}}\n', encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
