"""Threads on real Postgres, written by the real writers and read under the member authority.

A and B both view the group room, each holds a direct room, and only B views the hidden
room. Every claim here is about what A is shown: what B's direct room adds changes nothing.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.agent.egress import LeakGuard, scan_reply
from nora.agent.lineage import LineagePolicy
from nora.doctrine.loader import Doctrine
from nora.domain.api import ReadOutcome
from nora.domain.managed import check_unavailable
from nora.domain.models import PersonRef
from nora.infra.sql.cognitive_graph_schema import EDGE, FORGET_REQUEST, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.memory import ActAuthority, ActEnvelope, act_pass, record_pass_handoff_note, settle_pass
from nora.memory.adapters.threads_api import _to_detail, _to_item
from nora.memory.app.threads import ThreadReads
from nora.memory.domain.admission_proposals import CreateClaim, Scope
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.domain.threads import thread_address
from nora.memory.wire import graph_query_engine
from nora.people import ViewerScopes
from nora.persons import Persons
from nora.policy import Conversation, Policy
from tests.infra.test_pass_leftovers import CONTEXT, opening, wiring
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, ROOM, UNIT, Scenario

A, B = "fixture-thread-a", "fixture-thread-b"
DM_A = str(uuid5(NAMESPACE_DNS, "threads.direct.a"))
DM_B = str(uuid5(NAMESPACE_DNS, "threads.direct.b"))
CANARY = "CANARY_THREADS_7731"
NOTE = "handoff_words_never_shown_4410"
COORD = "22.3193, 114.1694"
GROUP_KEY = f"signal:{ROOM}"


class _Graph:
    """The member engine with B's or A's access, answered as managed access would."""

    def __init__(self, scenario: Scenario) -> None:
        self.scopes = {
            A: _scopes(ROOM), B: _scopes(ROOM, OTHER_ROOM),
        }
        self.calls = 0
        self.change_on: int | None = None
        access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
        self.engine = graph_query_engine(
            scenario.engine, access, LineagePolicy.from_policy(scenario.policy, access=access),
            viewer_access=self.ask,
        )

    async def ask(self, viewer: str) -> Any:
        self.calls += 1
        if self.change_on == self.calls:
            return replace(self.scopes[viewer], rooms=frozenset())
        return self.scopes[viewer]


def _scopes(*rooms: str) -> ViewerScopes:
    return ViewerScopes(
        units=frozenset({UNIT}), rooms=frozenset(("signal", room) for room in rooms),
        direct_units=frozenset({UNIT}),
        room_units=MappingProxyType({("signal", room): UNIT for room in rooms}),
    )


def _screen():
    guard = LeakGuard(Doctrine((), "", "", "fixture-sha", "", 0), CANARY)
    return lambda text: scan_reply(text, content_checks=False) or guard.check(text)


class _Bindings:
    """Names of active people, as the managed binding store answers them."""

    async def canonical_person(self, person: str) -> str | None:
        return person if person in (A, B) else None

    async def person(self, person: str) -> Any:
        from nora.domain.managed import ManagedPerson, PersonLifecycle

        return ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person[-1].upper())

    async def identity_held(self, person: str) -> bool:
        return False


def _reads(graph: _Graph, **changes: Any) -> ThreadReads:
    return ThreadReads(
        graph=graph.engine, bindings=_Bindings(), viewer_access=graph.ask,  # type: ignore[arg-type]
        screen=_screen(), **changes,
    )


@pytest.fixture
async def scenario(clean_pg_url: str) -> AsyncIterator[Scenario]:
    engine = create_sql_engine(clean_pg_url)
    people = {A: PersonRef(A, "A"), B: PersonRef(B, "B")}
    rooms = tuple(
        Conversation("signal", frozenset({key}), persons, primary_id=key, unit=UNIT)
        for key, persons in ((ROOM, frozenset({A, B})), (OTHER_ROOM, frozenset({B})),
                             (DM_A, frozenset({A})), (DM_B, frozenset({B})))
    )
    policy = Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})
    persons = Persons(people, {("signal", DM_A): A, ("signal", DM_B): B})
    try:
        yield Scenario(engine, persons, policy)
    finally:
        await engine.dispose()


@dataclass
class _World:
    scenario: Scenario
    services: Any
    acts: Any

    def context(self, room: str | None, *, wake: bool = False, pass_id: str = "pass") -> Any:  # noqa: S107
        return replace(CONTEXT, room=room, room_is_dm=room in (DM_A, DM_B), pass_id=pass_id,
                       **({"occasion": "wake", "writer": "reflection"} if wake else {}))

    async def message(self, key: str, body: str, room: str = ROOM, person: str = A) -> str:
        await self.scenario.item(key, body, room=room, dm=room in (DM_A, DM_B), person=person,
                                 exposure="external", at=datetime.now(UTC))
        return key

    async def closable(self, room: str, person: str, **op: Any) -> str:
        """An intention done when `person` next speaks in `room`."""
        condition = {"form": "identity_event",
                     "value": {"identity_id": person, "platform": "signal", "room": room}}
        op.setdefault("deadline", (datetime.now(UTC) + timedelta(days=30)).isoformat())
        return await self.intention(room, condition=condition, **op)

    async def admit(self, proposal: Any, room: str | None, shown: tuple[str, ...] = (),
                    *, wake: bool = False) -> str:
        result = await self.services.admission.admit(
            [proposal], self.context(room, wake=wake, pass_id=f"pass-{uuid4().hex}"),
            frozenset(shown),
        )
        assert type(result.outcomes[0]).__name__ == "Stored", result.outcomes
        return result.outcomes[0].id

    async def situation(self, text: str, room: str, cites: tuple[str, ...]) -> str:
        key = f"claim:{uuid5(NAMESPACE_DNS, text)}"
        claim = CreateClaim(
            id=key, basis="inferred", part="situation", content={"text": text},
            reasoning="told", confidence="high", citations=cites,
            scope=Scope(UNIT, exposure=None),
        )
        return await self.admit(claim, room, cites, wake=True)

    async def intention(self, room: str, **op: Any) -> str:
        shown = tuple(op.get("rests_on", ())) + tuple(op.get("serves", ()))
        if "base" in op:
            shown += (op["base"],)
        proposal = parse_intention_operation(opening(**op), self.context(room))
        return await self.admit(proposal, room, shown)

    async def close(self, room: str, key: str, evidence: str) -> None:
        proposal = parse_intention_operation(
            {"op": "close", "base": key, "closing_evidence": evidence}, self.context(room),
        )
        result = await self.services.admission.admit(
            [proposal], self.context(room, pass_id=f"close-{key}"), frozenset({key, evidence}),
        )
        assert type(result.outcomes[0]).__name__ == "Stored", result.outcomes

    async def deed(self, room: str | None, intention: str, pass_id: str) -> None:
        context = self.context(room, pass_id=pass_id)
        authority = replace(ActAuthority(UNIT, room=room, pass_context=context),
                            intention=intention)
        with act_pass(authority, ActEnvelope(self.acts)):
            await record_pass_handoff_note(NOTE)
            await settle_pass()

    async def edge(self, source: str, target: str, kind: str) -> None:
        await self.scenario.graph.create(EDGE, {
            "id": f"edge:{kind}:{source}:{target}", "unit": UNIT, "kind": "edge",
            "basis": "computed", "state": "live", "exposure": "external", "writer": "fixture",
            "type": kind, "src_id": source, "dst_id": target, "asserted_at": AT,
        })


@pytest.fixture
async def world(scenario: Scenario) -> _World:
    services, acts = wiring(scenario)
    return _World(scenario, services, acts)


async def _shared(world: _World) -> dict[str, str]:
    """The group room's matter: a dinner plan resting on a situation, a child, a deed."""
    said = await world.message("msg-dinner", f"Dinner on Friday at {COORD}?")
    situation = await world.situation(f"Dinner on Friday near {COORD}", ROOM, (said,))
    plan = await world.intention(ROOM, content="Plan the dinner", rests_on=[situation])
    child = await world.intention(ROOM, content="Book a table", serves=[plan])
    done = await world.closable(ROOM, B, content="Ask who comes", serves=[plan])
    answer = await world.message("msg-answer", "We are four", person=B)
    await world.close(ROOM, done, answer)
    await world.deed(ROOM, plan, "pass-group-deed")
    revised = await world.intention(
        ROOM, op="revise", base=plan, content="Plan the dinner for four", rests_on=[situation],
    )
    return {"plan": plan, "revised": revised, "situation": situation, "child": child}


