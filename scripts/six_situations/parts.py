"""Parts of an event's story left out one at a time, and what the reading of a prompt costs."""

from __future__ import annotations

import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from importlib import import_module
from typing import Any
from unittest.mock import patch

import sqlalchemy as sa
from sqlalchemy.engine import Engine

from nora.memory.adapters.pass_assembly import PassAssembler

from .story import ZONE

#: `wording` keeps every fact and tells them as a plain time line, by none of the block's own words.
PARTS = ("earlier", "whereabouts", "shared", "question", "wording")


def _none(*names: str) -> Any:
    """A read that finds nothing, in the shape of the one it stands for."""
    return lambda *_: sa.select(*(sa.null().label(name) for name in names)).where(sa.false())


def _time_line(row: Any, _room: Any, _dm_rooms: Any, handles: Mapping[str, str]) -> str:
    """What an event's story holds, each thing by itself and in one order of time."""
    told: dict[str, tuple[datetime, str]] = {}

    def add(one: Any, words: str) -> None:
        since = (one.valid_from or one.occurred_at).astimezone(ZONE)
        until = f" to {one.valid_to.astimezone(ZONE):%H:%M}" if one.valid_to else ""
        told[one.graph_id] = (since, f"{since:%a %Y-%m-%d %H:%M}{until} {words} "
                                     f"{handles[one.graph_id]}")

    # One that hangs the earlier ones under the newest has them here; one that does not, as rows.
    for event in (row, *getattr(row.story, "earlier", ())):
        people = ", ".join(sorted(who.id for who in event.identities if who.id))
        add(event, f"{people} in {event.content.get('district') or 'one place'}")
        for who, where, stay in event.story.elsewhere:
            if stay:
                add(stay, f"{who} {where}")
        for one in event.story.shared:
            author = next((who.id for who in one.identities if who.role == "author"), "somebody")
            words = one.content.get("body") or f"[image: {one.content.get('description')}]"
            add(one, f"{author}: {words}")
    return "; ".join(words for _, words in sorted(told.values())) + "."


@contextmanager
def without(parts: tuple[str, ...]) -> Iterator[None]:
    """Nora with these parts of an event's story left out; one without a story has none to lose."""
    if not parts:
        yield
        return
    events: Any = import_module("nora.memory.adapters.query_engine_events")
    questions: Any = import_module("nora.memory.adapters.wake_questions").SqlWakeQuestions

    async def asks_nothing(*_: Any) -> dict[str, list[float]]:
        return {}

    swaps = {
        "earlier": (events, "_earlier", _none("event", "row")),
        # Nor does one name another that is there anyway.
        "like": (events, "_alike", lambda *_: False),
        # Without it nobody is told of as elsewhere at all.
        "whereabouts": (events, "_company", lambda *_: []),
        "shared": (events, "_shared", _none("event", "row")),
        "wording": (import_module("nora.memory.adapters.graph_row_render"), "_event", _time_line),
        "question": (questions, "_asked_of_whereabouts", asks_nothing),
    }
    named = ("like",) if "earlier" in parts and hasattr(events, "_alike") else ()
    patches = [patch.object(*swaps[part]) for part in (*parts, *named)]
    for one in patches:
        one.start()
    try:
        yield
    finally:
        for one in patches:
            one.stop()


@contextmanager
def measured() -> Iterator[dict[str, float]]:
    """How long the reading for a pass takes, and how many statements it sends."""
    cost: dict[str, float] = {"read_seconds": 0.0, "read_statements": 0}
    inside = 0
    assemble = PassAssembler.assemble

    def counted(*_: Any) -> None:
        cost["read_statements"] += inside > 0

    async def timed(self: PassAssembler, *asked: Any, **how: Any) -> Any:
        nonlocal inside
        inside, started = inside + 1, time.monotonic()
        try:
            return await assemble(self, *asked, **how)
        finally:
            inside -= 1
            cost["read_seconds"] = round(
                cost["read_seconds"] + time.monotonic() - started, 3)

    sa.event.listen(Engine, "before_cursor_execute", counted)
    try:
        with patch.object(PassAssembler, "assemble", timed):
            yield cost
    finally:
        sa.event.remove(Engine, "before_cursor_execute", counted)
