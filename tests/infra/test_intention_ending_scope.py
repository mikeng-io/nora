"""A witnessed closing carries the witness's scope into future reads."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.lineage import Lineage, RoomFacts, room_aliases
from nora.infra.sql.cognitive_graph_schema import EDGE, INTENTION, INTENTION_VERDICT, REGISTRY
from nora.infra.sql.engine import bind_sql_clock
from nora.infra.sql.schema import MESSAGE_REACTION, MESSAGES
from nora.memory.adapters.condition_matcher import SqlIntentionBatch
from nora.memory.adapters.intention_verdicts import record_intention_verdicts
from nora.memory.app.condition_matcher import ConditionMatcher, Witness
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


async def _no_window(_):
    raise AssertionError("an ending with a witness tests no window")


@pytest.mark.parametrize("kind", ["direct", "direct-reaction", "group", "group-reaction"])
async def test_a_settled_intention_inherits_the_scope_of_its_answer(scenario, kind):
    bind_sql_clock(scenario.engine, lambda: _NOW)
    scenario.policy = Policy(tuple(
        replace(room, persons=frozenset({PERSON, OTHER})) if room.primary_id == ROOM else room
        for room in scenario.policy.rooms()
    ))
    direct = kind.startswith("direct")
    room, author = (DM, OTHER) if direct else (ROOM, PERSON)
    await intention(
        scenario, "waiting", asserted_at=AT - timedelta(minutes=1),
        done_when_form="identity_event",
        done_when={"identity_id": author, "platform": "signal", "room": room},
        deadline=AT + timedelta(hours=1),
    )
    await scenario.item("answer", room=room, person=author, dm=direct)
    witness = await _reaction(scenario, author) if kind.endswith("reaction") else "answer"
    async with scenario.engine.begin() as conn:
        batch = SqlIntentionBatch(conn, scenario.graph)
        assert await ConditionMatcher().close(
            batch, await batch.one(UNIT, "waiting"), witness,
        ) is None
        await record_intention_verdicts(conn, scenario.graph, lambda: _NOW, cover=_no_window)
        verdict = await conn.scalar(sa.select(INTENTION_VERDICT.c.graph_id))

    for reading, can_see in (
        (READ, not direct),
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
        assert any(row.graph_id == "waiting" for row in result.rows) == (not direct)


_DELIVERED = {"act_kind": "delivery", "verdict": "done", "destination": f"signal:{ROOM}"}


@pytest.mark.parametrize(("witness", "source", "act", "origin", "shown"), [
    ("external", "messages", {}, f"signal:{ROOM}", "external"),
    ("internal", "messages", {}, f"signal:{ROOM}", "internal"),
    ("location", "presence_event", {}, f"signal:{ROOM}", "location"),
    ("internal", "nora_act_outcome", _DELIVERED, f"signal:{ROOM}", "external"),
    ("internal", "nora_act_outcome", {**_DELIVERED, "act_kind": "effect"}, f"signal:{ROOM}",
     "internal"),
    ("internal", "nora_act_outcome", {**_DELIVERED, "verdict": "failed"}, f"signal:{ROOM}",
     "internal"),
    ("operator", "nora_act_outcome", _DELIVERED, f"signal:{ROOM}", "operator"),
    ("location", "nora_act_outcome", _DELIVERED, f"signal:{ROOM}", "location"),
    ("internal", "nora_act_outcome", {**_DELIVERED, "destination": ROOM}, ROOM, "internal"),
    ("internal", "nora_act_outcome", _DELIVERED, ROOM, "internal"),
    ("internal", "nora_act_outcome", {**_DELIVERED, "destination": f"discord:{ROOM}"},
     f"signal:{ROOM}", "internal"),
    ("internal", "nora_act_outcome", {**_DELIVERED, "destination": f"signal:{OTHER_ROOM}"},
     f"signal:{ROOM}", "internal"),
], ids=["external", "internal", "location", "own-delivery", "effect", "failed", "operator",
        "location-delivery", "bare-both", "bare-origin", "other-platform", "elsewhere"])
async def test_an_ended_intention_takes_the_stricter_of_itself_and_its_witness(
    scenario, witness, source, act, origin, shown,
):
    await intention(scenario, "waiting", exposure="external", origin_room=origin)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="witness", unit=UNIT, kind="item", table_name=source,
        ))
        row = (await conn.execute(
            sa.select(INTENTION).where(INTENTION.c.id == "waiting"),
        )).mappings().one()
        await scenario.graph.end_intention_in(
            conn, dict(row), "achieved", witness_id="witness", witness_at=AT,
            witness_scope={
                "exposure": witness, "lineage": Lineage().to_json(),
                "origin_room": f"signal:{ROOM}", **act,
            },
            witness_source=source,
        )
        ended = await conn.scalar(sa.select(INTENTION.c.exposure).where(
            INTENTION.c.id == "waiting", INTENTION.c.state == "ended",
        ))
        link = await conn.scalar(sa.select(EDGE.c.exposure).where(
            EDGE.c.src_id == "waiting", EDGE.c.type == "closed_by",
        ))
    assert ended == shown
    assert link == ("operator" if shown == "operator" else "internal")


def _room(platform: str, ref: str) -> RoomFacts:
    return RoomFacts(platform, frozenset({ref}), UNIT, None, primary_id=ref)


@pytest.mark.parametrize(("known", "shown"), [
    ((_room("signal", ROOM),), "external"),
    ((_room("signal", ROOM), _room("discord", ROOM)), "internal"),
    ((_room("signal", OTHER_ROOM),), "internal"),
    ((), "internal"),
], ids=["one-room", "two-platforms", "unknown-id", "no-rooms"])
async def test_a_bare_room_is_the_delivery_room_only_when_one_known_room_has_it(
    scenario, known, shown,
):
    await intention(scenario, "waiting", exposure="external", origin_room=ROOM)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="witness", unit=UNIT, kind="item", table_name="nora_act_outcome",
        ))
        row = (await conn.execute(
            sa.select(INTENTION).where(INTENTION.c.id == "waiting"),
        )).mappings().one()
        await scenario.graph.end_intention_in(
            conn, dict(row), "achieved", witness_id="witness", witness_at=AT,
            witness_scope={"exposure": "internal", "lineage": Lineage().to_json(),
                           "origin_room": f"signal:{ROOM}", **_DELIVERED},
            witness_source="nora_act_outcome", rooms=room_aliases(known),
        )
        ended = await conn.scalar(sa.select(INTENTION.c.exposure).where(
            INTENTION.c.id == "waiting", INTENTION.c.state == "ended",
        ))
    assert ended == shown


class _Unreadable(tuple):
    def __iter__(self):
        raise RuntimeError("policy rooms unreadable")


@pytest.mark.parametrize(("rooms", "shown"), [
    ((_room("signal", ROOM),), "external"),
    (_Unreadable(), "internal"),
], ids=["readable", "unreadable"])
async def test_a_batch_places_a_bare_room_from_the_rooms_it_was_given(scenario, rooms, shown):
    await intention(scenario, "waiting", exposure="external", origin_room=ROOM)
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="witness", unit=UNIT, kind="item", table_name="nora_act_outcome",
        ))
        batch = SqlIntentionBatch(conn, scenario.graph, known_rooms=rooms)
        assert await batch.end(await batch.one(UNIT, "waiting"), "achieved", Witness(
            "witness", AT, {"exposure": "internal", "lineage": Lineage().to_json(),
                            "origin_room": f"signal:{ROOM}", **_DELIVERED},
            "nora_act_outcome",
        ))
        ended = await conn.scalar(sa.select(INTENTION.c.exposure).where(
            INTENTION.c.id == "waiting", INTENTION.c.state == "ended",
        ))
    assert ended == shown