async def _private(world: _World, plan: str) -> None:
    """B's direct room adds to the same matter; none of it may reach A."""
    said = await world.message("msg-b", "Private plan detail", room=DM_B, person=B)
    situation = await world.situation("Private situation", DM_B, (said,))
    await world.intention(DM_B, content="Private child", serves=[plan], rests_on=[situation])
    closed = await world.closable(DM_B, B, content="Private closed child", serves=[plan])
    reply = await world.message("msg-b-reply", "Done privately", room=DM_B, person=B)
    await world.close(DM_B, closed, reply)
    await world.deed(DM_B, plan, "pass-private-deed")
    group = "msg-dinner"
    mixed = CreateClaim(
        id="claim:mixed", basis="inferred", part="situation", content={"text": "Mixed claim"},
        reasoning="deduced", confidence="high", citations=(group, said),
        scope=Scope(UNIT, exposure=None),
    )
    await world.admit(mixed, ROOM, (group, said), wake=True)
    await world.edge(plan, "claim:mixed", "rests_on")


def _dump(read: Any, detail: bool = False) -> str:
    assert read.outcome is ReadOutcome.OK, read
    if detail:
        return _to_detail(read.payload).model_dump_json()
    return json.dumps([_to_item(t).model_dump(mode="json") for t in read.payload.items])


