"""An answer about where somebody is, was or usually is rests on where they were, and one about a
group's music on who chose it: the full answers of the tools, and where a relay may take them."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from nora.agent.tool_deps import LocationDeps
from nora.agent.whereis import Circle
from nora.domain.lineage import PRESENCE, Lineage, LineageEntry, message
from nora.domain.models import PersonRef
from nora.domain.presence import PresenceFix, SavedPlace, WireState
from nora.location.domain.saved_places import UnitPlace
from nora.memory import looked_up
from tests.test_location_query import (
    MILES_PLACE,
    RHYTHM_BINS,
    TRIPS,
    _FakeMobilityWithHistory,
)
from tests.unit.test_before_sending import ANNA, BEN, CARL, FRIENDS, GAMES, G, _pass
from tests.unit.test_routine_read import GYM, HK, HOME, PLACES, _stay
from tests.unit.test_tools_ask_clearance import NOW, Tools
from tests.unit.test_tools_say_their_sources import _noted

CIRCLE = Circle("circle", frozenset({ANNA, BEN}), (PersonRef(ANNA, "Anna"), PersonRef(BEN, "Ben")))
_MS = int(NOW.timestamp() * 1000)
STAY = {"started_ts": _MS - 7_200_000, "ended_ts": _MS - 3_600_000, "lat": 22.4, "lng": 114.1,
        "place_kind": "home", "place_label": "Home", "place_saved": True}
THURSDAY = {"date": "2026-01-08", "from_hour": 22, "to_hour": 6}


class _Presence:
    """Everybody was seen a minute ago; the circle saved one place, elsewhere."""

    async def latest_fix(self, *, circle_id: str, person_id: str, **_: Any) -> PresenceFix:
        return PresenceFix(circle_id, person_id, _MS - 60_000, 22.3, 114.17, WireState.LIVE,
                           _MS - 60_000)

    async def window(self, **_: Any) -> list[PresenceFix]:
        return []

    async def places_for(self, *, circle_id: str, **_: Any) -> list[SavedPlace]:
        return [SavedPlace(circle_id=circle_id, place_id="p", name="The Den", lat=9.0, lng=9.0,
                           updated_ms=0)]


def _world(*, location: Any = (FRIENDS, GAMES), **held: Any) -> Tools:
    world = Tools(location=location)
    monday = datetime(2025, 11, 17, tzinfo=HK)
    nights = [_stay(monday + timedelta(days=day), *stay) for day in range(42)
              for stay in ((12, 18.5, GYM), (19, 31, HOME))]
    trips = {**TRIPS, "trips": [
        {**TRIPS["trips"][0], "started_ts": _MS - 3_600_000, "ended_ts": _MS - 1_800_000}]}
    world.whereabouts = LocationDeps(**{
        "presence_source": _Presence(), "presence_circles": (CIRCLE,),
        "mobility": _FakeMobilityWithHistory(
            history=nights, derived_places=PLACES, places=[MILES_PLACE], rhythm=RHYTHM_BINS,
            trips=trips, stays=[STAY]),
        **held})
    return world


ABOUT_ANNA: list[tuple[str, dict[str, Any]]] = [
    ("location_read", {"person": "Anna"}),
    *(("location_query", {"what": what, "name": "Anna"})
      for what in ("day", "places", "rhythm", "routes")),
    ("routine_read", {**THURSDAY, "name": "Anna"}),
    ("routine_read", {**THURSDAY, "name": "Anna", "from_hour": 18, "what": "arrival"}),
]


@pytest.mark.parametrize(("tool", "asked"), ABOUT_ANNA)
async def test_what_is_told_of_somebodys_whereabouts_rests_on_where_they_were(tool, asked) -> None:
    answer, entries, untold = await _noted(_world().at(GAMES)[tool], **asked)
    assert answer["status"] == "ok", answer
    assert (entries, untold) == ({message(G), LineageEntry(PRESENCE, ANNA)}, False)


@pytest.mark.parametrize(("tool", "asked"), [
    ("location_query", {"what": "places"}), ("routine_read", THURSDAY)])
async def test_an_answer_about_everybody_here_rests_on_each_of_them(tool, asked) -> None:
    answer, entries, untold = await _noted(_world().at(GAMES)[tool], **asked)
    assert {row["person"] for row in answer["people"]} == {"Anna", "Ben"}
    assert (entries, untold) == (
        {message(G), LineageEntry(PRESENCE, ANNA), LineageEntry(PRESENCE, BEN)}, False)


@pytest.mark.parametrize(("tool", "asked"), ABOUT_ANNA)
async def test_whom_nobody_may_be_told_of_leaves_no_trace(tool, asked) -> None:
    named = "person" if "person" in asked else "name"
    for world, who in ((_world(), "Carl"), (_world(), "Nobody"), (_world(location=()), "Anna")):
        answer, entries, untold = await _noted(world.at(GAMES)[tool], **{**asked, named: who})
        assert answer["status"] in ("not_found", "unavailable", "refused"), answer
        assert (entries, untold) == ({message(G)}, False)


@pytest.mark.parametrize(("tool", "asked"), ABOUT_ANNA)
async def test_whereabouts_are_passed_on_only_where_everybody_may_know_them(tool, asked) -> None:
    """The question a relay asks of the room it goes to."""

    async def goes(world: Tools) -> str:
        with _pass():
            assert (await world.ask(GAMES, tool, **asked))["status"] == "ok"
            found = looked_up({G})
            assert isinstance(found, Lineage)
            return str(await world.sending.there("signal", FRIENDS, found))

    both, games = _world(), _world(location={GAMES})
    for world in (both, games):  # Sending reads who shares, and where, as the tools do.
        world.sending._readers.lineage = world.lineage()
    assert (await goes(both), await goes(games)) == ("open", "closed")
    both.leaves(ANNA, FRIENDS)
    assert await goes(both) == "closed", "she is in Friends no more"


SAVED = UnitPlace(id="s", unit="unit", name="The Pier", lat=1.0, lng=1.0, radius_m=75.0, note=None,
                  saved_by=CARL, revision=1, saved_at=NOW - timedelta(days=1))


async def test_a_list_of_places_is_not_known_to_be_from_anybody_and_an_empty_one_is_from_nobody(
) -> None:
    async def saved(_unit: str) -> tuple[UnitPlace, ...]:
        return (SAVED,)

    for held, name in (({"unit_places": saved, "presence_circles": ()}, "The Pier"),
                       ({}, "The Den")):
        answer, _, untold = await _noted(_world(**held).at(GAMES)["place_list"])
        assert (answer["status"], name in str(answer), untold) == ("ok", True, True)
    empty = _world(location=())
    answer, entries, untold = await _noted(empty.at(GAMES)["place_list"])
    assert answer["names"] == [] and (entries, untold) == ({message(G)}, False)
