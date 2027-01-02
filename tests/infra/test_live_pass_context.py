"""What a live pass is given of its person's last day, by the real scoped readers."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from nora.memory import AnchorItem, CalledInput
from nora.memory.adapters import pass_assembly
from tests.builders import HONG_KONG
from tests.infra.test_pass_anchors import NOW, SCOPE, pointers
from tests.infra.test_pass_assembly import _assembler, _elements, _floor
from tests.infra.test_retrieval_scope import (
    AT,
    OTHER,
    OTHER_ROOM,
    PERSON,
    scenario,  # noqa: F401
    write_edge,
)

BERLIN = ZoneInfo("Europe/Berlin")


async def _live(scenario):
    await pointers(scenario)
    return CalledInput(AnchorItem(None, "(calls you)", (PERSON,)))


@pytest.mark.parametrize(("zone", "now", "midnight"), [
    (HONG_KONG, NOW, datetime(2026, 10, 31, tzinfo=HONG_KONG)),
    # The clock went back an hour after that midnight: the offset of this noon is not its own.
    (BERLIN, datetime(2026, 10, 25, 12, tzinfo=timezone(timedelta(hours=1))),
     datetime(2026, 10, 23, 22, tzinfo=UTC)),
])
async def test_a_live_pass_shows_what_its_person_may_know_since_yesterday(
    scenario, zone, now, midnight,
):
    data = await _live(scenario)
    await scenario.claim("theirs", identities=[PERSON], asserted_at=midnight)
    await scenario.claim("of-another", identities=[OTHER], asserted_at=now)
    await scenario.exchange("among-others", "Fixture talk", person=OTHER, at=now)
    await scenario.claim("before", identities=[PERSON],
                         asserted_at=midnight - timedelta(minutes=1))
    await scenario.claim("elsewhere", asserted_at=now, origin_room=f"signal:{OTHER_ROOM}")
    context = await _assembler(scenario, zone).assemble(
        "live", data, _floor(), SCOPE, now)
    lately = _elements(context).find("connected_records")
    assert lately.get("status") is None
    for told in ("theirs", "of-another", "Fixture talk"):
        assert told in lately.text
    assert "before" not in lately.text and "elsewhere" not in lately.text
    assert {"theirs", "of-another", "among-others"} <= context.shown


async def test_her_claims_about_herself_take_no_place_where_they_are_not_shown(scenario):
    data = await _live(scenario)
    for number in range(20):
        await scenario.claim(f"herself-{number}")
        await write_edge(scenario, f"herself-{number}", "nora-pointer", "about")
    await scenario.claim("of-them", asserted_at=AT - timedelta(days=3))
    await write_edge(scenario, "of-them", "person-here", "about")
    hidden = replace(SCOPE, show_nora_profile=False)
    profiles = _elements(await _assembler(scenario).assemble(
        "live", data, _floor(), hidden, NOW)).find("profiles")
    assert profiles.get("status") is None
    assert "of-them" in "".join(profiles.itertext()) and "herself" not in "".join(
        profiles.itertext())


async def test_a_last_day_that_does_not_fit_or_is_not_read_says_so_and_costs_only_itself(
    scenario, monkeypatch,
):
    data = await _live(scenario)
    for number in range(20):
        await scenario.claim(f"claim-{number}", identities=[PERSON])
    assembler = _assembler(scenario)

    async def read():
        found = _elements(await assembler.assemble("live", data, _floor(), SCOPE, NOW))
        return found.find("connected_records"), found.find("profiles")

    lately, _ = await read()
    assert (lately.get("status"), lately.get("limit")) == (None, "rows")

    async def endless(*_args, **_kwargs):
        await asyncio.Event().wait()

    # The pass itself waits for ever here, so only the block's own limit can end the read.
    monkeypatch.setattr(assembler._retrieval, "search", endless)
    monkeypatch.setattr(pass_assembly, "RETRIEVAL_TIMEOUT_SECONDS", 1.2)
    lately, profiles = await asyncio.wait_for(read(), 60)
    assert (lately.get("status"), lately.get("cause")) == ("unavailable", "graph_read_timeout")
    assert profiles.get("status") != "unavailable"