async def test_nothing_from_another_persons_direct_room_changes_a_byte(world, scenario):
    keys = await _shared(world)
    graph = _Graph(scenario)
    reads = _reads(graph)
    address = thread_address(UNIT, keys["revised"])
    before = (_dump(await reads.list_threads(A, unit=UNIT)),
              _dump(await reads.get_thread(A, thread_id=address), detail=True))
    await _private(world, keys["plan"])
    after = (_dump(await reads.list_threads(A, unit=UNIT)),
             _dump(await reads.get_thread(A, thread_id=address), detail=True))
    assert after == before
    assert "Private" not in "".join(after) and NOTE not in "".join(after)
    # Positive control: B, who holds that direct room, sees what came only from it: its
    # deed and its situation. A row drawn from it and the group room is refused to B too
    # (a mixed row): the private child serving the group plan, and the mixed claim.
    mine = (await reads.get_thread(B, thread_id=address)).payload
    assert len(mine.happened) == 2
    assert "Private situation" in [t.text for t in (
        await reads.list_threads(B, unit=UNIT)).payload.items]
    assert "Private child" not in [n.text for n in mine.next]
    assert "Mixed claim" not in [row.text for row in mine.rests_on]


async def test_a_thread_shows_its_parts_children_closes_and_deeds(world, scenario):
    keys = await _shared(world)
    reads = _reads(_Graph(scenario))
    listed = await reads.list_threads(A, unit=UNIT)
    assert listed.outcome is ReadOutcome.OK and listed.payload.complete
    assert [t.id for t in listed.payload.items] == [thread_address(UNIT, keys["revised"])]
    thread = (await reads.get_thread(A, thread_id=listed.payload.items[0].id)).payload
    assert thread.text == "Plan the dinner for four" and thread.state == "open"
    assert [row.text for row in thread.rests_on] == ["Dinner on Friday near [location withheld]"]
    assert thread.rests_on[0].state == "current" and thread.rests_on[0].items_since == 1
    assert [n.text for n in thread.next] == ["Book a table"]
    # Closing stamps an intention internal (`end_intention_in`), so a closed child is no
    # member's to see; the deed's account is the one internal row a thread shows.
    (deed,) = thread.happened
    assert deed.text == "Called pass: ended failed." and deed.outcome == "failed"
    raw = _dump(await reads.get_thread(A, thread_id=thread.id), detail=True)
    for never in (NOTE, keys["plan"], keys["situation"], keys["child"], "handoff", ROOM, DM_A):
        assert never not in raw


async def test_an_earlier_revision_reaches_the_same_thread(world, scenario):
    keys = await _shared(world)
    reads = _reads(_Graph(scenario))
    old = await reads.get_thread(A, thread_id=thread_address(UNIT, keys["plan"]))
    new = await reads.get_thread(A, thread_id=thread_address(UNIT, keys["revised"]))
    assert _dump(old, detail=True) == _dump(new, detail=True)
    assert [n.text for n in new.payload.next] == ["Book a table"]
    assert any(getattr(event, "outcome", None) for event in new.payload.happened)


