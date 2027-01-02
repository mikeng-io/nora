"""Graph read contracts exercised against committed synthetic graph rows."""

from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.lineage import LineagePolicy
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocations import _graph_keys, read_revocations_in
from nora.infra.sql.schema import MESSAGES, ROW_HISTORY
from nora.memory import (
    REVISIONS_UNREAD,
    EntityGraphKey,
    GraphReadBudget,
    GraphReadTime,
    GraphRow,
    GraphStop,
    MessageGraphKey,
)
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.adapters.query_engine_search import _search_scope
from nora.memory.domain.query_engine import NEWER_ITEMS, GraphEdge, GraphQueryEngine
from nora.memory.domain.retrieval import ReadingRoom, RetrievalUnavailableError
from nora.memory.wire import graph_query_engine
from nora.subject import sandbox_as_of
from nora.testing import FakeGraphQueryEngine, FakeGraphVersion
from tests.builders import HONG_KONG
from tests.fixtures.revision_bound import follow_at_most
from tests.infra.test_item_registration import _registration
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
    claim_values,
    references,
    write_edge,
)
from tests.infra.test_retrieval_scope import scenario as scope_scenario

scenario = scope_scenario

_BEFORE = "revision-before"
_AFTER = "revision-after"
_CONTROL = "unrelated-claim"
_DEPENDENT = "separate-dependent-claim"
_SENTINEL = {"text": "generated forgotten claim content"}
_BUDGET = GraphReadBudget(anchors=20, candidates=40, edges=20, rows=20, seconds=10)


@pytest.fixture(params=["sql", "fake"])
def query_backend(request, scenario):
    if request.param == "sql":
        access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
        lineage = LineagePolicy.from_policy(scenario.policy, access=access)
        return graph_query_engine(scenario.engine, access, lineage, zone=HONG_KONG)
    return FakeGraphQueryEngine(
        {("signal", room): UNIT for room in (ROOM, OTHER_ROOM, DM)},
        direct_rooms=frozenset({("signal", DM)}), zone=HONG_KONG,
    )


async def _put(
    scenario,
    backend: GraphQueryEngine,
    graph_id: str,
    *,
    unit: str = UNIT,
    denied: bool = False,
    subjects: tuple[str, ...] = (),
    at=AT,
):
    content = {"text": "generated query contract content"}
    if isinstance(backend, FakeGraphQueryEngine):
        backend.versions.append(
            FakeGraphVersion(
                GraphRow(unit, graph_id, "claim", "claim", "live", at,
                         image={"content": content, "identities": subjects},
                         exposure="operator" if denied else "internal"),
                recorded_at=at,
            )
        )
    else:
        await scenario.claim(
            graph_id,
            unit=unit,
            exposure="operator" if denied else "internal",
            identities=list(subjects),
            asserted_at=at,
            content=content,
        )


async def test_scope(query_backend, scenario):
    await _put(scenario, query_backend, "shared-key")
    await _put(scenario, query_backend, "shared-key", unit="other-unit")
    await _put(scenario, query_backend, "foreign-key", unit="other-unit")
    await _put(scenario, query_backend, "denied-key", denied=True)
    await _put(scenario, query_backend, "subject-key", subjects=(PERSON,))
    time = GraphReadTime(AT)
    async with query_backend.open_audience(READ, frozenset(), time, _BUDGET) as read:
        opened = await read.open_rows(("shared-key", "foreign-key", "denied-key"))
        assert opened.status == "ok"
        assert [(row.graph_id, row.unit) for row in opened.values] == [("shared-key", UNIT)]
        assert opened.values[0].image["content"] == {"text": "generated query contract content"}
    with pytest.raises(RetrievalUnavailableError, match="reading_room_unavailable"):
        async with query_backend.open_audience(
            replace(READ, expected_unit="other-unit"),
            frozenset(),
            time,
            _BUDGET,
        ):
            pytest.fail("a request changed the unit proved by its audience")
    async with query_backend._open_unit(UNIT, "subject", time, _BUDGET, subject=PERSON) as read:
        subject = await read.open_rows(("subject-key", "foreign-key"))
        assert [(row.unit, row.graph_id) for row in subject.values] == [(UNIT, "subject-key")]
    for acquire in (query_backend.open_mechanical, query_backend.open_operator):
        async with acquire("other-unit", time, _BUDGET) as read:
            opened = await read.open_rows(("shared-key", "subject-key"))
            assert [(row.unit, row.graph_id) for row in opened.values] == [
                ("other-unit", "shared-key"),
            ]


