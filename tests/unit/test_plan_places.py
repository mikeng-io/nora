"""Where a plan takes place: as its writer names it, kept through revisions, beside an event."""

from datetime import UTC, datetime

import pytest

from nora.memory.domain.claim_parts import claim_parts
from nora.memory.domain.events import Event, EventPlace, event_in_span, matter_event
from tests.unit.test_revisions import _revised

HALL = {"name": "Cedar Hall", "search": "Cedar Hall Kyoto"}
FOUND = {**HALL, "looked_up": True, "point": [35.0, 135.7]}


@pytest.mark.parametrize(("said", "names"), [
    ([HALL], [("Cedar Hall", "Cedar Hall Kyoto")]),
    ([{"name": "Ada's"}, {"name": " Cedar  Hall "}, {"name": "cedar hall"}],
     [("Ada's", None), ("Cedar Hall", None)]),
    ([{"name": ""}, {"search": "Kyoto"}, "Cedar Hall", {"name": "x" * 121}], []),
    ("Cedar Hall", []), (None, []),
    ([{"name": f"Place {n}"} for n in range(9)], [(f"Place {n}", None) for n in range(8)]),
], ids=["with its town", "each once", "what does not fit", "no list", "nothing", "eight at most"])
def test_a_place_is_what_it_was_called(said, names):
    places = claim_parts({"places": said}, "situation").places
    assert [(place.name, place.search) for place in places] == names
    assert claim_parts({"places": said}, "fact").places == ()


@pytest.mark.parametrize(("said", "kept"), [
    ({}, [FOUND]),
    ({"valid_from": "2026-10-10T00:00+08:00"}, [FOUND]),
    ({"places": [{"name": "cedar hall"}]}, [FOUND]),
    ({"places": [HALL]}, [FOUND]),
    ({"places": [{"name": "Cedar Hall", "search": "Cedar Hall Osaka"}]},
     [{"name": "Cedar Hall", "search": "Cedar Hall Osaka"}]),
    ({"places": [{"name": "Elm House"}, HALL]}, [{"name": "Elm House"}, FOUND]),
    ({"places": []}, []),
], ids=["not named", "another day", "the same name", "the same search", "another town",
        "one more to choose from", "taken away"])
def test_a_plan_keeps_its_place_and_what_was_found_of_it(said, kept):
    now, _ = _revised("situation", {"places": [FOUND]}, **said)
    assert [place.to_json() for place in now.get("places", ())] == kept


def test_what_the_event_leaves_open_the_plan_says():
    day = datetime(2026, 10, 9, tzinfo=UTC)
    hall = EventPlace.from_json(FOUND)
    plan = event_in_span(day, None, None, "UTC", (hall,))
    assert event_in_span(None, None, None, "UTC", (hall,)) == Event(places=(hall,))
    hour = Event(since=day.replace(hour=19), created_by="ada")
    told = matter_event(hour, plan, (), "UTC")
    assert (told.since, told.places, told.created_by) == (hour.since, (hall,), "ada")
    for said, shown in (("cedar hall", hall), ("Elm House", EventPlace("Elm House"))):
        step = Event(since=hour.since, places=(EventPlace(said),))
        assert matter_event(step, plan, (), "UTC").places == (shown,)
