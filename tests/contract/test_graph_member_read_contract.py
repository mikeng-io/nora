"""The member read's contract, on the engine and its in-memory peer alike."""

from datetime import timedelta
from types import MappingProxyType

import pytest
import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.infra.sql.cognitive_graph_schema import GRAPH_DEED, INTENTION, NORA_PASS_OUTPUT, REGISTRY
from nora.memory import REVISIONS_UNREAD, GraphReadBudget, GraphReadTime, GraphRow
from nora.memory.domain.query_engine import GraphEdge
from nora.memory.domain.retrieval import RetrievalUnavailableError
from nora.memory.wire import graph_query_engine
from nora.people import ViewerScopes
from nora.policy import Conversation, Policy
from nora.testing import FakeGraphQueryEngine, FakeGraphVersion
from tests.builders import HONG_KONG
from tests.fixtures.revision_bound import follow_at_most
from tests.infra.managed_member_access import managed_member_access
from tests.infra.test_retrieval_scope import (
    AT,
    OTHER,
    OTHER_ROOM,
    PERSON,
    ROOM,
    UNIT,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention

_BUDGET = GraphReadBudget(anchors=20, candidates=40, edges=20, rows=20, seconds=10)


#: `OTHER`'s private chat with Nora.
DM = f"portal:{OTHER}"


async def _viewer(viewer):
    """`OTHER` views the shared room and may talk with Nora in private."""
    return ViewerScopes(
        units=frozenset({UNIT}), rooms=frozenset({("signal", ROOM)}),
        direct_units=frozenset({UNIT}),
        room_units=MappingProxyType({("signal", ROOM): UNIT}),
    )


async def _no_access(viewer):
    raise RuntimeError("access unavailable")


def _policy(also=frozenset()):
    """`OTHER` is in the shared room, which may have more ids, and not in the other one."""
    rooms = (
        Conversation("signal", also | {ROOM}, frozenset({PERSON, OTHER}), primary_id=ROOM,
                     unit=UNIT),
        Conversation("signal", frozenset({OTHER_ROOM}), frozenset({PERSON}),
                     primary_id=OTHER_ROOM, unit=UNIT))
    return Policy(rooms, _primary=UNIT,
                  _by_id={("signal", ref): room for room in rooms for ref in room.ids})


async def _member_backend(kind, scenario, viewer_access=_viewer, also=frozenset()):
    if kind == "sql":
        policy = _policy(also)
        _, access = managed_member_access(scenario.persons, policy=policy)
        lineage = LineagePolicy.from_policy(policy, access=access)
        return graph_query_engine(scenario.engine, access, lineage, viewer_access=viewer_access,
                                  zone=HONG_KONG)
    return FakeGraphQueryEngine(
        {("signal", ROOM): UNIT, ("signal", OTHER_ROOM): UNIT, ("portal", OTHER): UNIT},
        direct_rooms=frozenset({("portal", OTHER)}), viewer_access=viewer_access,
        holders={("portal", OTHER): OTHER}, also_ids={("signal", ROOM): also}, zone=HONG_KONG,
    )


async def _member_row(scenario, backend, graph_id, *, kind="claim", room=f"signal:{ROOM}",
                      ended=None, replaces=None, replaced=False, **image):
    # Claims and intentions are external, deeds internal; an intention given `ended` ended.
    exposure = "internal" if kind == "graph_deed" else "external"
    if isinstance(backend, FakeGraphQueryEngine):
        source, row_kind, state = {
            "claim": ("claim", "claim", "live"), "intention": ("intention", "intention", "open"),
            "graph_deed": ("graph_deed", "aggregate", "live"),
        }[kind]
        backend.versions.append(FakeGraphVersion(GraphRow(
            UNIT, graph_id, row_kind, source,
            "superseded" if replaced else "ended" if ended else state, AT, replaces, asserted_at=AT,
            origin_room=room, exposure=image.pop("exposure", exposure),
            part="fact" if kind == "claim" else None, ended_at=ended,
            image={"content": {"text": graph_id}, "identities": [], **image},
        ), recorded_at=AT))
        return
    if kind == "claim":
        await scenario.claim(graph_id, exposure=image.pop("exposure", exposure), origin_room=room)
    elif kind == "intention":
        closed = {"state": "ended", "ended_at": ended, "ending": "achieved"} if ended else {
            "state": "superseded" if replaced else "open", "replaces": replaces}
        await intention(scenario, graph_id, exposure=exposure, origin_room=room, **closed)
    else:
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(
                id=graph_id, unit=UNIT, kind="aggregate", table_name="graph_deed",
            ))
            await conn.execute(sa.insert(GRAPH_DEED).values(
                graph_id=graph_id, unit=UNIT, kind="aggregate", basis="computed", state="live",
                exposure=exposure, writer="SqlActStore", identities=[], lineage={},
                origin_room=room, occurred_at=AT, asserted_at=AT, pass_id=f"pass-{graph_id}",
                **image,
            ))