async def test_time_snapshot(query_backend, scenario):
    await _put(scenario, query_backend, "held")
    async with query_backend.open_audience(READ, frozenset(), GraphReadTime(AT), _BUDGET) as read:
        assert [row.graph_id for row in (await read.open_rows(("held",))).values] == ["held"]
        await _put(scenario, query_backend, "committed-later")
        again = await read.open_rows(("held", "committed-later"))
        assert again.status == "ok"
        assert [row.graph_id for row in again.values] == ["held"]
    async with query_backend.open_audience(READ, frozenset(), GraphReadTime(AT), _BUDGET) as read:
        acquired = await read.open_rows(("held", "committed-later"))
        assert acquired.status == "ok"
        assert [row.graph_id for row in acquired.values] == ["held", "committed-later"]


async def test_time_snapshot_reports_missing_history_path(query_backend, scenario):
    await _put(scenario, query_backend, "present-at-cut")
    cut = await scenario.now()
    time = GraphReadTime(cut, system_at=cut)
    async with query_backend.open_audience(READ, frozenset(), time, _BUDGET) as read:
        before = await read.open_rows(("present-at-cut",))
        assert (before.status, tuple(row.graph_id for row in before.values)) == (
            "ok", ("present-at-cut",),
        )
    if isinstance(query_backend, FakeGraphQueryEngine):
        query_backend.history_available = False
    else:
        async with scenario.engine.begin() as conn:
            await conn.exec_driver_sql("DROP INDEX idx_q_history_graph_at")
    async with query_backend.open_audience(READ, frozenset(), time, _BUDGET) as read:
        unavailable = await read.open_rows(("present-at-cut",))
        assert (unavailable.status, unavailable.values, unavailable.cause) == (
            "unavailable", (), "history_index_unavailable",
        )


async def test_revocation_snapshot_is_fixed_at_acquisition(query_backend, scenario):
    await _put(scenario, query_backend, "at-acquisition")
    time = GraphReadTime(AT, event_ceiling=AT)
    async with query_backend.open_audience(READ, frozenset(), time, _BUDGET) as read:
        if isinstance(query_backend, FakeGraphQueryEngine):
            query_backend.revocations.add((UNIT, "at-acquisition"))
        else:
            intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph,
                                     zone=HONG_KONG)
            await intake.forget(unit=UNIT, author=PERSON, targets=("at-acquisition",), at=AT)
        held = await read.open_rows(("at-acquisition",))
        assert held.status == "ok"
        assert [row.graph_id for row in held.values] == ["at-acquisition"]
    async with query_backend.open_audience(READ, frozenset(), time, _BUDGET) as read:
        hidden = await read.open_rows(("at-acquisition",))
        assert (hidden.status, hidden.values) == ("ok", ())


async def test_window_bounds(query_backend, scenario):
    await _put(scenario, query_backend, "existing")
    await _put(scenario, query_backend, "future", at=AT + timedelta(seconds=1))
    time = GraphReadTime(AT, event_ceiling=AT)
    budget = replace(_BUDGET, anchors=2)
    async with query_backend.open_audience(READ, frozenset(), time, budget) as read:
        selected = await read.open_rows(("existing", "future"))
        assert selected.status == "ok"
        assert [row.graph_id for row in selected.values] == ["existing"]
        exhausted = await read.open_rows(("existing", "future", "unexamined"))
        assert (exhausted.status, exhausted.stop) == ("ok", GraphStop("open", "anchors"))
        assert selected.whole and not exhausted.whole
        empty = await read.open_rows(("missing",))
        assert (empty.status, empty.values) == ("ok", ())