async def test_a_situation_is_an_anchor_only_where_no_visible_plan_rests_on_it(world, scenario):
    said = await world.message("msg-trip", "Trip in May")
    trip = await world.situation("Trip in May", ROOM, (said,))
    private = await world.intention(DM_B, content="Book my flight", rests_on=[trip])
    graph = _Graph(scenario)
    reads = _reads(graph)
    listed = (await reads.list_threads(A, unit=UNIT)).payload.items
    assert [(t.kind, t.text) for t in listed] == [("situation", "Trip in May")]
    assert (await reads.get_thread(A, thread_id=thread_address(UNIT, private))).outcome is (
        ReadOutcome.NOTHING_FOUND)
    plan = await world.intention(ROOM, content="Plan the trip", rests_on=[trip])
    listed = (await reads.list_threads(A, unit=UNIT)).payload.items
    assert [t.id for t in listed] == [thread_address(UNIT, plan)]


async def test_an_anchor_only_another_may_see_does_not_exist_for_the_viewer(world, scenario):
    mine = await world.intention(DM_B, content="B's own errand")
    reads = _reads(_Graph(scenario))
    assert (await reads.list_threads(A, unit=UNIT)).payload.items == ()
    assert [t.text for t in (await reads.list_threads(B, unit=UNIT)).payload.items] == [
        "B's own errand"]
    hidden = await world.intention(OTHER_ROOM, content="Hidden room errand")
    for key in (mine, hidden):
        result = await reads.get_thread(A, thread_id=thread_address(UNIT, key))
        assert result.outcome is ReadOutcome.NOTHING_FOUND


async def test_deeds_show_only_from_a_room_the_viewer_may_view(world, scenario):
    plan = await world.intention(ROOM, content="Water the plants")
    await world.deed(None, plan, "pass-reflection")
    await world.deed(OTHER_ROOM, plan, "pass-hidden-room")
    await world.deed(ROOM, plan, "pass-forgotten")
    async with scenario.engine.begin() as conn:
        deed = await conn.scalar(sa.text(
            "SELECT graph_id FROM graph_deed WHERE pass_id = 'pass-forgotten'"))
        await conn.execute(sa.insert(REGISTRY).values(
            id="forget-deed", unit=UNIT, kind="item", table_name="forget_request"))
        await conn.execute(sa.insert(FORGET_REQUEST).values(
            graph_id="forget-deed", unit=UNIT, author=A, delete_now=False, targets=[deed],
            asserted_at=AT))
    reads = _reads(_Graph(scenario))
    thread = (await reads.get_thread(A, thread_id=thread_address(UNIT, plan))).payload
    assert thread.happened == ()
    await world.deed(ROOM, plan, "pass-shown")
    thread = (await reads.get_thread(A, thread_id=thread_address(UNIT, plan))).payload
    assert len(thread.happened) == 1


async def test_each_row_a_thread_reaches_is_judged_on_its_own(world, scenario):
    said = await world.message("msg-group", "Group says hi")
    forgotten = await world.message("msg-forgotten", "Forgotten words")
    plan = await world.intention(ROOM, content="Host the party")
    rows = {
        "own fact": {"part": "fact", "identities": [A], "exposure": "external"},
        "b fact": {"part": "fact", "identities": [B], "exposure": "external"},
        "b trait": {"part": "trait", "identities": [B], "exposure": "external"},
        "b guess": {"part": "guess", "identities": [B], "exposure": "external",
                    "prediction": "Comes late", "window_end": AT + timedelta(days=9)},
        "lesson": {"part": "lesson", "exposure": "external"},
        "disputed": {"state": "hidden", "exposure": "external"},
        "operator": {"exposure": "operator"},
        "internal": {"exposure": "internal"},
    }
    for name, fields in rows.items():
        await world.scenario.claim(f"claim-{name}", origin_room=GROUP_KEY,
                                   content={"text": name}, **fields)
        await world.edge(plan, f"claim-{name}", "rests_on")
    for key in (said, forgotten):
        await world.edge(plan, key, "cites")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE messages SET hidden_at = 1 WHERE graph_id = 'msg-forgotten'"))
    reads = _reads(_Graph(scenario))
    thread = (await reads.get_thread(A, thread_id=thread_address(UNIT, plan))).payload
    assert sorted(row.text for row in thread.rests_on) == ["Group says hi", "own fact"]


