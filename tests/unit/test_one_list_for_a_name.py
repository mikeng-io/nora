"""A name is looked up in everybody who may be meant at once: list by list, a whole name in one
would stand beside a part of a name in the other, and she would ask which one."""

from types import SimpleNamespace

import pytest

from nora.agent import whereis
from nora.domain.models import PersonRef
from nora.location.adapters.tools import presence
from nora.memory.adapters.tools import search

HERE = PersonRef("here", "Rowan")
AWAY = PersonRef("away", "Rowan Pike")
CIRCLE = SimpleNamespace(circle_id="c", people=(AWAY,))
NOBODY_LOCATED = SimpleNamespace(locates=lambda _people: False)


class _Room:
    async def scope(self):
        return SimpleNamespace(available=True, degraded=False, people=(HERE,))


@pytest.fixture(autouse=True)
def _may_be_told(monkeypatch):
    for module in (whereis, presence):
        monkeypatch.setattr(module, "presence_refusal", lambda _clearance: None)


async def test_where_somebody_is():
    asked = whereis.Whereis(room=_Room(), circle=CIRCLE, presence=None, clearance=NOBODY_LOCATED)
    assert (await asked.locate("Rowan"))["person"] == "Rowan"
    assert (await asked.locate("Pike"))["person"] == "Rowan Pike"


async def test_where_somebody_has_been():
    async def clearance():
        return NOBODY_LOCATED

    audience = presence._make__presence_audience(SimpleNamespace(
        metrics=None, room=_Room(), _been_everyone=frozenset(), clearance=clearance))
    _, told = await audience(CIRCLE, "Rowan", tool="t", anyone="", people_phrase="")
    assert told["status"] == "unavailable"  # one person was meant, and may not be told of


async def test_what_is_remembered_of_somebody():
    async def room_refs(_platform, room):
        return {"one": (AWAY,), "two": (HERE,)}[room]

    rooms = [SimpleNamespace(platform="signal", primary_id=room) for room in ("one", "two")]
    asked = SimpleNamespace(_access=SimpleNamespace(room_refs=room_refs))
    allowed = frozenset({"signal:one", "signal:two"})
    for name, found in (("Rowan", (HERE,)), ("Pike", (AWAY,)), ("away", (AWAY,))):
        assert await search.GraphReadTools._unit_matches(asked, rooms, allowed, name) == found
