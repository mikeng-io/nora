"""The MTR's railway lines, from the file `scripts/rail_lines.py` rebuilds: the stations in order
and the shape of the track. Its sources and their licence are named in it."""

from __future__ import annotations

import json
from pathlib import Path

from nora.location import RailLine, RailStop

_FILE = Path(__file__).with_name("rail_lines.json")


def rail_lines() -> tuple[RailLine, ...]:
    data = json.loads(_FILE.read_text(encoding="utf-8"))
    names = data["stations"]
    lines = []
    for line in data["lines"]:
        ways = tuple(tuple((lat, lng) for lat, lng in way) for way in line["ways"])
        spots = [way[0] for way in ways] + [ways[-1][-1]]
        lines.append(RailLine(
            name=line["name"], colour=line["colour"], kmh=line["kmh"], ways=ways,
            stops=tuple(RailStop(key, names[key], spot)
                        for key, spot in zip(line["stops"], spots, strict=True))))
    return tuple(lines)