@pytest.mark.parametrize("kind", ["sql", "fake"])
async def test_a_member_read_shows_only_what_the_member_rule_admits(kind, scenario):
    backend = await _member_backend(kind, scenario)
    await _member_row(scenario, backend, "shown")
    await _member_row(scenario, backend, "own-direct", room=DM)
    await _member_row(scenario, backend, "internal", exposure="internal")
    await _member_row(scenario, backend, "elsewhere", room=f"signal:{OTHER_ROOM}")
    await _member_row(scenario, backend, "plan", kind="intention")
    await _member_row(scenario, backend, "plan-elsewhere", kind="intention",
                      room=f"signal:{OTHER_ROOM}")
    async with backend.open_member(UNIT, OTHER, GraphReadTime(AT), _BUDGET) as read:
        opened = await read.open_rows(("shown", "own-direct", "internal", "elsewhere"))
        assert (opened.status, [row.graph_id for row in opened.values]) == (
            "ok", ["shown", "own-direct"],
        )
        anchors = await read.anchor_candidates()
        assert [row.graph_id for row in anchors.values] == ["plan"]
        assert (await read.anchor_candidates(with_event=True)).values == ()


@pytest.mark.parametrize("kind", ["sql", "fake"])
async def test_a_member_is_told_a_deed_only_as_its_account(kind, scenario):
    backend = await _member_backend(kind, scenario)
    await _member_row(scenario, backend, "plan", kind="intention")
    words = {"text": "Called pass: ended answered.", "outcome": "answered"}
    await _member_row(scenario, backend, "deed", kind="graph_deed", intention_id="plan", **words)
    await _member_row(scenario, backend, "deed-roomless", kind="graph_deed", room=None,
                      intention_id="plan", text="roomless words", outcome="silent")
    async with backend.open_member(UNIT, OTHER, GraphReadTime(AT), _BUDGET) as read:
        assert (await read.open_rows(("deed", "deed-roomless"))).values == ()
        told = await read.deed_accounts(("plan",))
        assert told.status == "ok"
        assert [(a.intention, a.text, a.outcome, a.incomplete) for a in told.values] == [
            ("plan", words["text"], "answered", False),
        ]


@pytest.mark.parametrize("kind", ["sql", "fake"])
async def test_a_member_read_is_unavailable_without_an_answer_from_access(kind, scenario):
    backend = await _member_backend(kind, scenario, viewer_access=_no_access)
    with pytest.raises(RetrievalUnavailableError, match="member_access_unavailable"):
        async with backend.open_member(UNIT, OTHER, GraphReadTime(AT), _BUDGET):
            pytest.fail("a read opened without an answer from managed access")


