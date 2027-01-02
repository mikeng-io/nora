"""The clock line and the `clock_read` tool state the same facts.

Two surfaces tell her when it is: the line at the top of every turn and the
`clock_read` tool she may call mid-turn. Both read `nora.agent.clock.local_now` and
render through `state_time`. Pinned here by giving both ONE instant: a tool
that reads its own clock, or formats its own way, answers something else.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta, timezone

from nora.agent import clock, prefill
from nora.agent import runtime_tools as tools_module
from nora.agent.room import Room
from nora.agent.tool_deps import RuntimeDeps, ToolCollaborators, ToolDeps, TurnDeps
from nora.agent.tools import build_tool_specs
from nora.obs.metrics import Metrics
from nora.persons import Persons
from tests.builders import HONG_KONG

#: A production-shaped instant: `datetime.now().astimezone()` in the container
#: carries an offset and «HKT», never a zone key.
_INSTANT = datetime(2026, 9, 23, 23, 7, tzinfo=timezone(timedelta(hours=8), "HKT"))


def _clock_read(*, clock=None):
    persons = Persons(by_person={}, index={})
    specs = build_tool_specs(
        deps=ToolDeps(
            zone=HONG_KONG,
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


def test_the_clock_read_states_exactly_the_clock_lines_facts(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Hong_Kong")
    for module in (clock, prefill, tools_module):
        if hasattr(module, "local_now"):
            monkeypatch.setattr(module, "local_now", lambda: _INSTANT)

    line = prefill._now_line(None)
    answer = asyncio.run(_clock_read().call())

    assert line == f"{answer}\n"
    assert answer == "Wed 2026-09-23T23:07+08:00 (Asia/Hong_Kong)"


def test_the_clock_read_reads_the_injected_clock_not_the_wall(monkeypatch):
    """A turn whose clock is injected (the fire path's `clock`, frozen in an eval sandbox) states
    that instant on its clock line, so `clock_read` must state the same one; reading the wall would
    give a different day mid-turn."""
    monkeypatch.setenv("TZ", "Asia/Hong_Kong")
    frozen = datetime(2026, 10, 11, 1, 5, tzinfo=UTC)
    monkeypatch.setattr(tools_module, "local_now", lambda: _INSTANT)

    answer = asyncio.run(_clock_read(clock=lambda: frozen).call())

    assert answer == clock.state_time(frozen.astimezone())
    # The day only: the hour depends on the process zone, which `setenv`
    # alone does not change.
    assert answer.startswith("Sun 2026-10-11")
