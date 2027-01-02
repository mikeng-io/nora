"""Read situation staleness and Standing's carried fields from scoped Postgres rows."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.lineage import PORTAL, LiveRoom, RoomFacts
from nora.infra.sql.cognitive_graph_schema import EDGE, INTENTION
from nora.memory.adapters.graph_row_render import render_graph_row
from nora.memory.domain.query_engine import NEWER_ITEMS
from nora.memory.domain.retrieval import ReadingRoom, RetrievedEdge
from nora.policy import Policy
from tests.builders import HONG_KONG
from tests.fixtures.graph_query_measurements import _statement_count
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    OTHER,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    Scenario,
    references,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario

scenario = scope_scenario


async def intention(scenario: Scenario, graph_id: str, **fields) -> None:
    await scenario.graph.create(INTENTION, {
        "id": graph_id, "unit": UNIT, "kind": "intention", "basis": "committed",
        "state": "open", "writer": "fixture", "exposure": "internal", "origin_room": ROOM,
        "asserted_at": AT, "owner": "nora", "owed_to": PERSON, "identities": [PERSON],
        "form": "achieve", "done_when_form": "act_event", "done_when": {"act": "fixture"},
        "delivery_mode": "when_it_comes_up", **fields,
    })


async def serves(scenario: Scenario, child: str, parent: str) -> None:
    await scenario.graph.create(EDGE, {
        "id": f"edge:serves:{child}:{parent}", "unit": UNIT, "kind": "edge",
        "basis": "committed", "state": "live", "exposure": "internal", "writer": "fixture",
        "type": "serves", "src_id": child, "dst_id": parent, "asserted_at": AT,
    })


@contextmanager
def refuse_count(engine: AsyncEngine, marker: str) -> Iterator[None]:
    def fail_count(conn, cursor, statement, parameters, context, executemany):
        if marker in statement:
            cursor.execute("SELECT 1/0")

    sa.event.listen(engine.sync_engine, "before_cursor_execute", fail_count)
    try:
        yield
    finally:
        sa.event.remove(engine.sync_engine, "before_cursor_execute", fail_count)


async def test_situation_counts_three_visible_later_room_messages(scenario) -> None:
    await scenario.claim("situation", part="situation", origin_room=f"signal:{ROOM}")
    await scenario.item("same-instant")
    await scenario.item("withheld", at=AT + timedelta(minutes=1), exposure="operator")
    await scenario.item("after-pass", at=AT + timedelta(minutes=4))
    for index in range(1, 4):
        await scenario.item(f"later-{index}", at=AT + timedelta(minutes=index))
    now = AT + timedelta(minutes=3)
    result = await scenario.service().retrieve(READ, references("situation"), BOUNDS, now=now)
    (row,) = result.rows
    assert (result.status, row.items_since) == ("ok", 3)
    rendered = render_graph_row(
        row, now=now, dm_rooms=frozenset(),
        reading_room=RoomFacts("signal", frozenset({ROOM}), UNIT, frozenset({PERSON})),
        zone=HONG_KONG,
    )
    assert "3 newer records" in rendered


async def test_other_room_messages_do_not_count(scenario) -> None:
    await scenario.claim("situation", part="situation")
    await scenario.item("in-room", at=AT + timedelta(minutes=1))
    await scenario.item("other-room", room=OTHER_ROOM, at=AT + timedelta(minutes=1))
    result = await scenario.service().retrieve(READ, references("situation"), BOUNDS)
    (row,) = result.rows
    assert (result.status, row.items_since) == ("ok", 1)


async def test_as_of_counts_only_items_up_to_its_instant(scenario) -> None:
    before = await scenario.now()
    await scenario.claim("situation", part="situation")
    await scenario.item("first", at=AT + timedelta(minutes=1))
    await scenario.item("event-after-cut", at=before + timedelta(days=1))
    at = await scenario.now()
    await scenario.item("registered-after-cut", at=AT + timedelta(minutes=2))
    now = before + timedelta(days=2)
    service = scenario.service()
    anchors = references("situation")
    current = await service.retrieve(READ, anchors, BOUNDS, now=now)
    earlier = await service.retrieve(READ, anchors, BOUNDS, now=now, as_of=at)
    assert (current.rows[0].items_since, earlier.rows[0].items_since) == (3, 1)


async def test_non_situation_claim_has_no_items_since(scenario) -> None:
    await scenario.claim("situation", part="situation")
    await scenario.claim("fact")
    await scenario.item("later", at=AT + timedelta(minutes=1))
    result = await scenario.service().retrieve(READ, references("situation", "fact"), BOUNDS)
    assert {row.graph_id: row.items_since for row in result.rows} == {"situation": 1, "fact": None}


async def test_a_situation_of_a_dm_and_its_count_show_only_to_its_holder(scenario) -> None:
    scenario.policy = Policy(scenario.policy.rooms(), _primary=UNIT)  # Which has the web chats.
    own = f"{PORTAL}:{OTHER}"
    await scenario.claim("dm-situation", part="situation", origin_room=own)
    await scenario.item("dm-message", room=OTHER, dm=True, person=OTHER, origin_room=own,
                        direct_owner=OTHER, at=AT + timedelta(minutes=1))
    service = scenario.service()
    anchors = references("dm-situation")
    assert not (await service.retrieve(READ, anchors, BOUNDS)).rows
    web = ReadingRoom(PORTAL, OTHER, LiveRoom(frozenset({OTHER})))
    inside = await service.retrieve(web, anchors, BOUNDS)
    assert (inside.status, inside.rows[0].items_since) == ("ok", 1)


async def test_failed_count_returns_a_partial_row_and_keeps_the_snapshot_usable(scenario) -> None:
    await scenario.claim("situation", part="situation", identities=[PERSON])
    await scenario.item("later", at=AT + timedelta(minutes=1))
    service = scenario.service()
    anchors = references("situation")
    assert (await service.retrieve(READ, anchors, BOUNDS)).rows[0].items_since == 1
    with refuse_count(scenario.engine, "nora_pass_output.output_kind !="):
        result = await service.retrieve(READ, anchors, BOUNDS)
    (row,) = result.rows
    assert (result.status, result.cause, row.items_since) == (
        "partial", "items_since_unavailable", None,
    )


def _shown(row) -> str:
    return render_graph_row(
        row, now=AT + timedelta(days=1), dm_rooms=frozenset(),
        reading_room=RoomFacts("signal", frozenset({ROOM}), UNIT, frozenset({PERSON})),
        zone=HONG_KONG)


@pytest.mark.parametrize("extra", [0, 1, 200], ids=["a talk's worth", "one more", "a busy room"])
async def test_more_than_a_talk_of_newer_items_is_an_answer(scenario, extra) -> None:
    await scenario.claim("situation", part="situation")
    await scenario.claim("newer", part="situation", asserted_at=AT + timedelta(
        seconds=NEWER_ITEMS + extra - 2))
    for n in range(1, NEWER_ITEMS + extra + 1):
        await scenario.item(f"later-{n}", at=AT + timedelta(seconds=n))
    result = await scenario.service().retrieve(READ, references("situation", "newer"), BOUNDS)
    rows = {row.graph_id: _shown(row) for row in result.rows if row.kind == "claim"}
    assert (result.status, result.cause) == ("ok", None)
    assert (f"More than {NEWER_ITEMS} newer records" if extra else f"{NEWER_ITEMS} newer records"
            ) in rows["situation"]
    assert "2 newer records" in rows["newer"]


async def test_items_that_are_kept_back_are_neither_counted_nor_hinted_at(scenario) -> None:
    """The newest of the room are all kept back: it looks behind them and says what is there."""
    await scenario.claim("situation", part="situation")
    for n in range(1, 4):
        await scenario.item(f"open-{n}", at=AT + timedelta(seconds=n))
    asked = references("situation")
    before = await scenario.service().retrieve(READ, asked, BOUNDS)
    for n in range(NEWER_ITEMS + 6):
        kept = {"exposure": "operator"} if n % 2 else {
            "lineage": [["message", None, f"signal:{OTHER_ROOM}"]]}
        await scenario.item(f"kept-{n}", at=AT + timedelta(minutes=1, seconds=n), **kept)
    after = await scenario.service().retrieve(READ, asked, BOUNDS)
    assert after == before and after.status == "ok"
    assert "3 newer records" in _shown(after.rows[0])


async def test_a_room_is_read_once_for_all_that_is_concluded_of_it(scenario) -> None:
    keys = tuple(f"situation-{n}" for n in range(12))
    for n, key in enumerate(keys):
        await scenario.claim(key, part="situation", asserted_at=AT - timedelta(minutes=n))
    await scenario.item("later", at=AT + timedelta(minutes=1))
    sent = []
    for asked in (keys[:1], keys):
        with _statement_count(scenario.engine) as statements:
            result = await scenario.service().retrieve(READ, references(*asked), BOUNDS)
        assert {row.items_since for row in result.rows} == {1}
        sent.append(sum("nora_pass_output.output_kind !=" in text for text, _ in statements))
    assert sent == [1, 1]


async def test_retrieval_carries_bounds_endings_and_outgoing_targets(scenario) -> None:
    await intention(scenario, "parent")
    await scenario.item("witness")
    trigger = {"kind": "time", "at": AT.isoformat(), "zone": "UTC"}
    await intention(
        scenario, "child", state="ended", ending="achieved", ended_at=AT,
        trigger=trigger, delivery_mode="choose_moment",
    )
    await serves(scenario, "child", "parent")
    await write_edge(scenario, "child", "witness", "closed_by")
    bounds = replace(BOUNDS, depth=0)
    result = await scenario.service().retrieve(READ, references("child"), bounds)
    (row,) = result.rows
    assert result.bounds == bounds
    assert {key: row.close_when[key] for key in ("trigger", "ending", "ended_at")} == {
        "trigger": trigger, "ending": "achieved", "ended_at": AT.isoformat(),
    }
    assert set(row.edges) == {
        RetrievedEdge("serves", "child", "parent"), RetrievedEdge("closed_by", "child", "witness"),
    }


async def test_situation_carries_the_room_pointer_id_outside_the_result(scenario) -> None:
    await scenario.entity("room-pointer", pointer_kind="room", pointer_ref=ROOM)
    await scenario.claim("situation", part="situation")
    await write_edge(scenario, "situation", "room-pointer", "about")
    result = await scenario.service().retrieve(
        READ, references("situation"), replace(BOUNDS, depth=0),
    )
    (row,) = result.rows
    assert row.edges == (RetrievedEdge("about", "situation", "room-pointer"),)
