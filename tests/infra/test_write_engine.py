"""The write engine at its port, and the functions other writers call on their own connection."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    EDGE,
    ENTITY,
    GRAPH_STIMULUS,
    INTENTION,
    REGISTRY,
)
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.graph_writes import note_dependents, write_edges
from nora.memory.adapters.admission_rows import SqlAdmissionRows
from nora.memory.adapters.graph_store import SqlCognitiveGraph
from nora.memory.adapters.write_engine import SqlGraphWriteEngine
from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.admission import (
    Admitted,
    Refusal,
    decide_admission,
    row_references,
)
from nora.memory.domain.admission_ports import Stored, Unavailable
from nora.memory.domain.admission_proposals import (
    AddEdge,
    CloseIntention,
    ResolvedReferences,
    Retire,
    Revise,
    Scope,
)
from nora.memory.domain.write_engine import WriteContext
from tests.infra.test_cognitive_graph_admission import (
    CLAIM_PROPOSAL,
    PASS,
    TOPIC,
    _about,
    _authority,
    _rows,
)
from tests.infra.test_cognitive_graph_admission import engine as engine

OPERATOR = replace(
    PASS, room=None, occasion="operator", writer="operator", **{"pass_id": "operator:1"})
JUDGED = {"basis": "inferred", "scope": Scope("u"), "reasoning": "deduced", "confidence": "high"}


async def _write(engine, proposal, *, by=PASS, topics=(), shown=(), graph=None):
    """What the engine answers to a proposal as admission decides it."""
    persons, policy, _guard = _authority()
    named = frozenset().union(*map(row_references, (proposal, *topics)))
    rows = await SqlAdmissionRows(engine, AdmissionIdentity(persons, policy)).read("u", named)
    seen = {"item-1", *rows, *shown}
    decided = decide_admission(
        proposal, by, seen, rows, ResolvedReferences({}, {}), topics=topics)
    assert isinstance(decided, Admitted), decided
    writes = SqlGraphWriteEngine(engine, graph or SqlCognitiveGraph(engine))
    return await writes.write(WriteContext.of_pass(by, seen), decided)


async def _held(engine, *rows: dict, table: sa.Table = CLAIM) -> None:
    for row in rows:
        await SqlCognitiveGraph(engine).create(table, {
            "kind": table.name, "unit": "u", "basis": "inferred", "reasoning": "deduced",
            "confidence": "high", "exposure": "external", "writer": "fixture",
            **({"state": "live", "part": "fact", "content": "generated"} if table is CLAIM else {}),
            **row,
        })


async def test_an_added_claim_is_stored_with_its_place_its_evidence_and_its_support(engine) -> None:
    assert await _write(engine, CLAIM_PROPOSAL) == Stored("claim-1")
    registry, [edge] = await _rows(engine, REGISTRY), (await _rows(engine, EDGE)).values()
    assert {"claim-1", edge["id"]} <= registry.keys()
    assert (edge["src_id"], edge["dst_id"], edge["type"]) == ("claim-1", "item-1", "cites")
    async with engine.connect() as conn:
        assert await conn.scalar(sa.select(CLAIM_SUPPORT.c.support_count)) == 1


async def test_an_edge_joins_two_rows_and_changes_neither(engine) -> None:
    await _held(engine, {"id": "a"}, {"id": "b"})
    before = await _rows(engine, CLAIM)
    link = AddEdge(id="joined", type="draws_on", source="a", target="b", **JUDGED)
    assert await _write(engine, link) == Stored("joined")
    joined = (await _rows(engine, EDGE))["joined"]
    assert (joined["src_id"], joined["dst_id"], joined["type"]) == ("a", "b", "draws_on")
    assert await _rows(engine, CLAIM) == before


async def test_a_revision_keeps_the_old_row_and_has_what_rests_on_it_weighed_again(engine) -> None:
    await _held(engine, {"id": "a"}, {"id": "b"})
    await _write(engine, AddEdge(id="joined", type="draws_on", source="b", target="a", **JUDGED))
    change = Revise(base="a", replacement=CLAIM_PROPOSAL)
    assert await _write(engine, change) == Stored("claim-1", "a")
    claims = await _rows(engine, CLAIM)
    assert (claims["a"]["state"], claims["claim-1"]["state"]) == ("superseded", "live")
    async with engine.connect() as conn:
        told = (await conn.execute(sa.select(GRAPH_STIMULUS).where(
            GRAPH_STIMULUS.c.kind == "dependency"))).mappings().one()
    assert (told["graph_id"], told["revision_id"], told["dependents"]) == ("a", "claim-1", ["b"])


async def test_a_revision_of_what_was_revised_meanwhile_is_refused_whole(engine) -> None:
    await _held(engine, {"id": "a"})

    class Overtaken(SqlCognitiveGraph):
        async def write_admission(self, *args, **kwargs):
            await SqlCognitiveGraph(engine).revise(
                CLAIM, {**(await _rows(engine, CLAIM))["a"], "id": "first", "replaces": "a"})
            await super().write_admission(*args, **kwargs)

    answer = await _write(
        engine, Revise(base="a", replacement=CLAIM_PROPOSAL), graph=Overtaken(engine))
    assert answer == Refusal("stale_base", "base")
    assert (await _rows(engine, CLAIM)).keys() == {"a", "first"}


async def test_an_ended_claim_keeps_what_it_said(engine) -> None:
    await _held(engine, {"id": "a"})
    assert await _write(engine, Retire(id="over", base="a", **JUDGED)) == Stored("over", "a")
    over = (await _rows(engine, CLAIM))["over"]
    assert (over["state"], over["content"]) == ("retired", "generated")


async def test_an_intention_whose_witness_shows_nothing_stays_open(engine) -> None:
    await _held(engine, {
        "id": "open", "basis": "committed", "state": "open", "owner": "nora", "owed_to": "someone",
        "form": "achieve", "done_when_form": "act_event", "done_when": {"act": "generated"},
        "delivery_mode": "when_it_comes_up", "reasoning": None, "confidence": None,
    }, table=INTENTION)
    writes = SqlGraphWriteEngine(engine, SqlCognitiveGraph(engine))
    close = CloseIntention(id="open", witness="item-1", basis="committed", scope=Scope("u"))
    answer = await writes.write(WriteContext.of_pass(PASS, ("open", "item-1")), close)
    assert answer == Refusal("closing_evidence_not_met", "closing_evidence")
    assert (await _rows(engine, INTENTION))["open"]["state"] == "open"


@pytest.mark.parametrize("broken", [False, True])
async def test_a_claim_and_the_thing_it_is_about_are_stored_together_or_not_at_all(
    engine, broken: bool,
) -> None:
    class Graph(SqlCognitiveGraph):
        async def write_admission(self, table, row, edges, **kwargs):
            edges = [dict(edge, type="no-such-type") for edge in edges] if broken else edges
            await super().write_admission(table, row, edges, **kwargs)

    claim = replace(CLAIM_PROPOSAL, links=(_about("claim-1", TOPIC.id),))
    answer = await _write(engine, claim, topics=(TOPIC,), graph=Graph(engine))
    assert answer == (Unavailable("claim-1", False) if broken else Stored("claim-1"))
    assert (await _rows(engine, ENTITY)).keys() == (set() if broken else {TOPIC.id})
    assert (await _rows(engine, CLAIM)).keys() == (set() if broken else {"claim-1"})


async def test_a_write_whose_commit_got_no_answer_is_unavailable_and_may_be_there(engine) -> None:
    @asynccontextmanager
    async def begin():
        async with engine.begin() as conn:
            yield conn
        raise sa.exc.OperationalError(None, None, OSError("generated"))

    answer = await _write(
        engine, CLAIM_PROPOSAL, graph=SqlCognitiveGraph(SimpleNamespace(begin=begin)))
    assert answer == Unavailable("claim-1", commit_uncertain=True)
    assert "claim-1" in await _rows(engine, CLAIM)


async def test_two_writers_hold_nothing_while_they_wait_for_the_units_claims(engine) -> None:
    lessons = ("lesson-a", "lesson-b")
    await _held(engine, *({"id": key, "part": "lesson"} for key in lessons))
    waiting = sa.text(
        "SELECT pid FROM pg_locks WHERE NOT granted AND locktype = 'advisory' "
        "AND :holder = ANY(pg_blocking_pids(pid))")
    held = sa.text(
        "SELECT count(*) FROM pg_locks WHERE pid = ANY(:pids) AND granted "
        "AND (locktype = 'advisory' OR relation = 'claim'::regclass)")
    async with engine.connect() as holder, engine.connect() as probe:
        await lock_claim_unit(holder, "u")
        pid = await holder.scalar(sa.text("SELECT pg_backend_pid()"))
        writers = [asyncio.create_task(_write(
            engine, Retire(id=f"{key}-over", base=key, **JUDGED), by=OPERATOR)) for key in lessons]
        pids: list[int] = []
        for _ in range(1500):
            pids = list(await probe.scalars(waiting, {"holder": pid}))
            if len(pids) == len(writers):
                break
            await asyncio.sleep(0.02)
        holds = await probe.scalar(held, {"pids": pids})
        await holder.commit()
        answers = await asyncio.gather(*writers)
    assert len(pids) == 2 and holds == 0
    assert answers == [Stored(f"{key}-over", key) for key in lessons]


async def test_another_writer_joins_rows_on_its_own_connection_and_takes_it_all_back(
    engine,
) -> None:
    await _held(engine, {"id": "a"}, {"id": "b"})
    edge = {
        "id": "computed", "unit": "u", "kind": "edge", "basis": "computed", "state": "live",
        "type": "cites", "src_id": "a", "dst_id": "item-1", "writer": "fixture",
        "exposure": "internal",
    }
    async with engine.connect() as conn:
        await write_edges(conn, [edge], {"a": "claim", "item-1": "item"})
        assert await conn.scalar(sa.select(sa.func.count()).select_from(EDGE)) == 1
        await note_dependents(conn, unit="u", base="a", revision="b", room=None, at=None)
        await conn.rollback()
    assert not await _rows(engine, EDGE)
    async with engine.connect() as conn:
        for wrong, kinds in ((edge, {"a": "claim", "item-1": "claim"}),
                             (dict(edge, basis="observed"), {})):
            with pytest.raises(ValueError, match="cites"):
                await write_edges(conn, [wrong], kinds)