@pytest.mark.parametrize("kind", ["sql", "fake"])
async def test_a_structure_read_keeps_what_orders_a_thread_and_no_content(kind, scenario):
    backend = await _member_backend(kind, scenario)
    end = AT + timedelta(hours=1)
    await _member_row(scenario, backend, "plan", kind="intention", ended=end)
    await _member_row(scenario, backend, "deed", kind="graph_deed", intention_id="plan",
                      text="Called pass: ended answered.", outcome="answered")
    async with backend.open_member(UNIT, OTHER, GraphReadTime(AT + timedelta(days=1)),
                                   _BUDGET) as read:
        (row,) = (await read.open_rows(("plan",), projection="structure")).values
        assert (row.state, row.ended_at, row.image) == ("ended", end, None)
        told = await read.deed_accounts(("plan",), projection="structure")
        assert [(a.intention, a.text, a.outcome) for a in told.values] == [("plan", None, None)]


@pytest.mark.parametrize("kind", ["sql", "fake"])
async def test_a_repeated_id_is_one_and_a_closed_read_counts_nothing(kind, scenario):
    backend = await _member_backend(kind, scenario)
    await _member_row(scenario, backend, "plan", kind="intention")
    async with backend.open_member(UNIT, OTHER, GraphReadTime(AT), _BUDGET) as read:
        current = await read.current(("plan", "plan"))
        assert (current.status, [key for key, _ in current.values]) == ("ok", ["plan"])
    counted = await read.items_since(f"signal:{ROOM}", (AT,))
    assert (counted.status, counted.cause) == ("unavailable", "snapshot_closed")


#: A second id of the shared room, as WhatsApp's LID form is of a chat.
_ALSO = "retrieval-room-also"


@pytest.mark.parametrize("kind", ["sql", "fake"])
async def test_items_since_counts_every_id_of_the_room_and_no_other_platforms(kind, scenario):
    backend = await _member_backend(kind, scenario, also=frozenset({_ALSO}))
    await _member_row(scenario, backend, "situation")
    said = AT + timedelta(minutes=1)
    for graph_id, room in (("first-id", f"signal:{ROOM}"), ("also-id", f"signal:{_ALSO}"),
                           ("also-id-2", f"signal:{_ALSO}"), ("bare", ROOM),
                           ("other-platform", f"discord:{ROOM}")):
        if isinstance(backend, FakeGraphQueryEngine):
            backend.versions.append(FakeGraphVersion(GraphRow(
                UNIT, graph_id, "item", "messages", "live", said, asserted_at=said,
                origin_room=room, exposure="external", image={"lineage": []},
            ), recorded_at=said))
        else:
            await scenario.item(graph_id, room=room.split(":")[-1], origin_room=room,
                                exposure="external", at=said)
    async with backend.open_member(UNIT, OTHER, GraphReadTime(AT + timedelta(days=1)),
                                   _BUDGET) as read:
        counted = await read.items_since(f"signal:{ROOM}", (AT,))
    assert (counted.status, counted.values) == ("ok", (4,))


@pytest.mark.parametrize("kind", ["sql", "fake"])
@pytest.mark.parametrize("room", [f"signal:{OTHER_ROOM}", DM])
async def test_items_since_refuses_a_room_the_viewer_does_not_share(kind, room, scenario):
    backend = await _member_backend(kind, scenario)
    async with backend.open_member(UNIT, OTHER, GraphReadTime(AT), _BUDGET) as read:
        counted = await read.items_since(room, (AT,))
    assert (counted.status, counted.cause) == ("unavailable", "reading_room_unavailable")


@pytest.mark.parametrize("kind", ["sql", "fake"])
async def test_a_member_is_told_who_had_an_intention_changed_and_nothing_of_the_request(
    kind, scenario,
):
    """PERSON asked in a room of their own. Nobody is named for a change nobody asked for, one
    whose pass somebody else called, or a matter that ended after it."""
    backend = await _member_backend(kind, scenario)
    for plan, fields in (
        ("asked", {}), ("concluded", {"occasion": "wake"}), ("uncalled", {"called_by": "another"}),
        ("closed", {"ended": AT + timedelta(hours=1)}),
    ):
        await _member_row(scenario, backend, plan, kind="intention")
        await _change(scenario, backend, plan, **fields)
    async with backend.open_member(UNIT, OTHER, GraphReadTime(AT + timedelta(days=1)),
                                   _BUDGET) as read:
        told = await read.changed_by((
            "asked", "asked-now", "concluded-now", "uncalled-now", "closed-now", "missing"))
        assert (told.status, told.values) == ("ok", (("asked-now", PERSON),))
        assert (await read.open_rows(("asked-now-request",))).values == ()
        assert (await read.edge_batch(("asked-now",), ("cites",)))[0].values == ()


