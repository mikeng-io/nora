"""What a live pass is given of its person's last day, by the real scoped readers."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import asyncio
from datetime import timedelta

from nora.memory import AnchorItem, CalledInput
from nora.memory.adapters import pass_assembly
from tests.infra.test_pass_anchors import NOW, SCOPE, pointers
from tests.infra.test_pass_assembly import _assembler, _elements, _floor
from tests.infra.test_retrieval_scope import (
    AT,
    OTHER,
    PERSON,
    scenario,  # noqa: F401
)


async def _live(scenario):
    await pointers(scenario)
    return CalledInput(AnchorItem(None, "(calls you)", (PERSON,)))


async def test_a_live_pass_shows_what_is_remembered_of_its_person_since_yesterday(scenario):
    data = await _live(scenario)
    midnight = NOW.replace(hour=0) - timedelta(days=1)
    for key, person, at in (("yesterday", PERSON, midnight),
                            ("before", PERSON, midnight - timedelta(minutes=1)),
                            ("of-another", OTHER, AT)):
        await scenario.claim(key, identities=[person], asserted_at=at)
    context = await _assembler(scenario).assemble("live", data, _floor(), SCOPE, NOW)
    lately = _elements(context).find("since_yesterday")
    assert lately.get("status") is None and "yesterday" in lately.text
    assert "before" not in lately.text and "of-another" not in lately.text
    assert "yesterday" in context.shown
    called = await _assembler(scenario).assemble("called", data, _floor(), SCOPE, NOW)
    assert _elements(called).find("since_yesterday") is None


async def test_a_last_day_that_does_not_fit_or_is_not_read_says_so_and_costs_only_itself(
    scenario, monkeypatch,
):
    data = await _live(scenario)
    for number in range(20):
        await scenario.claim(f"claim-{number}", identities=[PERSON])
    assembler = _assembler(scenario)

    async def read():
        found = _elements(await assembler.assemble("live", data, _floor(), SCOPE, NOW))
        return found.find("since_yesterday"), found.find("profiles")

    lately, _ = await read()
    assert (lately.get("status"), lately.get("limit")) == ("partial", "rows")

    async def endless(*_args, **_kwargs):
        await asyncio.Event().wait()

    # The pass itself waits for ever here, so only the block's own limit can end the read.
    monkeypatch.setattr(assembler._retrieval, "search", endless)
    monkeypatch.setattr(pass_assembly, "RETRIEVAL_TIMEOUT_SECONDS", 4)
    lately, profiles = await asyncio.wait_for(read(), 30)
    assert (lately.get("status"), lately.get("cause")) == ("unavailable", "graph_read_timeout")
    assert profiles.get("status") != "unavailable"
