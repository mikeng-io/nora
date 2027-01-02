"""`[cards]` off: a relay that holds no drafts leaves every pass with the tools, the order and the
words of a registry that has none, and turning it on adds its tools to a called turn and changes no
other. The names, their order and every closed set of values are written out here; that the rest of
the words are those of the release before is a measurement, not a test."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from nora.agent.registry import ToolRegistry
from nora.agent.room import Room
from nora.agent.tool_deps import (
    ConversationDeps,
    ToolCollaborators,
)
from nora.config.api import CardsConfig, check_cards
from nora.obs.metrics import Metrics
from tests.builders import HONG_KONG
from tests.unit.test_tool_registry import _deliverer, _FakePersons, _FakeStore

TOOLS = {"draft_create", "offer_create"}
#: How each pass asks for its tools.
PASSES: dict[str, dict[str, Any]] = {
    "called": {"engagement": True}, "called, tools deferred": {"engagement": True, "defer": True},
    "proactive": {"fire_turn": True, "engagement": True},
    "relay": {"fire_turn": True, "relay_turn": True}, "reflection": {"dream_adaptor": "generated"},
    "worker": {"subagent_job": "generated-job"},
}


#: The tools of a called turn while cards are off, in order.
CALLED = [
    "clock_read", "math_run", "route_search", "place_read", "place_list", "location_read",
    "location_query", "routine_read", "activity_read", "activity_query", "transcript_search",
    "transcript_read", "room_list", "poll_list", "poll_read", "poll_create", "poll_vote",
    "observation_query", "member_list", "member_search", "member_update", "media_fetch",
    "file_fetch", "image_create", "media_search", "web_search", "web_fetch", "social_fetch",
    "social_search", "version_list", "version_read", "message_send", "gif_search",
]
#: Every closed set of values those tools name to a model, in order. A set of the domain's own
#: that a tool shows would grow with the domain; here it cannot, unnoticed.
CHOICES = {
    "route_search.mode": "TRANSIT DRIVE WALK",
    "route_search.by": "bus mtr light_rail tram train",
    "route_search.prefer": "less_walking fewer_transfers",
    "location_query.what": "day places rhythm routes",
    "routine_read.what": "where arrival departure", "routine_read.detail": "answer evidence",
    "activity_read.what": "online playing voice all",
    "transcript_read.kind": "all text media image video audio",
    "observation_query.kind": "reaction message_metadata poll room membership pin artifact",
    "member_update.action": "register add remove",
    "member_update.target_kind": "mention account name",
    "image_create.size": "small medium large", "image_create.aspect": "1:1 16:9 9:16 3:2 2:3",
    "image_create.quality": "standard quality", "media_search.scope": "library room",
    "social_fetch.what": "profile posts story experience company",
}


def _registry(drafts: object | None) -> ToolRegistry:
    return ToolRegistry(
        zone=HONG_KONG,
        collaborators=ToolCollaborators(
            conversation=ConversationDeps(
                relay=SimpleNamespace(drafts=drafts), observations=object()
            ),
        ),
    )  # type: ignore[arg-type]


def _values(schema: Any) -> Iterator[str]:
    """The closed sets of values anywhere in one argument's schema."""
    if isinstance(schema, dict):
        if "enum" in schema:
            yield " ".join(map(str, schema["enum"]))
        schema = list(schema.values())
    if isinstance(schema, list):
        for part in schema:
            yield from _values(part)


def _told(
    registry: ToolRegistry, **asked: Any,
) -> tuple[list[tuple[str, Any]], str, list[tuple[str, int]]]:
    """All a model learns of its tools, in order: the specs, the catalogue and a veto's budgets."""
    surface = registry.surface(
        store=_FakeStore(), conversation_id="g1", conversation_type="group",
        persons=_FakePersons(), deliverer=_deliverer(), metrics=Metrics(),
        room=Room(platform="signal", conversation_id="g1", roster_source=None,
                  persons=_FakePersons()), **asked)
    held = [surface.shelf.get(name) for name in surface.shelf.names()]
    specs = [(t.tool_name, t.tool_spec) for t in (*surface.tools, *held) if t is not None]
    return specs, surface.prompt_catalogue, list(registry.budgets().items())


def _without(pairs: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    return [(name, told) for name, told in pairs if name not in TOOLS]


def test_a_called_turn_has_the_tools_and_the_choices_it_had_before_cards():
    specs, _, _ = _told(_registry(None), engagement=True)
    assert [name for name, _ in specs] == CALLED
    assert {f"{name}.{argument}": values for name, spec in specs
            for argument, schema in spec["inputSchema"]["json"]["properties"].items()
            for values in _values(schema)} == CHOICES


@pytest.mark.parametrize("asked", PASSES.values(), ids=PASSES)
def test_no_pass_hears_of_cards_while_cards_are_off(asked):
    told = _told(_registry(None), **asked)
    heard = " ".join((str([name for name, _ in told[0]]), told[1], str(told[2])))
    assert not [tool for tool in TOOLS if tool in heard]
    assert told == _told(ToolRegistry(
                            zone=HONG_KONG,
                            collaborators=ToolCollaborators(conversation=ConversationDeps(observations=object())),
                        ), **asked)


@pytest.mark.parametrize("asked", PASSES.values(), ids=PASSES)
def test_turning_cards_on_adds_its_tools_to_a_called_turn_and_changes_no_other(asked):
    off, on = _told(_registry(None), **asked), _told(_registry(object()), **asked)
    called = asked.get("engagement", False) and not asked.get("fire_turn", False)
    assert TOOLS & {name for name, _ in on[0]} == (TOOLS if called else set())
    assert _without(on[0]) == off[0]
    lines = [line for line in on[1].splitlines() if not any(tool in line for tool in TOOLS)]
    assert lines == off[1].splitlines()
    assert _without(on[2]) == off[2]


def test_cards_are_off_until_set_and_need_the_door_that_serves_them():
    assert CardsConfig().enabled is False
    check_cards(CardsConfig(), public_api=False)
    check_cards(CardsConfig(enabled=True), public_api=True)
    with pytest.raises(ValueError, match=r"api\.public"):
        check_cards(CardsConfig(enabled=True), public_api=False)
