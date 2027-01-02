"""A plan whose end code cannot see is kept on the message that a pass names."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import INTENTION
from nora.infra.sql.schema import MESSAGES
from tests.infra.test_cognitive_graph_admission import (
    PASS,
    _rows,
    engine,  # noqa: F401
)
from tests.infra.test_condition_matcher import _intention
from tests.infra.test_graph_commit import _WITNESS, _opened, _pass, _tool, _witness


async def _said(engine, **fields):
    await _witness(engine)
    if fields:
        async with engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).where(
                MESSAGES.c.graph_id == _WITNESS).values(**fields))


async def _closed(engine, tool, base, witness=_WITNESS):
    with _pass(base, witness):
        result = await tool([{"op": "close", "base": base, "closing_evidence": witness}])
    return result["operations"][0].get("reason"), (await _rows(engine, INTENTION))[base]["ending"]


_OWN = {"is_nora": 1, "person_id": None, "delivery_status": "sent"}


@pytest.mark.parametrize("said", [{}, _OWN], ids=["by-a-person", "by-nora"])
async def test_what_code_cannot_check_is_kept_on_a_named_later_message(engine, said):
    tool = _tool(engine)
    base = await _opened(
        tool, condition={"form": "untyped", "value": "When the fixture is ready."},
        deadline="2029-01-01T12:00:00Z",
    )
    assert await _closed(engine, tool, base, "item-1") == ("closing_evidence_not_met", None)
    await _said(engine, **said)
    assert await _closed(engine, tool, base) == (None, "achieved")


async def test_what_holds_while_code_cannot_check_is_not_closed(engine):
    tool = _tool(engine)
    await _intention(engine, "held", "untyped", "While the fixture runs.", mode="maintain",
                     unit=PASS.unit, origin_room="room-1", exposure="external",
                     drop=("deadline", "2029-01-01T12:00:00Z"))
    await _said(engine)
    assert await _closed(engine, tool, "held") == ("untyped_condition", None)


@pytest.mark.parametrize(("said", "kept"), [
    (_OWN, True),
    ({}, False),
    ({**_OWN, "delivery_status": "failed"}, False),
    ({**_OWN, "origin_room": "room-2", "conversation_id": "room-2"}, False),
], ids=["said", "by-somebody-else", "never-sent", "in-another-room"])
async def test_a_plan_said_in_passing_is_kept_on_the_message_that_said_it(engine, said, kept):
    tool = _tool(engine)
    await _intention(engine, "passing", "act_event", {"own_delivery": True}, unit=PASS.unit,
                     origin_room="room-1", exposure="external")
    await _said(engine, **said)
    assert await _closed(engine, tool, "passing") == (
        (None, "achieved") if kept else ("closing_evidence_not_met", None))


async def test_a_plan_for_a_chosen_moment_is_not_kept_on_another_message(engine):
    tool = _tool(engine)
    await _intention(engine, "timed", "act_event", {"own_delivery": True}, unit=PASS.unit,
                     origin_room="room-1", exposure="external", trigger={
                         "kind": "time", "at": "2029-01-01T12:00:00+00:00", "zone": "UTC"})
    await _said(engine, **_OWN)
    assert await _closed(engine, tool, "timed") == ("closing_evidence_not_met", None)