async def _append_revision(scenario, backend, prior, successor, recorded_at):
    if isinstance(backend, FakeGraphQueryEngine):
        old = next(
            version
            for version in backend.versions
            if version.row.graph_id == prior and version.superseded_at is None
        )
        backend.versions.remove(old)
        backend.versions.extend(
            (
                replace(old, superseded_at=recorded_at),
                replace(old, row=replace(old.row, state="superseded"), recorded_at=recorded_at),
                FakeGraphVersion(
                    replace(old.row, graph_id=successor, replaces=prior),
                    recorded_at=recorded_at,
                ),
            )
        )
    else:
        await _revise(scenario, prior, successor)


async def test_exact_revision(query_backend, scenario, monkeypatch):
    await _put(scenario, query_backend, "predecessor")
    cut = await scenario.now()
    await _append_revision(
        scenario, query_backend, "predecessor", "next", cut + timedelta(seconds=1)
    )
    await _append_revision(
        scenario,
        query_backend,
        "next",
        "head",
        cut + timedelta(seconds=2),
    )
    async with query_backend.open_audience(READ, frozenset(), GraphReadTime(cut), _BUDGET) as read:
        original = await read.open_rows(("predecessor",))
        assert original.status == "ok"
        assert [(row.graph_id, row.state) for row in original.values] == [
            ("predecessor", "superseded"),
        ]
        resolved = await read.resolve_rows(("predecessor",))
        assert resolved.status == "ok"
        assert [row.graph_id for row in resolved.values] == ["head"]
    past = GraphReadTime(cut, system_at=cut)
    async with query_backend.open_audience(READ, frozenset(), past, _BUDGET) as read:
        held = await read.resolve_rows(("predecessor", "head"))
        assert held.status == "ok"
        assert [(row.graph_id, row.state) for row in held.values] == [("predecessor", "live")]
    await _put(scenario, query_backend, "beside")
    follow_at_most(monkeypatch, 1)
    async with query_backend.open_audience(READ, frozenset(), GraphReadTime(cut), _BUDGET) as read:
        incomplete = await read.resolve_rows(("predecessor", "beside"))
        assert (incomplete.status, incomplete.cause) == ("partial", REVISIONS_UNREAD)
        assert incomplete.stop is None, "nobody knows which one stands: that is no bound"
        assert [row.graph_id for row in incomplete.values] == ["beside"], "only its own row is cut"
    async with query_backend.open_audience(
            READ, frozenset(), GraphReadTime(cut), replace(_BUDGET, anchors=1)) as read:
        both = await read.resolve_rows(("predecessor", "beside"))
        assert both.reasons == ("revisions_anchors", REVISIONS_UNREAD)


async def _put_item(scenario, backend, key, *, person=PERSON, room=ROOM, at=None, text=""):
    if at is None:
        at = AT + timedelta(seconds=1)
    if isinstance(backend, FakeGraphQueryEngine):
        image = {"identities": (person,), "origin_room": room, "body": text}
        row = GraphRow(UNIT, key, "item", "messages", "live", at, image=image, asserted_at=at)
        backend.versions.append(FakeGraphVersion(row, recorded_at=at, text=text))
    else:
        await scenario.item(key, text, room=room, at=at, person=person)


async def test_newer_items_of_a_room_are_counted_for_each_time_and_no_further_than_needed(
        query_backend, scenario):
    for n in range(1, NEWER_ITEMS + 4):
        await _put_item(scenario, query_backend, f"same-room-{n:02}", at=AT + timedelta(seconds=n))
    await _put_item(scenario, query_backend, "different-room", room=OTHER_ROOM)
    until = AT + timedelta(minutes=1)
    last = AT + timedelta(seconds=NEWER_ITEMS + 1)
    async with query_backend.open_audience(
        READ, frozenset(), GraphReadTime(until), replace(_BUDGET, candidates=64)
    ) as read:
        counted = await read.newer_items(ROOM, (AT, last, until), until)
        assert (counted.status, counted.values) == ("ok", (NEWER_ITEMS + 1, 2, 0))
        unavailable = await read.newer_items("unproved-room", (AT,), until)
        assert unavailable.status == "unavailable"
    cap = replace(_BUDGET, candidates=2)
    async with query_backend.open_audience(READ, frozenset(), GraphReadTime(until), cap) as read:
        stopped = await read.newer_items(ROOM, (AT, last), until)
        assert (stopped.status, stopped.values, stopped.stop) == (
            "ok", (None, 2), GraphStop("range", "candidates"))


