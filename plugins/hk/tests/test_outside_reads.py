"""The plugin's tools meet core's outside-read rule (tests/architecture/
test_outside_reads_carry_no_private_identifier.py): a tool that sends model text to a provider
is flagged `outside`, and a private identifier never reaches the client."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from hk_tools import hk_specs
from nora_hk.catalog import TOOLS
from nora_hk.sources import HkSources

from nora.agent.room import Room
from nora.obs.metrics import Metrics
from nora.persons import Persons
from nora.testing.records import FakeRecordStore
from tests.architecture.test_outside_reads_carry_no_private_identifier import (
    PERSON,
    PHONE,
    PLACE,
)

TOOLS_DIR = Path(__file__).resolve().parents[1] / "nora_hk" / "tools"
OUTSIDE = frozenset({"parking_search", "transit_read"})
#: These read a provider without sending the model's argument to it.
LOCAL_ARGUMENTS = {"parking_read": "parking", "weather_read": "weather"}
OUTSIDE_SOURCES = frozenset({"weather", "parking", "street_parking", "nearby", "transit"})
PROBES = {
    "parking_search": ("place", PLACE, "locate"),
    "parking_read": ("name", "Harbour Car Park", "vacancy"),
    "weather_read": ("place", "Kowloon", "weather"),
    "transit_read": ("near", PLACE, "arrivals", {"route": "1A"}),
}


def test_outside_flags_equal_the_reviewed_inventory():
    assert {name for name, tool in TOOLS.items() if tool.outside} == OUTSIDE


def test_outside_provider_reads_require_an_outside_flag():
    found, missing = set(), set()
    for path in TOOLS_DIR.glob("*.py"):
        for node in ast.parse(path.read_text()).body:
            if not isinstance(node, ast.FunctionDef) or not node.name.startswith("_make_"):
                continue
            name = node.name.removeprefix("_make_")
            if name.startswith("_"):
                continue
            for attr in ast.walk(node):
                if not (isinstance(attr, ast.Attribute) and isinstance(attr.value, ast.Name)
                        and attr.value.id == "sources" and attr.attr in OUTSIDE_SOURCES):
                    continue
                if LOCAL_ARGUMENTS.get(name) == attr.attr:
                    found.add(name)
                elif name not in TOOLS or not TOOLS[name].outside:
                    missing.add((name, attr.attr))
    assert found == LOCAL_ARGUMENTS.keys()
    assert missing == set()


def _world():
    def lookup(*args, **kwargs):
        return {"status": "nothing_found", "note": "No match in the provider fixture."}

    calls = {
        "arrivals": AsyncMock(side_effect=lookup),
        "locate": AsyncMock(side_effect=lambda place: SimpleNamespace(
            status="not_found", place=None) if place else None),
        "vacancy": AsyncMock(side_effect=lambda *, name: (
            {"vacancy": 7} if name == "Harbour Car Park" else None)),
        "weather": AsyncMock(side_effect=lambda *, place, **_: (
            None if place else pytest.fail("expected a place"))),
    }
    persons = Persons(
        by_person={PERSON.person_id: PERSON},
        index={("discord", "100000000000000001"): PERSON.person_id},
    )
    room = Room(platform="discord", conversation_id="guild/room", roster_source=None,
                persons=persons, tagger=PERSON)
    from nora.agent.tool_deps import LocationDeps, RuntimeDeps, ToolCollaborators, TurnDeps

    specs = hk_specs(
        HkSources(transit=SimpleNamespace(arrivals=calls["arrivals"]),
                  weather=SimpleNamespace(current=calls["weather"]),
                  parking=SimpleNamespace(vacancy=calls["vacancy"]),
                  nearby=SimpleNamespace()),
        turn=TurnDeps(
            store=FakeRecordStore(), conversation_id="guild/room", conversation_type="group",
            persons=persons, deliverer=None, metrics=Metrics(), room=room,
        ),
        collaborators=ToolCollaborators(
            location=LocationDeps(
                route_source=SimpleNamespace(_resolver=SimpleNamespace(resolve=calls["locate"])),
            ),
            runtime=RuntimeDeps(unit_for=lambda *_: "unit"),
        ),
    )
    return {name: spec.call for name, spec in specs.items()}, calls


@pytest.mark.parametrize("name", sorted(PROBES))
async def test_provider_tools_refuse_phone_before_the_client(name):
    assert set(PROBES) == set(TOOLS)
    tools, calls = _world()
    argument, public, backend, *rest = PROBES[name]
    kwargs = rest[0] if rest else {}
    denied = await tools[name](**{argument: PHONE, **kwargs})
    assert denied["status"] in {"refused", "nothing_found", "not_found", "unavailable"}
    assert calls[backend].await_count == 0
    await tools[name](**{argument: public, **kwargs})
    assert calls[backend].await_count > 0
