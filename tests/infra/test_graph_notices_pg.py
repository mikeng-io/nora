"""Claims, intentions and their lines, written by their real writers, reach an open stream through
Postgres's own triggers as `graph` `holdings` and `threads` notices, for whoever the member rule
shows the row. The world is the threads world; a test that expects silence publishes a marker,
reads up to it, then lets the stream's grid and a check run before it looks.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
import sqlalchemy as sa

from nora.domain.api import Caller, CallerKind, ContractName
from nora.domain.changes import CHANGES_CHANNEL, Change, ChangeFeed, ChangeKind
from nora.infra.sql.changes import ChangeListener, publish
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.engine import listen_dsn
from nora.memory import HoldingChangeAudience
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.domain.admission_proposals import CreateClaim, Retire, Scope
from nora.memory.domain.holdings import LINE_TYPES, SENT_PARTS
from nora.memory.domain.query_engine import GraphReadBudget, GraphReadTime
from nora.web.v1 import ChangeHub, ChangeTimings
from nora.web.v1.changes import ChangeStream, notice_frame
from tests.infra.test_graph_threads import DM_B, A, B, _Graph, _scopes
from tests.infra.test_graph_threads import scenario as scenario
from tests.infra.test_graph_threads import world as world
from tests.infra.test_live_changes_pg import _Heard
from tests.infra.test_pass_leftovers import RegistrationScope, RuntimeRevisions, SqlItemRegistration
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT

TIMINGS = ChangeTimings(keepalive=1000.0, decide=0.05, check=0.6, check_timeout=0.5, life=1000.0,
                        per_person=3, total=8, slow_bound=10)
COLLECTIONS = ("holdings", "threads")
CONTENT = b"".join(notice_frame(ContractName.GRAPH, name, ChangeKind.CONTENT_CHANGED)
                   for name in COLLECTIONS)
ACCESS = b"".join(notice_frame(ContractName.GRAPH, name, ChangeKind.ACCESS_CHANGED)
                  for name in COLLECTIONS)
#: A holdings change of a unit nobody reads: every stream decides it and is told nothing.
MARKER = Change(ContractName.GRAPH, COLLECTIONS, ("fixture-no-unit", "[]"))


@dataclass
class Live:
    world: Any
    graph: _Graph
    hub: ChangeHub
    heard: _Heard

    @property
    def engine(self) -> Any:
        return self.world.scenario.engine

    async def until_marker(self) -> list[Change | str]:
        """Everything heard before a marker published now; Postgres keeps commit order."""
        async with self.engine.begin() as conn:
            await publish(conn, MARKER)
        seen: list[Change | str] = []
        while (item := await asyncio.wait_for(self.heard.changes.get(), 15)) != MARKER:
            seen.append(item)
        return seen

    async def stream(self, person: str) -> tuple[asyncio.Task[None], asyncio.Queue[bytes]]:
        caller = Caller(kind=CallerKind.PERSON, person_id=person, session_id=f"sess-{person}")
        stream = await self.hub.open(caller, lambda: caller)
        assert isinstance(stream, ChangeStream)
        sent: asyncio.Queue[bytes] = asyncio.Queue()
        return asyncio.get_running_loop().create_task(stream.run(sent.put)), sent

    async def settle(self) -> list[Change | str]:
        """What was published up to now, once every stream's grid and a check have run."""
        published = await self.until_marker()
        await asyncio.sleep(TIMINGS.check * 2)
        return published

    async def told(self, sent: asyncio.Queue[bytes], write: Awaitable[Any],
                   frame: bytes = CONTENT) -> Any:
        """Run one write; the stream hears `frame`, and nothing but `frame`, of it."""
        done = await write
        assert await asyncio.wait_for(sent.get(), 15) == frame
        await self.settle()
        while not sent.empty():
            assert sent.get_nowait() == frame
        return done


@pytest.fixture
async def live(world: Any, clean_pg_url: str) -> AsyncIterator[Live]:
    graph = _Graph(world.scenario)
    hub = ChangeHub({ChangeFeed.HOLDINGS: HoldingChangeAudience(graph.engine, graph.ask)}, TIMINGS)
    heard = _Heard(hub)
    listener = ChangeListener(listen_dsn(clean_pg_url), heard, health_interval=0.2,
                              health_timeout=1.0, backoff=(0.05,))
    await listener.start()
    assert await heard.state() is True
    try:
        yield Live(world, graph, hub, heard)
    finally:
        await hub.shutdown()
        await listener.close()


def _intake(world: Any) -> SqlMemoryIntake:
    scenario = world.scenario
    registration = SqlItemRegistration(
        RegistrationScope(scenario.policy, scenario.persons),
        RuntimeRevisions({}, scenario.policy, scenario.persons))
    return SqlMemoryIntake(scenario.engine, registration, scenario.graph)


def _claim(text: str, cites: tuple[str, ...], *, part: str = "situation",
           identities: tuple[str, ...] = (), exposure: str | None = None) -> CreateClaim:
    return CreateClaim(
        id=f"claim:{uuid5(NAMESPACE_DNS, text)}", basis="inferred", part=part,
        content={"text": text}, reasoning="told", confidence="high", citations=cites,
        scope=Scope(UNIT, identities=identities, exposure=exposure),
    )