async def test_a_settled_anchor_leaves_the_list_and_reads_settled(world, scenario):
    said = await world.message("msg-concert", "Concert last night")
    concert = await world.situation("Concert last night", ROOM, (said,))
    reads = _reads(_Graph(scenario))
    assert [t.text for t in (await reads.list_threads(A, unit=UNIT)).payload.items] == [
        "Concert last night"]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text("UPDATE claim SET valid_to = now() WHERE id = :key"),
                           {"key": concert})
    assert (await reads.list_threads(A, unit=UNIT)).payload.items == ()
    thread = (await reads.get_thread(A, thread_id=thread_address(UNIT, concert))).payload
    assert thread is not None and thread.state == "settled"


async def test_a_closed_intention_is_no_members_to_read(world, scenario):
    plan = await world.closable(ROOM, B, content="Return the book")
    done = await world.message("msg-done", "Book returned", person=B)
    await world.close(ROOM, plan, done)
    reads = _reads(_Graph(scenario))
    assert (await reads.list_threads(A, unit=UNIT)).payload.items == ()
    result = await reads.get_thread(A, thread_id=thread_address(UNIT, plan))
    assert result.outcome is ReadOutcome.NOTHING_FOUND


async def test_threads_are_ordered_by_owed_then_waiting_then_change(world, scenario):
    now = datetime.now(UTC)
    day, two = ((now + timedelta(days=n)).isoformat() for n in (1, 2))
    await world.intention(ROOM, content="Older change")
    await world.closable(ROOM, B, content="Waits on B", deadline=two)
    await world.closable(ROOM, A, content="Waits on A", deadline=two)
    await world.intention(ROOM, content="Owed sooner", deadline=day)
    await world.intention(ROOM, content="Newest change")
    reads = _reads(_Graph(scenario))
    page = (await reads.list_threads(A, unit=UNIT, limit=2)).payload
    rest = (await reads.list_threads(A, unit=UNIT, cursor=page.next_cursor)).payload
    assert [t.text for t in (*page.items, *rest.items)] == [
        "Owed sooner", "Waits on A", "Waits on B", "Newest change", "Older change"]
    assert page.next_cursor is not None and rest.next_cursor is None and page.complete


async def test_unreadable_unknown_foreign_and_malformed_answer_alike(world, scenario):
    plan = await world.intention(ROOM, content="Shared errand")
    reads = _reads(_Graph(scenario))
    answers = [
        await reads.list_threads(A, unit="other-unit"),
        await reads.get_thread(A, thread_id=thread_address("other-unit", plan)),
        await reads.get_thread(A, thread_id=thread_address(UNIT, "intention:unknown")),
        await reads.get_thread(A, thread_id="not-an-address"),
    ]
    assert {(a.outcome, a.payload, a.complete) for a in answers} == {
        (ReadOutcome.NOTHING_FOUND, None, True)}


async def test_access_changing_or_unreachable_makes_the_read_unavailable(world, scenario):
    await world.intention(ROOM, content="Shared errand")
    graph = _Graph(scenario)
    graph.change_on = 2
    assert (await _reads(graph).list_threads(A, unit=UNIT)).outcome is ReadOutcome.UNAVAILABLE

    async def down(viewer: str) -> Any:
        return check_unavailable("graph-access-unavailable")

    graph = _Graph(scenario)
    graph.engine._viewer_access = down
    assert (await _reads(graph).list_threads(A, unit=UNIT)).outcome is ReadOutcome.UNAVAILABLE
    timed = _reads(_Graph(scenario), read_timeout=1e-9)
    assert (await timed.list_threads(A, unit=UNIT)).outcome is ReadOutcome.UNAVAILABLE


@pytest.mark.fresh_database
async def test_a_missing_deed_table_makes_the_read_unavailable(world, scenario):
    await world.intention(ROOM, content="Shared errand")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.text("DROP TABLE graph_deed CASCADE"))
    assert (await _reads(_Graph(scenario)).list_threads(A, unit=UNIT)).outcome is (
        ReadOutcome.UNAVAILABLE)


async def test_a_canary_withholds_text(world, scenario):
    await world.intention(ROOM, content=f"Leak {CANARY}")
    thread = (await _reads(_Graph(scenario)).list_threads(A, unit=UNIT)).payload.items[0]
    assert thread.text is None

