"""Select Standing from the same scoped snapshot, with real schedule publication."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.domain.lineage import RoomFacts
from nora.domain.ticks import tick_of_at
from nora.infra.sql.cognitive_graph_schema import (
    FORGET_REQUEST,
    GRAPH_RESTORE_REVOCATION,
    NORA_ACT_OUTCOME,
    REGISTRY,
)
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.memory.adapters.act_store import SqlActStore
from nora.memory.adapters.graph_clock import SqlDueSchedules
from nora.memory.adapters.graph_row_render import render_open_intention
from nora.memory.adapters.pass_anchors import AnchorRead
from nora.memory.adapters.pass_assembly import _presentation_order
from nora.memory.adapters.presentation_blocks import GraphPresentationBlocks
from nora.memory.adapters.proactive_claims import SqlProactiveClaims
from nora.memory.adapters.query_engine_ranges import occurrence_counts
from nora.memory.domain.acts import Act, ActAuthority, ActIdentity, Outcome
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.presentations import standing
from nora.memory.domain.retrieval import RetrievalAnchors, RetrievalResult
from tests.infra.test_act_envelope import PASS, _Revisions
from tests.infra.test_retrieval_scope import (
    AT,
    BOUNDS,
    DM,
    OTHER_ROOM,
    PERSON,
    READ,
    ROOM,
    UNIT,
    references,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario
from tests.infra.test_situation_staleness import intention, refuse_count, serves

scenario = scope_scenario
NOW = AT + timedelta(hours=3)
ROOM_KEY = f"signal:{ROOM}"
ROOM_ENTITY = "room-pointer"


def _time_trigger(at, recurrence=None):
    return {"kind": "time", "at": at.isoformat(), "zone": "UTC", "recurrence": recurrence}


async def _standing(scenario, *keys, bounds=BOUNDS, now=NOW):
    result = await scenario.service().retrieve(READ, references(*keys), bounds, now=now)
    return standing(result, ROOM_KEY, {ROOM_ENTITY}, now)


async def test_standing_groups_show_the_room_position(scenario) -> None:
    await intention(scenario, "open")
    await intention(scenario, "other", origin_room=OTHER_ROOM)
    await intention(scenario, "settled", state="ended", ending="achieved", ended_at=AT)
    await scenario.claim("situation", part="situation")
    await scenario.entity(ROOM_ENTITY, pointer_kind="room", pointer_ref=ROOM)
    await write_edge(scenario, "situation", ROOM_ENTITY, "about")
    await scenario.item("new-message", at=AT + timedelta(minutes=1))
    view = await _standing(
        scenario, "other", "open", "settled", "situation", bounds=replace(BOUNDS, depth=0),
    )
    assert [entry.row.graph_id for entry in view.open] == ["open"]
    assert [entry.row.graph_id for entry in view.settled] == ["settled"]
    (entry,) = view.situation
    assert (entry.row.graph_id, entry.age, entry.items_since) == ("situation", NOW - AT, 1)
    assert (view.status, view.limits) == ("partial", ("depth",))


async def test_child_nests_under_its_parent(scenario) -> None:
    await intention(scenario, "parent")
    await intention(scenario, "child")
    await serves(scenario, "child", "parent")
    view = await _standing(scenario, "parent", "child")
    (parent,) = view.open
    (child,) = parent.children
    assert (parent.row.graph_id, child.row.graph_id) == ("parent", "child")


async def test_settled_intention_must_end_inside_the_result_bounds(scenario) -> None:
    await intention(scenario, "inside", state="ended", ending="achieved", ended_at=AT)
    await intention(scenario, "outside", state="ended", ending="achieved", ended_at=NOW)
    bounds = replace(BOUNDS, since=AT, until=AT + timedelta(hours=1))
    view = await _standing(scenario, "inside", "outside", bounds=bounds)
    assert [entry.row.graph_id for entry in view.settled] == ["inside"]


@pytest.mark.parametrize("field", ["deadline", "review_time", "trigger"])
async def test_past_deadline_review_or_unpublished_occurrence_is_due(scenario, field) -> None:
    at = NOW - timedelta(seconds=1)
    fields = {field: at} if field != "trigger" else {
        "trigger": _time_trigger(at), "delivery_mode": "choose_moment",
    }
    await intention(scenario, "due-fixture", **fields)
    view = await _standing(scenario, "due-fixture")
    (entry,) = view.open
    assert entry.due is True
    rendered = render_open_intention(
        entry, now=NOW, dm_rooms=frozenset(),
        reading_room=RoomFacts("signal", frozenset({ROOM}), UNIT, None),
    )
    assert "Due intention." in rendered


async def test_future_deadline_review_and_trigger_are_not_due(scenario) -> None:
    future = NOW + timedelta(seconds=1)
    await intention(
        scenario, "future", deadline=future, review_time=future, trigger=_time_trigger(future),
        delivery_mode="choose_moment",
    )
    await intention(scenario, "due-control", deadline=NOW)
    view = await _standing(scenario, "future", "due-control")
    assert {entry.row.graph_id: entry.due for entry in view.open} == {
        "future": False, "due-control": True,
    }


async def test_same_recurring_trigger_stops_being_due_after_publication(scenario) -> None:
    rule = {"every": "hourly", "count": 2}
    await intention(scenario, "recurring", trigger=_time_trigger(AT, rule),
                    delivery_mode="choose_moment")
    read = scenario.service()
    anchors = references("recurring")
    before = await read.retrieve(READ, anchors, BOUNDS, now=NOW)
    # Both occurrences are due at the same pass clock, with and without publication.
    await SqlDueSchedules(scenario.engine).publish_due(tick_of_at(NOW))
    after = await read.retrieve(READ, anchors, BOUNDS, now=NOW)
    (unpublished,) = standing(before, ROOM_KEY, {ROOM_ENTITY}, NOW).open
    (finished,) = standing(after, ROOM_KEY, {ROOM_ENTITY}, NOW).open
    assert (unpublished.row.close_when["published_occurrences"], unpublished.due) == (0, True)
    assert (finished.row.close_when["published_occurrences"], finished.due) == (2, False)


@pytest.mark.parametrize(("verdict", "fulfils", "room", "expected"), [
    ("done", True, ROOM, "sent"),
    ("done", False, ROOM, "unknown"),
    ("done", True, DM, "unknown"),
    ("uncertain", True, ROOM, "unknown"),
    pytest.param("failed", True, ROOM, "not sent", id="released-failure"),
    pytest.param(None, True, ROOM, "unknown", id="no-outcome"),
])
async def test_standing_uses_only_scoped_delivery_for_the_elapsed_occurrence(
    scenario, verdict, fulfils, room, expected,
):
    now = AT + timedelta(minutes=4)
    trigger = _time_trigger(AT, {"every": "minutely", "interval": 10, "count": 2})
    await intention(scenario, "series", trigger=trigger, delivery_mode="choose_moment",
                    done_when={"own_delivery": True})
    await SqlDueSchedules(scenario.engine).publish_due(tick_of_at(now))

    async def shown(at):
        result = await scenario.service().retrieve(READ, references("series"), BOUNDS, now=at)
        facts = RoomFacts("signal", frozenset({ROOM}), UNIT, frozenset({PERSON}))
        blocks = GraphPresentationBlocks(at, facts, frozenset({DM}))
        block, _ = blocks.standing_block(result, ROOM_KEY, {})
        return block.body.text

    assert "Delivery unknown." in await shown(now)
    claims = SqlProactiveClaims(scenario.engine)
    (due,) = await claims.due_intentions(now)
    claim = await claims.claim(due, AT)
    assert claim is not None
    context = replace(
        PASS, unit=UNIT, room=f"signal:{room}", occasion="proactive", pass_id=claim.pass_id,
    )
    scope = RegistrationScope(scenario.policy, scenario.persons)
    registration = SqlItemRegistration(scope, _Revisions(), clock=lambda: now)
    store = SqlActStore(scenario.engine, registration)
    act = Act(ActIdentity("platform.reply", context.pass_id, 0), "delivery", f"signal:{room}",
              ActAuthority(UNIT, PERSON, "series", context.room, context), "unknown",
              fulfils=fulfils)
    assert await store.reserve(act)
    if verdict is not None:
        await store.observe(act, Outcome(verdict))
    assert "Delivery unknown." in await shown(now)
    state = await claims.settle(claim, now)
    assert state == ("released" if verdict == "failed" or not fulfils else "closed")
    assert f"Delivery {expected}." in await shown(now)
    assert "Delivery unknown." in await shown(now + timedelta(minutes=10))
    if verdict == "failed":
        rested = now + timedelta(minutes=1)
        retry = await claims.claim(due, rested)
        assert retry is not None and retry.pass_id != claim.pass_id
        assert "Delivery unknown." in await shown(rested)
        assert await claims.settle(retry, rested) == "released"
        assert "Delivery unknown." in await shown(rested)
    if expected == "sent":
        assert "Delivery unknown." in await shown(now - timedelta(seconds=1))
        with refuse_count(scenario.engine, "SELECT graph_stimulus_claim.graph_id, nora_act"):
            assert "Delivery unknown." in await shown(now)
        async with scenario.engine.begin() as conn:
            outcome = NORA_ACT_OUTCOME.c
            key = await conn.scalar(sa.select(outcome.graph_id).where(
                outcome.act_id == act.identity.id,
            ))
            await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
                unit=UNIT, key_kind="graph", key_value=key,
            ))
        assert "Delivery unknown." in await shown(now)


async def test_unreadable_occurrence_count_is_partial_and_trigger_is_not_due(scenario) -> None:
    await intention(scenario, "time-intention", trigger=_time_trigger(AT),
                    delivery_mode="choose_moment")
    assert (await _standing(scenario, "time-intention")).open[0].due is True
    with refuse_count(scenario.engine, "SELECT graph_stimulus.graph_id, count("):
        view = await _standing(scenario, "time-intention")
    (entry,) = view.open
    assert (view.status, view.cause) == ("partial", "occurrences_unavailable")
    assert (entry.row.close_when["published_occurrences"], entry.due) == (None, False)


async def test_child_without_its_parent_is_top_level_and_keeps_the_reference(scenario) -> None:
    await intention(scenario, "parent")
    await intention(scenario, "child")
    await serves(scenario, "child", "parent")
    view = await _standing(scenario, "child", bounds=replace(BOUNDS, depth=0))
    (entry,) = view.open
    assert entry.row.graph_id == "child"
    assert [(edge.type, edge.target) for edge in entry.row.edges] == [("serves", "parent")]


async def test_settled_intention_carries_its_ending_and_witness(scenario) -> None:
    await intention(scenario, "settled", state="ended", ending="dropped", ended_at=AT)
    await scenario.item("witness")
    await write_edge(scenario, "settled", "witness", "closed_by")
    view = await _standing(scenario, "settled", bounds=replace(BOUNDS, depth=0))
    (entry,) = view.settled
    assert (entry.row.graph_id, entry.ending, entry.closed_by) == ("settled", "dropped", "witness")


async def test_a_lesson_about_the_room_does_not_appear_in_standing(scenario) -> None:
    await scenario.entity(ROOM_ENTITY, pointer_kind="room", pointer_ref=ROOM)
    for part in ("lesson", "situation"):
        await scenario.claim(part, part=part)
        await write_edge(scenario, part, ROOM_ENTITY, "about")
    view = await _standing(scenario, "lesson", "situation")
    assert [entry.row.graph_id for entry in view.situation] == ["situation"]


async def test_a_forgotten_intention_contributes_no_published_occurrences(scenario) -> None:
    # A stimulus has no identity of its own: graph_stimulus is keyed by its
    # intention, so a forget reaches the count through the intention's identity.
    rule = {"every": "hourly", "count": 3}
    await intention(scenario, "recurring", trigger=_time_trigger(AT, rule),
                    delivery_mode="choose_moment")
    await SqlDueSchedules(scenario.engine).publish_due(tick_of_at(NOW))

    async def counted() -> dict[str, int]:
        async with scenario.engine.connect() as conn:
            counts, partial = await occurrence_counts(conn, UNIT, ("recurring",), None)
        assert not partial
        return counts

    assert await counted() == {"recurring": 3}
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="generated-forget", unit=UNIT, kind="item",
        ))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id="generated-forget", unit=UNIT, author=PERSON, targets=["recurring"],
            delete_now=False, asserted_at=AT,
        ))
    assert await counted() == {}
    assert not (await _standing(scenario, "recurring")).open
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(FORGET_REQUEST).values(state="tombstoned"))
    assert await counted() == {"recurring": 3}
    (entry,) = (await _standing(scenario, "recurring")).open
    assert (entry.row.close_when["published_occurrences"], entry.due) == (3, False)


async def test_the_newest_settled_intentions_come_back(scenario):
    from nora.memory.domain.pass_inputs import (
        AnchorItem,
        CalledInput,
        ProactiveInput,
        WakeInput,
    )
    from tests.infra.test_pass_anchors import SCOPE
    from tests.infra.test_pass_assembly import _assembler

    assembler = _assembler(scenario)
    for i in range(11):
        at = AT - timedelta(days=390 + i)
        condition = {} if i != 1 else {
            "form": "maintain", "done_when": None, "done_when_form": None,
            "holds_while": "The generated schedule is still relevant.",
            "holds_while_form": "untyped",
            "drop_when": {"at": at.isoformat()}, "drop_when_form": "deadline",
        }
        await intention(scenario, f"settlement-{i:02d}", asserted_at=at,
                        state="ended", ending="dropped", ended_at=at, **condition)
    for i in range(80):
        await intention(scenario, f"open-{i:02d}")
    for name, data in (
        ("called", CalledInput(AnchorItem(None, "Unrelated question."))),
        ("proactive", ProactiveInput("open-00")),
        ("wake", WakeInput(())),
    ):
        result = await assembler.assemble(name, data, (), SCOPE, NOW)
        block, = (b for b in result.blocks if b.name == "intentions_and_situations")
        body = str(block.body)
        expected_open = {f"open-{i:02d}" for i in range(declaration(name).window[2])}
        assert {key for key in result.shown if key.startswith("open-")} == expected_open
        assert "settlement-10" not in body
        assert all(f"settlement-{i:02d}" in body for i in range(10)), (
            name, result.status, result.cause, sorted(k for k in result.shown if "settlement" in k),
        )
        positions = [body.index(f"settlement-{i:02d}") for i in range(10)]
        assert positions == sorted(positions)
        assert "The generated schedule is still relevant." in body

    from nora.memory.domain.retrieval import ReadingRoom

    direct = replace(SCOPE, room=ReadingRoom("signal", DM))
    await intention(scenario, "direct-settled", origin_room=DM, owed_to=PERSON,
                    state="ended", ending="dropped", ended_at=AT)
    result = await assembler.assemble("wake", WakeInput(()), (), direct, NOW)
    assert "direct-settled" in result.shown and "settlement-00" not in result.shown


async def test_selected_edges_scale_with_rows_without_expanding_the_walk(scenario):
    await scenario.entity("hub")
    keys = {"hub": 0}
    for index in range(8):
        key = f"settled-{index}"
        keys[key] = 0
        await intention(scenario, key, state="ended", ending="achieved", ended_at=AT)
        for number in range(5):
            premise = f"premise-{index}-{number}"
            await scenario.claim(premise)
            await write_edge(scenario, key, premise, "rests_on")
            await write_edge(scenario, premise, "hub", "about")
    reader = scenario.service()._reader
    bounds = replace(BOUNDS, rows=16)
    async with reader.open_retrieval(READ, frozenset(), None, bounds, NOW) as graph:
        rows = await graph.load(keys, frozenset())
        assert all(row.edge_cause is None for row in rows)
        assert sum(len(row.references) for row in rows) == 40
        assert all(not ref.withheld for row in rows for ref in row.references)
        neighbours = await graph.walk_frontier(("hub",), frozenset(keys))
        assert neighbours["hub"].cause == "edges_limit"
        assert neighbours["hub"].ids


async def test_settled_rows_report_a_partial_edge_load(scenario):
    await intention(scenario, "settled", state="ended", ending="achieved", ended_at=AT)
    await intention(scenario, "other", state="ended", ending="achieved", ended_at=AT)
    await scenario.claim("denied", exposure="operator")
    await write_edge(scenario, "settled", "denied", "rests_on")
    for index in range(33):
        key = f"premise-{index:02d}"
        await scenario.claim(key)
        await write_edge(scenario, "settled", key, "rests_on")

    # Settled rows join after the walk, so only the final edge load can hit the bound.
    service = scenario.service()
    seeds = AnchorRead(
        RetrievalAnchors(include_settled=True), RoomFacts("signal", frozenset({ROOM}), UNIT, None),
        ROOM_KEY, {}, frozenset(), frozenset(), (), (), {}, whole_unit=True,
    )
    for limit, status, cause in ((30, "ok", None), (16, "partial", "edges_limit")):
        result = await service.retrieve(READ, seeds.anchors, replace(BOUNDS, rows=limit), now=NOW)
        assert (result.status, result.cause) == (status, cause)
        row = next(row for row in result.rows if row.graph_id == "settled")
        assert (len(row.references) < 33) == (status == "partial")
        (block,), shown = _presentation_order(
            replace(declaration("wake"), presentations=("intentions_and_situations",)), seeds,
            result, (), NOW, claims=RetrievalResult("ok", result.bounds),
        )
        assert any(key.startswith("premise-") for key in shown)
        assert "denied" not in shown
        body = str(block.body)
        assert "denied" not in body
        assert "other" in shown and "settled" in shown
        assert body.count("Graph read is partial: edges_limit.") == int(cause is not None)
        assert dict(block.attrs).get("status", "ok") == status
        assert dict(block.attrs).get("cause") == cause


async def test_withheld_and_tombstoned_rows_do_not_fill_the_settled_slots(scenario):
    from nora.infra.sql.cognitive_graph_schema import INTENTION

    for i in range(10):
        await intention(scenario, f"visible-{i}", state="ended", ending="achieved", ended_at=AT)
    later = AT + timedelta(minutes=1)
    # Give the first candidate page only inadmissible endings.
    for i in range(128):
        await intention(scenario, f"withheld-{i:03d}", state="ended", ending="achieved",
                        ended_at=later, exposure="operator")
    await intention(scenario, "tombstoned", state="ended", ending="achieved", ended_at=later)
    await scenario.graph.tombstone(
        INTENTION, row_id="tombstoned", unit=UNIT, content_hash="fixture-digest",
    )

    result = await scenario.service().retrieve(
        READ, RetrievalAnchors(include_settled=True), BOUNDS, now=NOW,
    )
    assert result.status == "ok"
    selected = standing(result, ROOM_KEY, {ROOM_ENTITY}, NOW)
    assert [entry.row.graph_id for entry in selected.settled] == [
        f"visible-{i}" for i in range(10)
    ]
