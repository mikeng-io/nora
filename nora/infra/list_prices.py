"""The makers' own list prices as this release ships them. `scripts/list_prices.py` makes the file;
nothing here asks anybody."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

LIST_PRICES = Path(__file__).with_suffix(".json")


@dataclass(frozen=True, slots=True)
class Price:
    """What a million tokens of a model cost."""

    model: str
    currency: str
    input: Decimal
    cached: Decimal
    output: Decimal


def list_prices() -> tuple[Price, ...]:
    held = json.loads(LIST_PRICES.read_text(encoding="utf-8"),
                      parse_float=Decimal, parse_int=Decimal)
    # Where no price for cached input is listed, it costs what other input does.
    return tuple(
        Price(model, held["currency"], one["input"], one.get("cached", one["input"]), one["output"])
        for model, one in held["prices"].items())
