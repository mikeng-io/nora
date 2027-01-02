"""The clock line and the `clock_read` tool state the same facts.

Two surfaces tell her when it is: the line at the top of every turn and the
`clock_read` tool she may call mid-turn. Both render through `state_time`.
Pinned here by giving both ONE instant: a tool that reads its own clock, or
formats its own way, answers something else.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from nora.agent import clock, prefill
from nora.agent.room import Room
from nora.agent.tool_deps import RuntimeDeps, ToolCollaborators, ToolDeps, TurnDeps
from nora.agent.tools import build_tool_specs
from nora.obs.metrics import Metrics
from nora.persons import Persons
from tests.builders import HONG_KONG

#: The instant as the process has it. Both surfaces tell it in the zone they are given.
_INSTANT = datetime(2026, 9, 23, 15, 7, tzinfo=UTC)


def _clock_read(*, clock=None, zone=HONG_KONG):
    persons = Persons(by_person={}, index={})
    specs = build_tool_specs(
        deps=ToolDeps(
            zone=zone,
            turn=TurnDeps(
                store=None, conversation_id="g1", conversation_type="group",
                persons=persons, deliverer=None, metrics=Metrics(),
                room=Room(platform="signal", conversation_id="g1", roster_source=None,
                          persons=persons),
            ),
            collaborators=ToolCollaborators(runtime=RuntimeDeps(clock=clock)),
        ),
    )
    return next(s for s in specs if s.name == "clock_read")


@pytest.mark.parametrize(("zone", "told"), [
    (HONG_KONG, "Wed 2026-09-23T23:07+08:00 (Asia/Hong_Kong)"),
    (ZoneInfo("Pacific/Chatham"), "Thu 2026-09-24T03:52+12:45 (Pacific/Chatham)"),
])
def test_the_clock_read_states_exactly_the_clock_lines_facts(zone, told):
    line = prefill._now_line(_INSTANT.astimezone(zone))
    answer = asyncio.run(_clock_read(clock=lambda: _INSTANT, zone=zone).call())

    assert line == f"{answer}\n" == f"{told}\n"


def test_the_clock_read_reads_the_injected_clock_not_the_wall():
    """A turn whose clock is injected (the fire path's `clock`, frozen in an eval sandbox) states
    that instant on its clock line, so `clock_read` must state the same one; reading the wall would
    give a different day mid-turn."""
    frozen = datetime(2026, 10, 11, 1, 5, tzinfo=UTC)

    answer = asyncio.run(_clock_read(clock=lambda: frozen).call())

    assert answer == clock.state_time(frozen.astimezone(HONG_KONG))
