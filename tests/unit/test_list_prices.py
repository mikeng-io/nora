"""The list prices a release ships, and which of them a provider's spelling of a model means."""

from __future__ import annotations

from decimal import Decimal

import pytest

from nora.domain.model_names import same_model
from nora.infra.list_prices import list_prices
from scripts.list_prices import MAKERS, prices

PRICED = {"gpt-4o", "gpt-4o-2024-05-13", "MiniMax-M4", "mini-2025-01-01", "mini-2026-01-01",
          "lone-20260101", "own/plan"}


@pytest.mark.parametrize(("name", "meant"), [
    ("gpt-4o", "gpt-4o"),
    ("openai/gpt-4o-2024-05-13", "gpt-4o-2024-05-13"),
    ("gpt-4o-2024-11-20", "gpt-4o"),
    ("azure/gpt-4o@eu", "gpt-4o"),
    ("gpt-4o-us-east-1", "gpt-4o"),
    ("minimax/minimax-m4", "MiniMax-M4"),
    ("lone", "lone-20260101"),
    ("own/plan", "own/plan"),
    # A likeness is no match, nor is one of two, nor what is priced for one maker alone.
    ("gpt-4o-mini", None), ("gpt-4", None), ("gpt-4o-us-spot", None), ("mini", None),
    ("plan", None), ("other/plan", None),
])
def test_a_name_means_the_same_model_or_none(name, meant):
    assert same_model(name, PRICED) == meant


def _listed(cost, *, output=("text",), of=None):
    return {"cost": cost, "modalities": {"output": list(output)},
            **({"canonical_model_id": of} if of else {})}


def test_only_a_makers_own_price_that_holds_for_every_token_is_shipped():
    one = {"input": 2, "output": 10}
    providers = {provider: {"models": {}} for provider in MAKERS}
    providers["zai"]["models"] = {"glm": _listed(one, of="zhipuai/glm")}
    providers["openai"]["models"] = {
        "alias": _listed({**one, "cache_read": 0.2, "tiers": [{"input": 4}]}, of="openai/full"),
        "free": _listed({"input": 0, "output": 0}), "unknown": _listed(None),
        "voice": _listed({**one, "output_audio": 40}), "brush": _listed(one, output=("image",))}
    providers["alibaba"]["models"] = {"glm": _listed({"input": 9, "output": 9}, of="zhipuai/glm")}
    cached = {**one, "cached": 0.2}
    assert prices(providers) == {"alias": cached, "full": cached, "glm": one}


def test_the_shipped_file_is_read_exactly():
    shipped = {price.model: price for price in list_prices()}
    assert len(shipped) > 100
    assert all(price.currency == "USD" and 0 <= price.cached <= price.input for price in
               shipped.values())
    assert all(isinstance(price.output, Decimal) for price in shipped.values())
