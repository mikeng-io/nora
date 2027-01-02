"""A name is looked up in everybody who may be meant at once: list by list, a whole name in one
would stand beside a part of a name in the other, and she would ask which one."""

from types import SimpleNamespace

import pytest

from nora.agent import whereis
from nora.domain.models import PersonRef
from nora.location.adapters.tools import presence
from nora.memory.adapters.tools import search
from tests.builders import HONG_KONG

HERE = PersonRef("here", "Rowan")
AWAY = PersonRef("away", "Rowan Pike")
#: Shares elsewhere; these readers may not be told of them, nor what the rest of their name is.
HIDDEN = PersonRef("hidden", "Wren Pike")
CIRCLE = SimpleNamespace(circle_id="c", people=(AWAY, HIDDEN))
CLEARANCE = SimpleNamespace(locates=lambda people: "hidden" not in people)


class _NoFix:
    async def latest_fix(self, **_asked):
        return None


class _Room:
    async def scope(self):
        return SimpleNamespace(available=True, degraded=False, people=(HERE,))


@pytest.fixture(autouse=True)
def _may_be_told(monkeypatch):
    async def eligible(_deps, _refs):
        return True

    for module in (whereis, presence):
        monkeypatch.setattr(module, "presence_refusal", lambda _clearance: None)
    monkeypatch.setattr(presence, "_eligible", eligible)


async def test_where_somebody_is():
    asked = whereis.Whereis(zone=HONG_KONG, room=_Room(), circle=CIRCLE, presence=_NoFix(),
                              clearance=CLEARANCE)
    assert (await asked.locate("Rowan"))["person"] == "Rowan"
    assert (await asked.locate("Pike"))["person"] == "Rowan Pike"
    told = await asked.locate("Wren")
    assert told["status"] == "not_found" and "Wren" not in str(told)


async def test_where_somebody_has_been():
    async def clearance():
        return CLEARANCE

    audience = presence._make__presence_audience(SimpleNamespace(
        metrics=None, room=_Room(), _been_everyone=frozenset(), clearance=clearance))
    for name, found in (("Rowan", HERE), ("Pike", AWAY)):
        assert await audience(CIRCLE, name, tool="t", anyone="", people_phrase="") == (
            (found,), None)
    _, told = await audience(CIRCLE, "Wren", tool="t", anyone="", people_phrase="")
    assert told["status"] == "not_found" and "Wren" not in str(told)


async def test_what_is_remembered_of_somebody():
    async def room_refs(_platform, room):
        return {"one": (AWAY,), "two": (HERE,)}[room]

    rooms = [SimpleNamespace(platform="signal", primary_id=room) for room in ("one", "two")]
    asked = SimpleNamespace(_access=SimpleNamespace(room_refs=room_refs))
    allowed = frozenset({"signal:one", "signal:two"})
    for name, found in (("Rowan", (HERE,)), ("Pike", (AWAY,)), ("away", (AWAY,))):
        assert await search.GraphReadTools._unit_matches(asked, rooms, allowed, name) == found