async def _change(scenario, backend, base, *, occasion="called", called_by=None, ended=None):
    """Revise `base` on a request said in the other room, which OTHER may not view."""
    now, request, said_by = f"{base}-now", f"{base}-now-request", f"pass-{base}"
    room, started = f"signal:{OTHER_ROOM}", {"by": called_by or request}
    if not isinstance(backend, FakeGraphQueryEngine):
        await scenario.item(request, room=OTHER_ROOM, origin_room=room, person=PERSON)
        async with scenario.engine.connect() as conn:
            row = dict((await conn.execute(sa.select(INTENTION).where(
                INTENTION.c.id == base))).mappings().one())
        closed = {"state": "ended", "ending": "achieved", "ended_at": ended} if ended else {}
        await scenario.graph.revise(INTENTION, row | {
            "id": now, "replaces": base, "occasion": occasion, "asserted_at": AT,
            "pass": said_by, **closed})
        await write_edge(scenario, now, request, "cites")
        async with scenario.engine.begin() as conn:
            await conn.execute(sa.insert(REGISTRY).values(
                id=f"started-{base}", unit=UNIT, kind="item", table_name="nora_pass_output"))
            await conn.execute(sa.insert(NORA_PASS_OUTPUT).values(
                id=f"started-{base}", graph_id=f"started-{base}", unit=UNIT, kind="item",
                basis="observed", state="live", exposure="internal", writer="SqlActStore",
                origin_room=room, identities=[], lineage={}, occurred_at=AT, asserted_at=AT,
                output_kind="started", content=started, **{"pass": said_by}))
        return
    backend.versions += [FakeGraphVersion(row, recorded_at=AT) for row in (
        GraphRow(UNIT, now, "intention", "intention", "ended" if ended else "open", AT,
                 asserted_at=AT, replaces=base, origin_room=f"signal:{ROOM}",
                 exposure="external", ended_at=ended, image={
                     "content": now, "identities": [], "occasion": occasion, "pass": said_by}),
        GraphRow(UNIT, request, "item", "messages", "live", AT, asserted_at=AT, origin_room=room,
                 exposure="external", image={"person_id": PERSON}),
        GraphRow(UNIT, f"started-{base}", "item", "nora_pass_output", "live", AT, asserted_at=AT,
                 origin_room=room, exposure="internal",
                 image={"pass": said_by, "output_kind": "started", "content": started}),
        GraphRow(UNIT, f"edge:{now}", "edge", "edge", "live", AT, asserted_at=AT,
                 origin_room=f"signal:{ROOM}", exposure="external",
                 edge=GraphEdge(now, request, "cites"), image={}))]


@pytest.mark.parametrize("kind", ["sql", "fake"])
async def test_a_row_changed_too_often_to_follow_is_not_told_as_if_it_were_none(
    kind, scenario, monkeypatch,
):
    backend = await _member_backend(kind, scenario)
    for turn in range(4):
        await _member_row(scenario, backend, f"plan-{turn}", kind="intention", replaced=turn < 3,
                          replaces=f"plan-{turn - 1}" if turn else None)
    async with backend.open_member(UNIT, OTHER, GraphReadTime(AT), _BUDGET) as read:
        assert [row.graph_id for _, row in (await read.current(("plan-0",))).values] == ["plan-3"]
        follow_at_most(monkeypatch, 2)
        cut = await read.current(("plan-0", "plan-3"))
    assert (cut.status, cut.cause) == ("partial", REVISIONS_UNREAD)
    assert [key for key, _ in cut.values] == ["plan-3"]
