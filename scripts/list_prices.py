"""Make nora/infra/list_prices.json, the makers' own list prices that a release ships.

    uv run python -m scripts.list_prices

Run it by hand and read the diff: it is the only thing that fetches them.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LIST_PRICES = Path(__file__).resolve().parents[1] / "nora/infra/list_prices.json"
SOURCE = "https://models.dev/api.json"
#: Each maker's own provider entry there, and the maker's name in the ids of its models.
MAKERS = {
    "alibaba": "alibaba", "anthropic": "anthropic", "cohere": "cohere", "deepseek": "deepseek",
    "google": "google", "meta": "meta", "minimax": "minimax", "mistral": "mistral",
    "moonshotai": "moonshotai", "openai": "openai", "stepfun": "stepfun", "xai": "xai",
    "xiaomi": "xiaomi", "zai": "zhipuai",
}
NOTE = (
    "US dollars for a million tokens, from the maker's own entry. Where a price depends on the "
    "length of the context it is the base one, so a long call costs more than this says. Left "
    "out: what a maker resells, a price of nothing, and every model whose pictures, sound or "
    "reasoning have a price of their own, which a count of tokens cannot tell apart.")


def _one_price(model: dict[str, Any]) -> dict[str, float] | None:
    """Its price where one price holds for all its input and one for all its output."""
    cost = model.get("cost") or {}
    if not cost.get("input") and not cost.get("output"):
        return None
    if {"image", "video"} & set(model["modalities"]["output"]):
        return None
    if any(cost.get(own, cost[text]) != cost[text] for own, text in (
            ("input_audio", "input"), ("output_audio", "output"), ("reasoning", "output"))):
        return None
    price = {"input": cost["input"], "output": cost["output"]}
    return price | ({"cached": cost["cache_read"]} if "cache_read" in cost else {})


def prices(providers: dict[str, Any]) -> dict[str, dict[str, float]]:
    """By the maker's name for each model, and by the full name of what an alias stands for."""
    found: dict[str, dict[str, float]] = {}
    full: dict[str, list[dict[str, float]]] = {}
    for provider, maker in MAKERS.items():
        for name, model in providers[provider]["models"].items():
            of, _, full_name = (model.get("canonical_model_id") or f"{maker}/{name}").partition("/")
            if of != maker or (price := _one_price(model)) is None:
                continue
            if name in found:
                raise SystemExit(f"two makers list {name}")
            found[name] = price
            full.setdefault(full_name, []).append(price)
    for name, listed in full.items():
        if name not in found and all(price == listed[0] for price in listed):
            found[name] = listed[0]
    return dict(sorted(found.items()))


def main() -> None:
    request = urllib.request.Request(SOURCE, headers={"User-Agent": "list-prices"})
    with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310 -- a fixed https address
        found = prices(json.load(answer))
    head = {"source": SOURCE, "license": "MIT", "fetched": f"{datetime.now(UTC):%Y-%m-%d}",
            "note": NOTE, "currency": "USD"}
    lines = ",\n".join(
        f"    {json.dumps(name)}: {json.dumps(price)}" for name, price in found.items())
    LIST_PRICES.write_text(
        json.dumps(head, indent=2)[:-2] + ',\n  "prices": {\n' + lines + "\n  }\n}\n",
        encoding="utf-8")
    print(f"{len(found)} prices written to {LIST_PRICES}")


if __name__ == "__main__":
    main()
