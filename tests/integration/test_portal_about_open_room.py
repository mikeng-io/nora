"""A line of one's own chat that asks about something said in a room where anyone may look: it is
told to every identity Nora knows, but whoever is shut out of that room."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from nora.domain.access_contract import Action, Effect, Identity, Statement, authored
from nora.domain.lineage import LiveRoom
from nora.domain.managed import check_unavailable, room_scope_id
from nora.domain.resource_registry import room_address
from nora.memory import GraphReadTime
from nora.memory.app.holdings import HOLDING_BUDGET
from nora.memory.domain.retrieval import ReadingRoom
from nora.memory.wire import graph_query_engine
from tests.builders import HONG_KONG
from tests.integration.portal_world import GROUP, OTHER, PERSON
from tests.integration.test_portal_about import (
    OPEN,
    SAID,
    UNAVAILABLE,
    UNREAD,
    About,
    _block,
    _head,
)
from tests.integration.test_portal_about import about as about
from tests.integration.test_portal_about import stays_private as stays_private
from tests.integration.test_portal_about import world as world

pytestmark = pytest.mark.integration


async def _shut_out(about: About, who: str) -> None:
    """`who` alone may no longer look at the open room."""
    authority: Any = about.reads.access._authority
    await authority._statements.change(operation_id=str(uuid4()), add=[Statement(
        Identity(who), Action.VIEW, room_address("signal", OPEN), Effect.DENY, authored())])


async def test_what_was_said_in_a_room_open_to_anybody_is_named_and_told_to_who_is_known(about):
    """The people of such a room are every identity Nora knows, but whoever is shut out of it."""
    key = await about.said("message:about", SAID, room=OPEN)

    await about.send({"kind": "row", "id": key})
    name, prompt = await about.name(), await about.prompt()
    assert name == SAID and SAID in _block(prompt)

    await _shut_out(about, PERSON)
    await about.send({"kind": "row", "id": key}, text="Fixture again?")
    names = {m["about"]["name"] for m in (await about.page())["payload"]["items"] if m["about"]}
    prompt = await about.prompt()
    assert names == {None}
    assert _head(prompt).startswith(UNAVAILABLE.format("row")) and SAID not in prompt


async def test_what_was_said_in_a_room_open_to_anybody_is_found_where_everybody_is_known(about):
    key, both = await about.said("message:about", SAID, room=OPEN), frozenset({PERSON, OTHER})

    async def found(live: LiveRoom) -> bool:
        engine = graph_query_engine(about.world.engine, about.reads.access, about.reads.lineage,
                                    zone=HONG_KONG)
        async with engine.open_audience(
                ReadingRoom("signal", GROUP, live), frozenset(),
                GraphReadTime(datetime.now(UTC)), HOLDING_BUDGET) as read:
            rows = await read.open_rows((key,))
        return any(row.graph_id == key for row in rows.values)

    assert await found(LiveRoom(both))
    assert not await found(LiveRoom(both, unnamed=1))
    assert not await found(LiveRoom(both, available=False))
    await _shut_out(about, OTHER)
    assert not await found(LiveRoom(both))


async def test_who_may_look_at_a_room_open_to_anybody_not_being_read_is_said_to_be_that(about):
    await about.send({"kind": "row", "id": await about.said("message:about", SAID, room=OPEN)})
    authority: Any = about.reads.access._authority
    asked = authority.check_many

    async def down(questions: Any) -> Any:
        answers = zip(questions, await asked(questions), strict=True)
        return tuple(check_unavailable("store-down") if (
            q.person_id == PERSON and q.scope.id == room_scope_id("signal", OPEN)) else answer
            for q, answer in answers)

    authority.check_many = down
    page, prompt = await about.page(), await about.prompt()

    assert page["payload"]["items"][0]["about"]["name"] is None
    assert page["from"]["failed"] == ["graph.messages.about"]
    assert _head(prompt).startswith(UNAVAILABLE.format("row")) and UNREAD in _head(prompt)
    assert SAID not in prompt
