"""What a claim is linked to as a place stays with the place, whatever else is found out of it."""

from types import SimpleNamespace

import pytest

from nora.memory.app.events import IntentionEvents
from nora.memory.domain.events import EventPlace, places_from_json
from nora.memory.domain.revisions import _as_found

LINKED = EventPlace("Cedar Hall", town="Kyoto", looked_up=True, entities=("entity:a", "entity:b"))


def test_it_is_stored_and_read_back():
    assert places_from_json([LINKED.to_json()]) == (LINKED,)
    assert "entities" not in EventPlace("Cedar Hall").to_json()


@pytest.mark.parametrize("held, said, kept", [
    (LINKED, EventPlace("“cedar  hall”"), LINKED),
    (EventPlace("Cedar Hall", entities=("entity:a",)), EventPlace("Cedar Hall", town="Kyoto"),
     EventPlace("Cedar Hall", town="Kyoto", entities=("entity:a",))),
    (LINKED, EventPlace("Cedar Hall", town="Osaka"), EventPlace("Cedar Hall", town="Osaka")),
    (LINKED, EventPlace("Elm Court"), EventPlace("Elm Court")),
], ids=["the same", "its town told now", "in another town", "another place"])
def test_a_revision_keeps_it_with_the_same_place_alone(held, said, kept):
    assert _as_found((said,), (held,)) == (kept,)


@pytest.mark.parametrize("saved", [
    {"Cedar Hall": ("", "")}, {"Cedar Hall": ("circle", "7")}, {}, None,
], ids=["one not to be told", "a saved place", "none", "unread"])
async def test_it_stays_linked_whatever_the_saved_places_say(saved):
    class Saved:
        async def named(self, *_):
            return saved

    [place] = await IntentionEvents._linked(
        (LINKED,), SimpleNamespace(unit="unit", origin_room=None), Saved())
    assert place.entities == LINKED.entities