async def test_later_evidence(query_backend, scenario):
    await _put(scenario, query_backend, "reached-claim")
    for key, person, offset in (
        ("typed-identity", PERSON, 1),
        ("explicit-link", OTHER, 2),
        ("unrelated", OTHER, 3),
        ("replay-future", PERSON, 4),
        ("earlier", PERSON, -1),
    ):
        await _put_item(
            scenario, query_backend, key, person=person, at=AT + timedelta(seconds=offset)
        )
    if isinstance(query_backend, FakeGraphQueryEngine):
        query_backend.versions.append(
            FakeGraphVersion(
                GraphRow(
                    UNIT,
                    "subject",
                    "entity",
                    "entity",
                    "admitted",
                    AT,
                    pointer=("identity", PERSON),
                ),
                recorded_at=AT,
            )
        )
        for src in ("reached-claim", "explicit-link"):
            query_backend.versions.append(
                FakeGraphVersion(
                    GraphRow(
                        UNIT,
                        f"link-{src}",
                        "edge",
                        "edge",
                        "live",
                        AT,
                        edge=GraphEdge(src, "subject", "about"),
                    ),
                    recorded_at=AT,
                )
            )
    else:
        await scenario.entity("subject", pointer_kind="identity", pointer_ref=PERSON)
        await write_edge(scenario, "reached-claim", "subject", "about")
        await write_edge(scenario, "explicit-link", "subject", "about")
    ceiling = AT + timedelta(seconds=3)
    time = GraphReadTime(ceiling, event_ceiling=ceiling)
    async with query_backend.open_audience(READ, frozenset(), time, _BUDGET) as read:
        evidence = await read.later_items("reached-claim", AT + timedelta(seconds=5))
        assert evidence.status == "ok"
        assert [row.graph_id for row in evidence.values] == ["explicit-link", "typed-identity"]


async def test_load(query_backend, scenario):
    await _put(scenario, query_backend, "root")
    await _put(scenario, query_backend, "hidden", denied=True)
    if isinstance(query_backend, FakeGraphQueryEngine):
        native_id = 314
        query_backend.versions.extend((
            FakeGraphVersion(GraphRow(
                UNIT, "message", "item", "messages", "live", AT,
                image={"id": native_id, "origin_room": ROOM, "body": "synthetic text"},
            ), recorded_at=AT),
            FakeGraphVersion(GraphRow(
                UNIT, "subject", "entity", "entity", "admitted", AT,
                image={"pointer_kind": "identity", "pointer_ref": PERSON},
                pointer=("identity", PERSON),
            ), recorded_at=AT),
            FakeGraphVersion(GraphRow(
                UNIT, "edge:about:root:subject", "edge", "edge", "live", AT,
                edge=GraphEdge("root", "subject", "about"),
            ), recorded_at=AT),
            FakeGraphVersion(GraphRow(
                UNIT, "edge:cites:root:hidden", "edge", "edge", "live", AT,
                edge=GraphEdge("root", "hidden", "cites"),
            ), recorded_at=AT),
        ))
    else:
        await scenario.item("message", "synthetic text")
        await scenario.entity("subject", pointer_kind="identity", pointer_ref=PERSON)
        await write_edge(scenario, "root", "subject", "about")
        await write_edge(scenario, "root", "hidden", "cites")
        async with scenario.engine.connect() as conn:
            native_id = (await conn.execute(sa.select(MESSAGES.c.id).where(
                MESSAGES.c.unit == UNIT, MESSAGES.c.graph_id == "message",
            ))).scalar_one()

    time = GraphReadTime(AT)
    async with query_backend.open_audience(READ, frozenset(), time, _BUDGET) as read:
        edges = await read.edges(("root",), ("about", "cites"))
        assert (edges.status, tuple(row.edge for row in edges.values)) == (
            "ok", (GraphEdge("root", "subject", "about"),),
        )
        messages = await read.message_keys((native_id + 1, native_id))
        assert (messages.status, messages.values) == (
            "ok", (MessageGraphKey(native_id, "message"),),
        )
        entities = await read.entity_keys((("identity", PERSON), ("identity", OTHER)))
        assert (entities.status, entities.values) == (
            "ok", (EntityGraphKey("identity", PERSON, "subject"),),
        )
        rows = await read.open_rows(("root", "message", "hidden"))
        assert rows.status == "ok"
        assert [(row.graph_id, row.image is not None) for row in rows.values] == [
            ("root", True), ("message", True),
        ]