async def _said(world: Any, room: str = ROOM, person: str = A) -> str:
    return await world.message(f"msg-{uuid4().hex}", "Generated words", room=room, person=person)


async def _admit(world: Any, proposal: Any, room: str, cites: tuple[str, ...]) -> str:
    return await world.admit(proposal, room, cites, wake=True)


_BUDGET = GraphReadBudget(anchors=4, candidates=4, revision_hops=4, edges=4, rows=4, seconds=5.0)


# --- done when 1 -------------------------------------------------------------


async def test_each_kind_of_change_reaches_a_member_as_content_and_a_rollback_sends_nothing(
    live: Live,
) -> None:
    w = live.world
    task, ada = await live.stream(A)
    said = await _said(w)
    situation = await live.told(ada, _admit(w, _claim("Dinner on Friday", (said,)), ROOM, (said,)))
    plan = await live.told(ada, w.intention(ROOM, content="Plan the dinner", rests_on=[situation]))
    await live.told(ada, w.intention(ROOM, op="revise", base=plan, content="Plan it for four",
                                     rests_on=[situation]))
    await live.told(ada, _intake(w).dispute(unit=UNIT, author=B, claim_id=situation,
                                            at=datetime.now(UTC)))
    done = await live.told(ada, w.closable(ROOM, B, content="Ask who comes"))
    answer = await _said(w, person=B)
    await live.told(ada, w.close(ROOM, done, answer))
    other = await _said(w)
    settled = await live.told(ada, _admit(w, _claim("The table is free", (other,)), ROOM,
                                          (other,)))
    retire = Retire(id=f"claim:{uuid4().hex}", base=settled, basis="inferred",
                    scope=Scope(UNIT, exposure=None), reasoning="told", confidence="high",
                    citations=(other,))
    await live.told(ada, _admit(w, retire, ROOM, (settled, other)))

    with pytest.raises(RuntimeError):
        async with live.engine.begin() as conn:
            await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == situation)
                               .values(state="retired"))
            raise RuntimeError("synthetic failure after the write")
    assert await live.settle() == []
    assert ada.empty() and not task.done()


# --- done when 2 -------------------------------------------------------------


async def _member_admits(live: Live, viewer: str, row: str) -> bool:
    """What the member authority itself answers for `row`: the answer `holdings` gives."""
    time = GraphReadTime(datetime.now(UTC))
    async with live.graph.engine.open_member(UNIT, viewer, time, _BUDGET) as read:
        opened = await read.open_rows((row,))
    assert opened.status == "ok"
    return bool(opened.values)


async def test_what_the_member_rule_hides_sends_that_person_no_byte(live: Live) -> None:
    w = live.world
    _, ada = await live.stream(A)
    _, ben = await live.stream(B)
    group, ben_said = await _said(w, person=B), await _said(w, DM_B, B)
    other_said = await _said(w, OTHER_ROOM, B)
    hidden_from_ada = {
        "a fact about B": _claim("B likes tea", (group,), part="fact", identities=(B,)),
        "B's direct room": _claim("B's own plan", (ben_said,)),
        "a room only B views": _claim("The other room's plan", (other_said,)),
    }
    for name, proposal in hidden_from_ada.items():
        room = {"B's direct room": DM_B, "a room only B views": OTHER_ROOM}.get(name, ROOM)
        row = await live.told(ben, _admit(w, proposal, room, proposal.citations))
        assert ada.empty(), name
        assert not await _member_admits(live, A, row) and await _member_admits(live, B, row)

    hidden_from_both = {
        "mixed rooms": (_claim("Mixed", (group, ben_said)), ROOM),
        "internal": (_claim("Internal", (group,), exposure="internal"), ROOM),
    }
    for name, (proposal, room) in hidden_from_both.items():
        row = await _admit(w, proposal, room, proposal.citations)
        published = await live.settle()
        assert ada.empty() and ben.empty(), name
        assert not await _member_admits(live, A, row) and not await _member_admits(live, B, row)
        if name == "internal":
            assert published == [], "a row no member is shown publishes nothing"


async def test_a_change_names_ids_and_kinds_never_words(live: Live) -> None:
    said = await _said(live.world)
    await _admit(live.world, _claim("Generated secret sentence 7731", (said,)), ROOM, (said,))
    published = await live.until_marker()
    assert published and all(isinstance(change, Change) for change in published)
    for change in published:
        assert "7731" not in json.dumps([change.scope])


# --- done when 3 -------------------------------------------------------------


async def test_losing_a_room_or_the_unit_is_access_changed_and_gaining_one_is_content(
    live: Live,
) -> None:
    _, ada = await live.stream(A)
    _, ben = await live.stream(B)
    live.graph.scopes[A] = _scopes(ROOM, OTHER_ROOM)
    assert await asyncio.wait_for(ada.get(), 15) == CONTENT
    live.graph.scopes[A] = _scopes(ROOM)
    assert await asyncio.wait_for(ada.get(), 15) == ACCESS
    live.graph.scopes[A] = replace(_scopes(ROOM), units=frozenset())
    assert await asyncio.wait_for(ada.get(), 15) == ACCESS
    await live.settle()
    assert ben.empty()


