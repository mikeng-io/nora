"""A witnessed closing carries the witness's scope into future reads."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import INTENTION_VERDICT, REGISTRY
from nora.infra.sql.engine import bind_sql_clock
from nora.infra.sql.schema import MESSAGE_REACTION, MESSAGES
from nora.memory.adapters.condition_matcher import SqlIntentionBatch
from nora.memory.adapters.intention_verdicts import record_intention_verdicts
from nora.memory.app.condition_matcher import ConditionMatcher
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.policy import Policy
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    LiveRoom,
    references,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention

_NOW = AT + timedelta(minutes=2)
_UNIT_READ = ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)
_OTHER_READ = ReadingRoom("signal", OTHER_ROOM, LiveRoom(frozenset({OTHER})))


async def _reaction(scenario, author):
    async with scenario.engine.begin() as conn:
        parent = await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == "answer"))
        await conn.execute(sa.insert(REGISTRY).values(
            id="answer-reaction", unit=UNIT, kind="item", table_name="message_reaction",
        ))
        await conn.execute(sa.insert(MESSAGE_REACTION).values(
            graph_id="answer-reaction", unit=UNIT, message_id=parent, sender_id="fixture-account",
            person_id=author, emoji="👍", ts=int(AT.timestamp() * 1000), asserted_at=AT,
        ))
    return "answer-reaction"


@pytest.mark.parametrize("kind", [
    "restricted-message", "restricted-reaction", "direct", "direct-reaction", "group",
])
async def test_a_settled_intention_inherits_the_scope_of_its_answer(scenario, kind):
    bind_sql_clock(scenario.engine, lambda: _NOW)
    scenario.policy = Policy(tuple(
        replace(room, persons=frozenset({PERSON, OTHER})) if room.primary_id == ROOM else room
        for room in scenario.policy.rooms()
    ))
    direct = kind.startswith("direct")
    restricted = kind.startswith("restricted")
    room, author = (DM, OTHER) if direct else (ROOM, PERSON)
    await intention(
        scenario, "waiting", asserted_at=AT - timedelta(minutes=1),
        done_when_form="identity_event",
        done_when={"identity_id": author, "platform": "signal", "room": room},
        deadline=AT + timedelta(hours=1),
    )
    await scenario.item(
        "answer", room=room, person=author, dm=direct,
        excluded_identities=[PERSON] if restricted else [],
    )
    witness = await _reaction(scenario, author) if kind.endswith("reaction") else "answer"
    async with scenario.engine.begin() as conn:
        batch = SqlIntentionBatch(conn, scenario.graph)
        assert await ConditionMatcher().close(
            batch, await batch.one(UNIT, "waiting"), witness,
        ) is None
        await record_intention_verdicts(conn, scenario.graph, lambda: _NOW)
        verdict = await conn.scalar(sa.select(INTENTION_VERDICT.c.graph_id))

    for reading, can_see in (
        (READ, not restricted and not direct),
        (_OTHER_READ, not direct),
        (_UNIT_READ, not direct),
    ):
        result = await scenario.service().retrieve(
            reading, references("waiting", verdict), BOUNDS, now=_NOW,
        )
        assert result.status != "unavailable"
        shown = {row.graph_id: row for row in result.rows}
        if can_see:
            assert "waiting" in shown, (reading, shown)
            assert shown["waiting"].close_when["ending"] == "achieved"
            assert verdict in shown
        else:
            assert not shown.keys() & {"waiting", verdict}

    for reading in (READ, _UNIT_READ):
        result = await scenario.service().retrieve(
            reading, RetrievalAnchors(include_settled=True), BOUNDS, now=_NOW,
        )
        assert result.status != "unavailable"
        assert any(row.graph_id == "waiting" for row in result.rows) == (
            not direct and (reading.whole_unit or not restricted)
        )