async def test_sparse_search(query_backend, scenario):
    query = "generated rare needle"
    for key, denied in (("denied-a", True), ("denied-b", True), ("eligible", False)):
        await _put(scenario, query_backend, key, denied=denied)
    if isinstance(query_backend, FakeGraphQueryEngine):
        query_backend.versions = [replace(v, text=query) for v in query_backend.versions]
    else:
        async with scenario.engine.begin() as conn:
            await conn.execute(
                sa.update(CLAIM)
                .where(
                    CLAIM.c.unit == UNIT,
                    CLAIM.c.id.in_(("denied-a", "denied-b", "eligible")),
                )
                .values(content={"text": query})
            )
    budget = replace(_BUDGET, rows=1)
    async with query_backend.open_audience(READ, frozenset(), GraphReadTime(AT), budget) as read:
        hits = await read.lexical(query)
        assert hits.status == "ok"
        assert [row.graph_id for row in hits.values] == ["eligible"]
        empty = await read.lexical("pluto landscape observatory")
        assert (empty.status, empty.values) == ("ok", ())
    short = replace(budget, candidates=1)
    await _put_item(scenario, query_backend, "eligible-more", text=query)
    async with query_backend.open_audience(READ, frozenset(), GraphReadTime(AT), short) as read:
        bounded = await read.lexical(query)
        assert bounded.status == "ok"
        assert [row.graph_id for row in bounded.values] == ["eligible"]


async def test_sparse_search_vector(query_backend, scenario):
    await _put(scenario, query_backend, "denied", denied=True)
    await _put(scenario, query_backend, "permitted")
    needle = [1.0, *([0.0] * 2047)]
    runner_up = [0.5, 0.5, *([0.0] * 2046)]
    if isinstance(query_backend, FakeGraphQueryEngine):
        query_backend.versions = [
            replace(row, embedding=tuple(embedding), embedding_model="synthetic")
            for row, embedding in zip(query_backend.versions, (needle, runner_up), strict=True)
        ]
    else:
        async with scenario.engine.begin() as conn:
            for key, embedding in (("denied", needle), ("permitted", runner_up)):
                await conn.execute(sa.update(GRAPH_SEARCH).where(
                    GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.graph_id == key,
                ).values(embedding=embedding, embedding_model="synthetic"))
    budget = replace(_BUDGET, rows=1)
    async with query_backend.open_audience(READ, frozenset(), GraphReadTime(AT), budget) as read:
        hits = await read.vector(needle, "synthetic")
        assert (hits.status, tuple(row.graph_id for row in hits.values)) == (
            "ok", ("permitted",),
        )


