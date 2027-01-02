"""The clock line and the `clock_read` tool state the same facts.

Two surfaces tell her when it is: the line at the top of every turn and the
`clock_read` tool she may call mid-turn. Both render through `state_time`.
Pinned here by giving both ONE instant: a tool that reads its own clock, or
formats its own way, answers something else.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta, timezone

from nora.agent import clock, prefill
from nora.agent.room import Room
from nora.agent.tool_deps import RuntimeDeps, ToolCollaborators, ToolDeps, TurnDeps
from nora.agent.tools import build_tool_specs
from nora.obs.metrics import Metrics
from nora.persons import Persons

#: A production-shaped instant: `datetime.now().astimezone()` in the container
#: carries an offset and «HKT», never a zone key.
_INSTANT = datetime(2026, 9, 23, 23, 7, tzinfo=timezone(timedelta(hours=8), "HKT"))


def _clock_read(*, clock=None):
    persons = Persons(by_person={}, index={})
    specs = build_tool_specs(
        deps=ToolDeps(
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


def test_the_clock_read_states_exactly_the_clock_lines_facts():
    """Its own zone is the process's until the tools are handed hers."""
    here = _INSTANT.astimezone()

    line = prefill._now_line(here)
    answer = asyncio.run(_clock_read(clock=lambda: _INSTANT).call())

    assert line == f"{answer}\n"


def test_the_clock_read_reads_the_injected_clock_not_the_wall():
    """A turn whose clock is injected (the fire path's `clock`, frozen in an eval sandbox) states
    that instant on its clock line, so `clock_read` must state the same one; reading the wall would
    give a different day mid-turn."""
    frozen = datetime(2026, 10, 11, 1, 5, tzinfo=UTC)

    answer = asyncio.run(_clock_read(clock=lambda: frozen).call())

    assert answer == clock.state_time(frozen.astimezone())