async def test_a_forgotten_an_erased_and_a_hidden_row_are_access_changed_for_who_saw_them(
    live: Live,
) -> None:
    w = live.world
    _, ada = await live.stream(A)
    _, ben = await live.stream(B)
    said = await _said(w)
    about_ada = _claim("Ada's dinner plan", (said,), identities=(A,))
    forgotten = await _admit(w, about_ada, ROOM, (said,))
    assert await asyncio.wait_for(ben.get(), 15) == CONTENT
    assert await asyncio.wait_for(ada.get(), 15) == CONTENT
    await live.settle()
    for queue in (ada, ben):
        while not queue.empty():
            assert queue.get_nowait() == CONTENT
    await _intake(w).forget(unit=UNIT, author=A, targets=(forgotten,), at=datetime.now(UTC))
    for queue in (ada, ben):
        assert await asyncio.wait_for(queue.get(), 15) == ACCESS

    # A row about nobody is not hidden by a forget; only its revocation tells.
    anyones = await live.told(ada, _admit(w, _claim("Anyone's situation", (said,)), ROOM,
                                          (said,)))
    await live.told(ada, _intake(w).forget(unit=UNIT, author=B, targets=(anyones,),
                                           at=datetime.now(UTC)), ACCESS)

    plan = await live.told(ada, w.intention(ROOM, content="Book a table"))
    await live.told(ada, _intake(w).forget(unit=UNIT, author=A, targets=(plan,),
                                           at=datetime.now(UTC)), ACCESS)

    erased = await live.told(ada, _admit(w, _claim("A situation", (said,)), ROOM, (said,)))
    await live.told(ada, live.world.scenario.graph.tombstone(
        CLAIM, row_id=erased, unit=UNIT, content_hash="0" * 64), ACCESS)


# --- what the read sends, and forged keys (round 1) ---------------------------


async def test_the_triggers_publish_the_parts_and_lines_the_read_sends(live: Live) -> None:
    migration = importlib.import_module("nora.infra.sql.migrations.versions.0191_graph_notices")
    assert frozenset(migration.SENT_PARTS) == SENT_PARTS
    assert tuple(migration.LINE_TYPES) == LINE_TYPES
    async with live.engine.connect() as conn:
        parts = re.findall(r"'(\w+)'", await conn.scalar(sa.text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_claim_part'")))
        for part in parts:
            for state in ("live", "awaiting_weighing", "retired"):
                shown = await conn.scalar(sa.text(
                    "SELECT nora_graph_notice_shown('claim', :state, 'external', :part)"),
                    {"state": state, "part": part})
                assert shown is (part in SENT_PARTS and (
                    state != "retired" or part == "situation")), (part, state)


async def test_a_fact_retired_in_place_is_content_and_a_skill_publishes_nothing(
    live: Live,
) -> None:
    w = live.world
    _, ada = await live.stream(A)
    said = await _said(w)
    fact = await live.told(ada, _admit(w, _claim("Ada cooks", (said,), part="fact",
                                                 identities=(A,)), ROOM, (said,)))

    async def retire() -> None:
        async with live.engine.begin() as conn:
            await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == fact).values(
                state="retired"))

    await live.told(ada, retire())
    async with live.engine.begin() as conn:
        await conn.execute(sa.update(CLAIM).where(CLAIM.c.id == fact).values(
            part="skill", state="live"))
    assert [c for c in await live.settle() if c != "missed"] == []
    assert ada.empty()


def _image(**changes: Any) -> list[Any]:
    row: dict[str, Any] = {"kind": "claim", "part": "situation", "exposure": "external",
                           "room": f"signal:{ROOM}", "identities": [], "lineage": []}
    row |= changes
    return [row["kind"], row["part"], row["exposure"], row["room"], row["identities"],
            row["lineage"]]


async def test_a_forged_key_closes_no_stream_and_a_visible_one_beside_it_arrives(
    live: Live,
) -> None:
    task, ada = await live.stream(A)
    forged = [json.dumps([_image(kind=["claim"])]), json.dumps([_image(part={"p": 1})]),
              json.dumps([_image(identities=[[A]])]), "[" * 3000 + "]" * 3000]
    visible = json.dumps([_image()])
    for scope in ([UNIT, *forged], [UNIT, *forged, visible]):
        async with live.engine.begin() as conn:
            await conn.execute(sa.text("SELECT pg_notify(:channel, :payload)"), {
                "channel": CHANGES_CHANNEL, "payload": json.dumps(
                    {"contract": "graph", "collections": list(COLLECTIONS), "scope": scope})})
    assert await asyncio.wait_for(ada.get(), 15) == CONTENT
    await live.settle()  # past a fixed check, which reads what was held
    assert ada.empty() and not task.done()