async def test_sql_room_lineage_never_removes_an_admitted_search_candidate(scenario):
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    lineage = LineagePolicy.from_policy(scenario.policy, access=access)
    engine = graph_query_engine(scenario.engine, access, lineage, zone=HONG_KONG)
    fixtures = {
        "own-bare-room": [["message", None, ROOM]],
        "own-qualified-room": {"row": [["message", None, f"signal:{ROOM}"]]},
        "different-room": {"row": [["message", None, OTHER_ROOM]]},
        "unknown-room": [["message", None, "signal:other-generated-room"]],
        "multiple-sections": {"row": [["message", None, ROOM]], "summary": []},
        "unresolved": [["message", 14, OTHER_ROOM]],
        "nested": [["perception", None, ROOM, [["message", None, ROOM]]]],
        "empty-list": [],
        "empty-object": {},
        "malformed": {"row": True},
    }
    for key, row_lineage in fixtures.items():
        await scenario.exchange(key, lineage=row_lineage)
    await scenario.exchange("direct-item", room=DM, dm=True, lineage=[["message", None, DM]])
    await scenario.claim("direct-claim", origin_room=DM, lineage=[["message", None, DM]])
    keys = (*fixtures, "direct-item", "direct-claim")
    for room in (READ, ReadingRoom("signal", OTHER_ROOM), ReadingRoom("signal", DM)):
        async with engine.open_audience(room, frozenset(), GraphReadTime(AT), _BUDGET) as read:
            result = await read.open_rows(keys, projection="structure")
            assert result.status == "ok"
            admitted = {row.graph_id for row in result.values}
            predicate = _search_scope(UNIT, GraphReadTime(AT), read._audience.scope)
            candidates = set(await read._conn.scalars(sa.select(GRAPH_SEARCH.c.graph_id).where(
                GRAPH_SEARCH.c.graph_id.in_(keys),
                *predicate,
            )))
            assert admitted <= candidates, (room, admitted - candidates)
            assert "unknown-room" not in candidates
            # What no source names is still found in its own room, and only there.
            assert ({"empty-list", "empty-object"} <= candidates) == (room is READ)
            assert ("direct-claim" in candidates) == (room.conversation_id == DM)


async def test_exact_vector_scope_fills_slots_after_a_lineage_denial(query_backend, scenario):
    query = [1.0, *([0.0] * 2047)]
    runner_up = [0.99, 0.01, *([0.0] * 2046)]
    if isinstance(query_backend, FakeGraphQueryEngine):
        await _put(scenario, query_backend, "lineage-denied")
        await _put(scenario, query_backend, "allowed")
        denied, allowed = query_backend.versions
        query_backend.versions = [
            replace(denied, embedding=tuple(query), embedding_model="synthetic",
                    audience_rooms=frozenset({OTHER_ROOM})),
            replace(allowed, embedding=tuple(runner_up), embedding_model="synthetic"),
        ]
    else:
        # The nested requirement reaches full admission without a simple SQL room witness.
        await scenario.claim("lineage-denied", lineage=[
            ["perception", None, ROOM, [["message", None, OTHER_ROOM]]],
        ])
        await scenario.claim("allowed")
        async with scenario.engine.begin() as conn:
            for key, vector in (("lineage-denied", query), ("allowed", runner_up)):
                await conn.execute(sa.update(GRAPH_SEARCH).where(
                    GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.graph_id == key,
                ).values(embedding=vector, embedding_model="synthetic"))
    budget = replace(_BUDGET, candidates=1, rows=1)
    async with query_backend.open_audience(READ, frozenset(), GraphReadTime(AT), budget) as read:
        got = await read.vector(query, "synthetic")
        assert (got.status, [row.graph_id for row in got.values]) == ("ok", ["allowed"])


async def test_revocation_structure(query_backend, scenario):
    await _put(scenario, query_backend, "forgotten", subjects=(PERSON,))
    await _put(scenario, query_backend, "allowed", subjects=(PERSON,))
    await _put(scenario, query_backend, "allowed", unit="other-unit", subjects=(PERSON,))
    await _put(scenario, query_backend, "other-subject", subjects=(OTHER,))
    if isinstance(query_backend, FakeGraphQueryEngine):
        query_backend.revocations.add((UNIT, "forgotten"))
    else:
        intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG)
        await intake.forget(unit=UNIT, author=PERSON, targets=("forgotten",), at=AT)
    time = GraphReadTime(AT)
    async with query_backend.open_audience(READ, frozenset(), time, _BUDGET) as read:
        result = await read.open_rows(("forgotten", "allowed"))
        assert result.status == "ok"
        assert [row.graph_id for row in result.values] == ["allowed"]
    async with query_backend._open_unit(UNIT, "subject", time, _BUDGET, subject=PERSON) as read:
        result = await read.open_rows(("forgotten", "allowed", "other-subject"))
        assert result.status == "ok"
        assert [(row.unit, row.graph_id) for row in result.values] == [(UNIT, "allowed")]
    for open_unit in (query_backend.open_mechanical, query_backend.open_operator):
        async with open_unit(UNIT, time, _BUDGET) as read:
            structure = await read.open_rows(("forgotten", "allowed"), projection="structure")
            assert structure.status == "ok"
            assert [row.graph_id for row in structure.values] == ["forgotten", "allowed"]
            assert all(row.image is None for row in structure.values)
            content = await read.open_rows(("forgotten",))
            assert (content.status, content.cause) == ("unavailable", "revoked_content")
            assert all(row.image is None for row in content.values)


