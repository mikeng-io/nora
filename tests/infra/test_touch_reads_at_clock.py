"""A replay wake observes a message's touches at their own clock, never the hidden parent."""

from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.graph_replay_prepare import bootstrap_ready
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_REACTION, MESSAGES
from nora.memory import WakeClaim, WakeClosed
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.memory.wire import WAKE_HISTORY_TOOLS
from tests.infra.test_replay_receipt import receipts
from tests.infra.test_retrieval_scope import AT, PERSON, READ, ROOM, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_wake_claims import GROUP, ORIGIN
from tests.infra.test_wake_runner import WakeModel, runner

PARENT_BODY = "Generated parent body that was deleted later"
REACTED = AT + timedelta(seconds=1)
DELETED = AT + timedelta(seconds=2)


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


async def _touches(scenario) -> None:
    """A message, a reaction to it, then the person's deletion that hides it."""
    await scenario.item("touched-parent", PARENT_BODY)
    async with scenario.engine.begin() as conn:
        parent = await conn.scalar(sa.select(MESSAGES.c.id).where(
            MESSAGES.c.graph_id == "touched-parent",
        ))
        for graph_id, table, at, extra in (
            ("parent-reaction", MESSAGE_REACTION, REACTED, {"emoji": "+"}),
            ("parent-deletion", MESSAGE_DELETE, DELETED, {}),
        ):
            await conn.execute(sa.insert(REGISTRY).values(
                id=graph_id, unit=UNIT, kind="item", table_name=table.name,
            ))
            await conn.execute(sa.insert(table).values(
                graph_id=graph_id, unit=UNIT, message_id=parent, sender_id="fixture-sender",
                person_id=PERSON, ts=_ms(at), origin_room=ROOM, identities=[PERSON],
                occurred_at=at, asserted_at=at, valid_from=at, **extra,
            ))
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == parent).values(
            hidden_at=_ms(DELETED),
        ))


async def test_replay_wake_observes_touches_of_a_parent_hidden_later(scenario):
    await _touches(scenario)
    await bootstrap_ready(scenario.engine)
    for until, expected in ((REACTED, ("parent-reaction",)),
                            (DELETED, ("parent-reaction", "parent-deletion"))):
        coverage = await receipts(scenario).coverage(UNIT, until)
        # Observable at its clock, so never screened, least of all as `no_home_room`.
        assert coverage.not_observable == {}, (until, coverage.not_observable)
        assert tuple(item.graph_id for item, _ in coverage.pending) == expected
        assert {item.origin for item, _ in coverage.pending} == {ROOM}

    for graph_id, table, at in (
        ("parent-reaction", MESSAGE_REACTION, REACTED),
        ("parent-deletion", MESSAGE_DELETE, DELETED),
    ):
        model = WakeModel([])
        replay = runner(scenario, model, occasion="wake_history", offered=WAKE_HISTORY_TOOLS)
        stimulus = GraphStimulus(UNIT, "new_item", graph_id, at, table.name, ROOM, PERSON)
        result = await replay.run(WakeClaim(GROUP, ORIGIN, (stimulus,), at, "settled"))

        assert isinstance(result, WakeClosed), (graph_id, result)
        assert tuple(id_ for id_, _ in result.observed) == (graph_id,)
        assert graph_id in model.prompt()
        assert PARENT_BODY not in str(model.seen)


async def test_live_reads_still_screen_touches_of_a_hidden_parent(scenario):
    await _touches(scenario)
    anchors = RetrievalAnchors(graph_ids=("parent-reaction", "parent-deletion"))
    service = scenario.service()

    live = await service.retrieve(READ, anchors, declaration("wake").bounds(DELETED))
    replay = await service.retrieve(
        READ, anchors, declaration("wake_history").bounds(DELETED, clock=DELETED),
    )

    assert {row.graph_id for row in replay.rows if row.unavailable is None} == {
        "parent-reaction", "parent-deletion",
    }
    assert not {row.graph_id for row in live.rows if row.unavailable is None}
    assert PARENT_BODY not in str(replay) + str(live)


async def test_replay_edge_walk_reaches_a_touch_of_a_parent_hidden_later(scenario):
    await _touches(scenario)
    await scenario.entity("touched-topic", asserted_at=AT)
    await write_edge(scenario, "parent-reaction", "touched-topic", "about")
    anchors = RetrievalAnchors(graph_ids=("touched-topic",))
    service = scenario.service()

    replay = await service.retrieve(
        READ, anchors, declaration("wake_history").bounds(DELETED, clock=DELETED),
    )
    live = await service.retrieve(READ, anchors, declaration("wake").bounds(DELETED))

    reached = {row.graph_id for row in replay.rows if row.unavailable is None}
    assert {"touched-topic", "parent-reaction"} <= reached, replay
    assert "parent-reaction" not in {row.graph_id for row in live.rows}
    assert "touched-topic" in {row.graph_id for row in live.rows}
    assert PARENT_BODY not in str(replay) + str(live)


async def _forget(scenario, target: str) -> None:
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="synthetic-forget", unit=UNIT, kind="item", table_name="forget_request",
        ))
        await conn.execute(sa.text(
            "INSERT INTO forget_request (author, targets, delete_now, graph_id, unit)"
            " VALUES ('fixture', ARRAY[:target], false, 'synthetic-forget', :unit)",
        ), {"target": target, "unit": UNIT})


@pytest.mark.parametrize("forgotten", ["parent-reaction", "plain-message"])
async def test_an_input_forgotten_after_it_was_ready_is_reported_revoked(scenario, forgotten):
    await _touches(scenario)
    await scenario.item("plain-message", "Generated plain body")
    await bootstrap_ready(scenario.engine)
    await _forget(scenario, forgotten)

    coverage = await receipts(scenario).coverage(UNIT, DELETED)

    # A forget withholds the room too, so the screen must not read it as roomless.
    assert coverage.not_observable == {forgotten: "revoked"}
    assert forgotten not in {item.graph_id for item, _ in coverage.pending}