async def _revise(scenario, before, after):
    await scenario.graph.revise(
        CLAIM,
        claim_values(
            after,
            replaces=before,
            occurred_at=AT + timedelta(seconds=1),
            content=_SENTINEL,
            identities=[PERSON],
        ),
    )


async def _graph_ids(scenario, *ids, **kwargs):
    bounds = kwargs.pop("bounds", BOUNDS)
    result = await scenario.service().retrieve(READ, references(*ids), bounds, **kwargs)
    assert result.status in {"ok", "partial"}, result
    return {row.graph_id for row in result.rows}


async def _revision_history(scenario):
    h = ROW_HISTORY.c
    async with scenario.engine.connect() as conn:
        rows = await conn.execute(
            sa.select(h.image, h.recorded_at, h.superseded_at, h.op)
            .where(
                h.table_name == "claim",
                h.image["id"].astext == _BEFORE,
            )
            .order_by(h.id)
        )
        return rows.all()


@pytest.mark.parametrize(
    "action",
    ["forget-head", "hide-head", "forget-predecessor"],
    ids=lambda action: f"revocation-structure-{action}",
)
async def test_current_claim_revocation_applies_in_all_modes(
    scenario,
    clean_pg_url,
    pg_template,
    action,
):
    await scenario.claim(_BEFORE, content=_SENTINEL, identities=[PERSON])
    await scenario.claim(_CONTROL)
    cut = await scenario.now()
    await _revise(scenario, _BEFORE, _AFTER)
    await scenario.claim(_DEPENDENT)
    # A held edge can predate the admission rule that restricts citation targets.
    await write_edge(scenario, _DEPENDENT, _AFTER, "cites")
    assert await _graph_ids(scenario, _AFTER, _CONTROL, _DEPENDENT) == {
        _AFTER,
        _CONTROL,
        _DEPENDENT,
    }
    predecessor_history = await _revision_history(scenario)
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG)
    if action == "hide-head":
        await intake.dispute(unit=UNIT, author=PERSON, claim_id=_AFTER, at=AT)
    else:
        target = _BEFORE if action == "forget-predecessor" else _AFTER
        await intake.forget(unit=UNIT, author=PERSON, targets=(target,), at=AT)

    assert await _revision_history(scenario) == predecessor_history
    assert await _graph_ids(scenario, _AFTER, _CONTROL, _DEPENDENT) == {_CONTROL, _DEPENDENT}
    dependent = await scenario.service().retrieve(READ, references(_DEPENDENT), BOUNDS)
    (retained,) = dependent.rows
    assert not retained.evidence
    assert not retained.edges
    assert await _graph_ids(scenario, _BEFORE, _CONTROL, as_of=cut) == {_CONTROL}
    replay = replace(BOUNDS, ceiling=AT + timedelta(seconds=2))
    assert await _graph_ids(scenario, _AFTER, _CONTROL, bounds=replay) == {_CONTROL}
    async with scenario.engine.connect() as conn:
        live_overlay = await read_revocations_in(conn)
        previous_keys = await _graph_keys(conn, indexed=False)
        assert live_overlay.keys == previous_keys
        assert (UNIT, "graph", _BEFORE) in live_overlay.keys
        assert (UNIT, "graph", _AFTER) in live_overlay.keys
        indexed = await conn.scalars(
            sa.select(GRAPH_SEARCH.c.graph_id).where(
                GRAPH_SEARCH.c.unit == UNIT,
            )
        )
        # The request to forget or dispute is the unit's first item, so its own row is there.
        assert set(indexed) == {_CONTROL, _DEPENDENT, f"{UNIT}:unit:{UNIT}"}

    async with sandbox_as_of(
        clean_pg_url,
        cut,
        revocation_authority_url=clean_pg_url,
        template=pg_template,
    ) as (url, _report):
        held = create_sql_engine(url)
        try:
            assert await _graph_ids(replace(scenario, engine=held), _BEFORE, _CONTROL) == {_CONTROL}
        finally:
            await held.dispose()


async def test_revision_appended_after_forgetting_predecessor_inherits_hide(scenario):
    await scenario.claim(_BEFORE, content=_SENTINEL, identities=[PERSON])
    await _revise(scenario, _BEFORE, _AFTER)
    await scenario.claim(_CONTROL)
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph, zone=HONG_KONG)
    await intake.forget(unit=UNIT, author=PERSON, targets=(_BEFORE,), at=AT)
    appended = "revision-appended"
    await _revise(scenario, _AFTER, appended)
    assert await _graph_ids(scenario, appended, _CONTROL) == {_CONTROL}
    async with scenario.engine.connect() as conn:
        assert (
            await conn.scalar(
                sa.select(CLAIM.c.state).where(
                    CLAIM.c.unit == UNIT,
                    CLAIM.c.id == appended,
                )
            )
            == "hidden"
        )
        indexed = await conn.scalars(
            sa.select(GRAPH_SEARCH.c.graph_id).where(
                GRAPH_SEARCH.c.unit == UNIT,
            )
        )
        assert set(indexed) == {_CONTROL, f"{UNIT}:unit:{UNIT}"}


async def _scoped_message(scenario, backend, key, room, *, dm=False):
    if isinstance(backend, FakeGraphQueryEngine):
        backend.versions.append(FakeGraphVersion(
            GraphRow(UNIT, key, "item", "messages", "live", AT, origin_room=room,
                     image={"conversation_type": "dm" if dm else "group"}),
            recorded_at=AT,
        ))
    else:
        await scenario.item(key, room=room, dm=dm, person=OTHER if dm else PERSON)


async def test_a_wake_reads_every_room_of_its_unit(query_backend, scenario):
    await _scoped_message(scenario, query_backend, "first", ROOM)
    await _scoped_message(scenario, query_backend, "second", OTHER_ROOM)
    reading = ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)
    try:
        time = GraphReadTime(AT)
        async with query_backend.open_audience(reading, frozenset(), time, _BUDGET) as read:
            result = await read.open_rows(("first", "second"))
    except RetrievalUnavailableError as exc:
        pytest.fail(f"unit read unavailable: {exc}")
    assert tuple(row.graph_id for row in result.values) == ("first", "second")


async def test_a_unit_read_never_opens_a_direct_room(query_backend, scenario):
    await _scoped_message(scenario, query_backend, "allowed", ROOM)
    await _scoped_message(scenario, query_backend, "private", DM, dm=True)
    await _scoped_message(scenario, query_backend, "unplaced", "unplaced-fixture")
    if isinstance(query_backend, FakeGraphQueryEngine):
        query_backend.versions.append(FakeGraphVersion(
            GraphRow(UNIT, "private-exchange", "aggregate", "graph_exchange", "live", AT,
                     origin_room=DM), recorded_at=AT,
        ))
    else:
        await scenario.exchange("private-exchange", room=DM, dm=True, person=OTHER)
    reading = ReadingRoom("", "", expected_unit=UNIT, whole_unit=True)
    try:
        time = GraphReadTime(AT)
        async with query_backend.open_audience(reading, frozenset(), time, _BUDGET) as read:
            result = await read.open_rows(("allowed", "private", "private-exchange", "unplaced"))
    except RetrievalUnavailableError as exc:
        pytest.fail(f"unit read unavailable: {exc}")
    assert tuple(row.graph_id for row in result.values) == ("allowed",)
