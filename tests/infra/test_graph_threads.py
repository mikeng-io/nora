"""Threads on real Postgres, written by the real writers and read under the member authority.

A and B both view the group room, each holds a direct room, and only B views the hidden
room. Every claim here is about what A is shown: what B's direct room adds changes nothing.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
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
from nora.infra.sql.cognitive_graph_schema import EDGE, FORGET_REQUEST, INTENTION, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.memory import ActAuthority, ActEnvelope, act_pass, record_pass_handoff_note, settle_pass
from nora.memory.adapters import query_engine_member
from nora.memory.adapters.threads_api import _to_detail, _to_item
from nora.memory.app.threads import THREAD_BUDGET, ThreadReads
from nora.memory.domain.admission_proposals import CreateClaim, Scope
from nora.memory.domain.intention_operations import parse_intention_operation
from nora.memory.domain.threads import parse_address, thread_address
from nora.memory.wire import graph_query_engine
from nora.people import ViewerScopes
from nora.persons import Persons
from nora.policy import Conversation, Policy
from tests.infra.managed_member_access import managed_member_access
from tests.infra.test_pass_leftovers import CONTEXT, opening, wiring
from tests.infra.test_retrieval_scope import AT, OTHER_ROOM, ROOM, UNIT, Scenario
from tests.infra.test_situation_staleness import intention

A, B = "fixture-thread-a", "fixture-thread-b"
DM_A = str(uuid5(NAMESPACE_DNS, "threads.direct.a"))
DM_B = str(uuid5(NAMESPACE_DNS, "threads.direct.b"))
CANARY = "CANARY_THREADS_7731"
NOTE = "handoff_words_never_shown_4410"
COORD = "22.3193, 114.1694"
GROUP_KEY = f"signal:{ROOM}"


class _Graph:
    """The member engine with B's or A's access, answered as managed access would."""

    def __init__(self, scenario: Scenario, access: IdentityAccess | None = None) -> None:
        self.scopes = {
            A: _scopes(ROOM), B: _scopes(ROOM, OTHER_ROOM),
        }
        self.calls = 0
        self.change_on: int | None = None
        self.bindings, managed = managed_member_access(scenario.persons)
        access = access or managed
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


def _label(platform: str, conversation_id: str) -> str:
    return {ROOM: "Friday crew", OTHER_ROOM: "Hidden room"}.get(conversation_id, "A direct room")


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


def _reads(graph: _Graph, *, engine: Any = None, bindings: Any = None,
           **changes: Any) -> ThreadReads:
    return ThreadReads(
        graph=engine or graph.engine, bindings=bindings or _Bindings(),
        viewer_access=graph.ask, screen=_screen(), room_label=_label, **changes,
    )


class _Loads:
    """The member engine, recording what each read asks its snapshot to load and how."""

    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.loads: list[tuple[str, tuple[str, ...]]] = []

    @asynccontextmanager
    async def open_member(self, *args: Any) -> AsyncIterator[Any]:
        async with self.engine.open_member(*args) as read:
            yield _LoadsOf(read, self.loads)


class _LoadsOf:
    def __init__(self, read: Any, loads: list[tuple[str, tuple[str, ...]]]) -> None:
        self._read, self._loads = read, loads

    def __getattr__(self, name: str) -> Any:
        return getattr(self._read, name)

    async def open_rows(self, ids: tuple[str, ...], *, projection: str = "content") -> Any:
        self._loads.append((projection, ids))
        return await self._read.open_rows(ids, projection=projection)

    async def deed_accounts(self, ids: tuple[str, ...], *, projection: str = "content") -> Any:
        self._loads.append((f"deeds:{projection}", ids))
        return await self._read.deed_accounts(ids, projection=projection)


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
    scenario = Scenario(engine, persons, policy)
    try:
        await record_lines(scenario, {ROOM: A, OTHER_ROOM: B}, {DM_A: A, DM_B: B})
        yield scenario
    finally:
        await engine.dispose()


async def record_lines(
    scenario: Scenario, shared: dict[str, str], direct: dict[str, str] | None = None,
) -> None:
    """One recorded line per room, as every room Nora is in has: what tells what it is."""
    for room, person in {**shared, **(direct or {})}.items():
        await scenario.item(f"line:{room}", "Hello", room=room, person=person,
                            dm=room in (direct or {}), origin_room=f"signal:{room}")


@dataclass
class _World:
    scenario: Scenario
    services: Any
    acts: Any

    def context(self, room: str | None, *, wake: bool = False, pass_id: str = "pass") -> Any:  # noqa: S107
        # A pass names its room in full, as every live pass does since NOR-217.
        full = f"signal:{room}" if room is not None else None
        return replace(CONTEXT, room=full, room_is_dm=room in (DM_A, DM_B), pass_id=pass_id,
                       **({"occasion": "wake", "writer": "reflection"} if wake else {}))

    async def message(self, key: str, body: str, room: str = ROOM, person: str = A) -> str:
        await self.scenario.item(key, body, room=room, dm=room in (DM_A, DM_B), person=person,
                                 exposure="external", at=datetime.now(UTC),
                                 origin_room=f"signal:{room}")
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
    child = await world.intention(
        ROOM, content="Book a table", serves=[plan], owed_to=B)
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
    assert len(mine.happened) == 3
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
    (step,) = listed.payload.items[0].next
    assert (step.id, step.text) == (keys["child"], "Book a table")
    assert [person.id for person in step.people] == [B]
    thread = (await reads.get_thread(A, thread_id=listed.payload.items[0].id)).payload
    assert thread.text == "Plan the dinner for four" and thread.state == "open"
    assert [row.text for row in thread.rests_on] == ["Dinner on Friday near [location withheld]"]
    assert thread.rests_on[0].state == "current" and thread.rests_on[0].items_since == 1
    assert thread.next == (step,) and thread.rests_on[0].id == keys["situation"]
    closed, deed = thread.happened
    assert (closed.text, closed.ending) == ("Ask who comes", "achieved")
    assert closed.ended_at is not None and closed.id.startswith("intention:")
    # Only the account crosses the internal floor: the internal closed-by edge does not.
    assert closed.closed_by is None
    assert deed.text == "Called pass: ended failed." and deed.outcome == "failed"
    raw = _dump(await reads.get_thread(A, thread_id=thread.id), detail=True)
    for never in (NOTE, keys["plan"], "handoff", ROOM, DM_A):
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


async def test_an_ended_intention_shows_its_account_to_who_may_view_its_room(world, scenario):
    async def ended(room: str, answer_room: str, text: str, **op: Any) -> str:
        key = await world.intention(room, content=text, deadline=(
            datetime.now(UTC) + timedelta(days=30)).isoformat(), condition={
                "form": "identity_event",
                "value": {"identity_id": B, "platform": "signal", "room": answer_room}}, **op)
        said = await world.message(f"msg-{uuid4().hex}", "Done", room=answer_room, person=B)
        await world.close(answer_room, key, said)
        return key

    shared = await ended(ROOM, ROOM, "Return the book")
    hidden = await ended(OTHER_ROOM, OTHER_ROOM, "Hidden room errand")
    private = await ended(DM_B, DM_B, "B's private errand")
    elsewhere = await ended(ROOM, OTHER_ROOM, "Answered in another room")
    await world.scenario.claim("claim-internal", origin_room=GROUP_KEY, part="situation",
                               content={"text": "internal"})
    born_internal = await ended(ROOM, ROOM, "Born internal", rests_on=["claim-internal"])
    reads = _reads(_Graph(scenario))
    assert (await reads.list_threads(A, unit=UNIT)).payload.items == ()

    async def settled(viewer: str, key: str) -> str | None:
        result = await reads.get_thread(viewer, thread_id=thread_address(UNIT, key))
        return result.payload.state if result.payload is not None else None

    assert await settled(A, shared) == "settled"
    assert await settled(A, born_internal) is None
    header = _to_item((await reads.get_thread(A, thread_id=thread_address(UNIT, shared))).payload)
    assert header.model_dump(include={"text", "ending", "reasoning", "asserted_at"}) == {
        "text": "Return the book", "ending": "achieved", "reasoning": None, "asserted_at": None}
    assert header.ended_at is not None
    assert await settled(A, hidden) is None
    assert (await settled(A, private), await settled(B, private)) == (None, "settled")
    assert (await settled(A, elsewhere), await settled(B, elsewhere)) == (None, None)


async def test_a_learned_skill_shows_where_its_room_may_be_viewed(world, scenario):
    plan = await world.intention(ROOM, content="Plan the hike")
    for name, room in (("shared skill", GROUP_KEY), ("hidden skill", f"signal:{OTHER_ROOM}")):
        await world.scenario.claim(f"claim-{name}", origin_room=room, part="skill",
                                   exposure="external", content={"text": name})
        await world.edge(plan, f"claim-{name}", "rests_on")
    thread = (await _reads(_Graph(scenario)).get_thread(
        A, thread_id=thread_address(UNIT, plan))).payload
    assert [row.text for row in thread.rests_on] == ["shared skill"]


async def test_closed_situations_past_the_cap_never_hide_an_open_plan(world, scenario):
    gone = datetime.now(UTC) - timedelta(days=1)
    for index in range(THREAD_BUDGET.candidates + 1):
        await world.scenario.claim(
            f"claim:{index:04d}", origin_room=GROUP_KEY, part="situation",
            exposure="external", valid_to=gone, content={"text": "Over"},
        )
    plan = await world.intention(ROOM, content="Still open")
    page = (await _reads(_Graph(scenario)).list_threads(A, unit=UNIT)).payload
    assert [t.id for t in page.items] == [thread_address(UNIT, plan)] and page.complete


async def test_a_list_costs_the_same_however_many_threads_it_holds(world, scenario):
    counted = 0

    def count(*_args: Any) -> None:
        nonlocal counted
        counted += 1

    async def cost() -> int:
        nonlocal counted
        counted = 0
        sa.event.listen(scenario.engine.sync_engine, "before_cursor_execute", count)
        try:
            assert (await _reads(_Graph(scenario)).list_threads(A, unit=UNIT)).payload.complete
        finally:
            sa.event.remove(scenario.engine.sync_engine, "before_cursor_execute", count)
        return counted

    said = await world.message("msg-cost", "Weekend plans")
    await world.situation("Situation 0", ROOM, (said,))
    await world.intention(ROOM, content="Plan 0")
    one = await cost()
    for index in range(1, 8):
        await world.situation(f"Situation {index}", ROOM, (said,))
        await world.intention(ROOM, content=f"Plan {index}")
    assert await cost() == one


async def test_a_failed_count_fails_the_read(world, scenario, monkeypatch):
    said = await world.message("msg-count", "Trip in June")
    await world.situation("Trip in June", ROOM, (said,))

    async def refuse(*_args: Any, **_kwargs: Any) -> tuple[str, ...]:
        raise TimeoutError

    monkeypatch.setattr(query_engine_member, "newest_room_items", refuse)
    result = await _reads(_Graph(scenario)).list_threads(A, unit=UNIT)
    assert result.outcome is ReadOutcome.UNAVAILABLE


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



async def test_a_roomless_location_situation_is_no_members_thread(world, scenario):
    await world.scenario.claim("claim:clinic", origin_room=None, part="situation",
                               exposure="location", identities=[B], lineage=[],
                               content={"text": "B has been at the clinic since Monday"})
    reads = _reads(_Graph(scenario))
    assert (await reads.list_threads(A, unit=UNIT)).payload.items == ()
    result = await reads.get_thread(A, thread_id=thread_address(UNIT, "claim:clinic"))
    assert result.outcome is ReadOutcome.NOTHING_FOUND


async def test_an_old_crowded_situation_never_nulls_a_newer_ones_count(world, scenario):
    first = await world.message("msg-old", "Long running chat")
    await world.situation("Old situation", ROOM, (first,))
    for index in range(THREAD_BUDGET.candidates + 5):
        await world.message(f"msg-busy-{index:03d}", "Busy")
    latest = await world.message("msg-new", "New topic")
    await world.situation("New situation", ROOM, (latest,))
    await world.message("msg-after", "One more")
    page = (await _reads(_Graph(scenario)).list_threads(A, unit=UNIT)).payload
    counts = {t.text: t.items_since for t in page.items}
    assert counts == {"Old situation": None, "New situation": 1} and not page.complete


async def test_a_list_loads_content_only_for_what_orders_it(world, scenario):
    keys = await _shared(world)
    graph = _Graph(scenario)
    recorded = _Loads(graph.engine)
    reads = _reads(graph, engine=recorded)
    page = (await reads.list_threads(A, unit=UNIT)).payload
    assert [t.text for t in page.items] == ["Plan the dinner for four"]
    content = {key for how, ids in recorded.loads if how == "content" for key in ids}
    assert content == {keys["child"]}
    assert [how for how, _ in recorded.loads if how.startswith("deeds:")] == ["deeds:structure"]
    # What the store answers to those structure reads still orders the list as detail does.
    detail = (await reads.get_thread(A, thread_id=page.items[0].id)).payload
    assert page.items[0].changed_at == detail.changed_at


async def test_a_closed_step_and_a_deed_each_order_the_list_as_detail_shows_it(world, scenario):
    reads = _reads(_Graph(scenario))

    async def order() -> list[str]:
        page = (await reads.list_threads(A, unit=UNIT)).payload
        for item in page.items:
            detail = (await reads.get_thread(A, thread_id=item.id)).payload
            assert item.changed_at == detail.changed_at, item.text
        return [item.text for item in page.items]

    first = await world.intention(ROOM, content="First plan")
    await world.intention(ROOM, content="Second plan")
    assert await order() == ["Second plan", "First plan"]
    step = await world.closable(ROOM, B, content="Ask B", serves=[first])
    await world.close(ROOM, step, await world.message("msg-step", "Yes", person=B))
    assert await order() == ["First plan", "Second plan"]
    second = (await reads.list_threads(A, unit=UNIT)).payload.items[1]
    _, anchor = parse_address(second.id) or ("", "")
    await world.deed(ROOM, anchor, "pass-second-deed")
    assert await order() == ["Second plan", "First plan"]


async def test_a_closer_the_thread_may_not_show_never_sets_its_change_time(world, scenario):
    plan = await world.intention(ROOM, content="Plan the party")
    step = await world.closable(ROOM, B, content="Tell me the budget", serves=[plan])
    await world.close(ROOM, step, await world.message("msg-budget", "Fifty", person=B))
    # A's own direct-room words, said later and linked as what closed the step: A may read
    # them, but a thread never shows a direct room's words, so they set no change time.
    later = datetime.now(UTC) + timedelta(days=2)
    await world.scenario.item("msg-later", "Later words", room=DM_A, dm=True, person=A,
                              exposure="external", at=later)
    await world.edge(step, "msg-later", "closed_by")
    reads = _reads(_Graph(scenario))
    thread = (await reads.get_thread(A, thread_id=thread_address(UNIT, plan))).payload
    assert [closed.text for closed in thread.happened] == ["Tell me the budget"]
    assert thread.happened[0].closed_by is None
    assert thread.changed_at < later
    assert [t.changed_at for t in (await reads.list_threads(A, unit=UNIT)).payload.items] == [
        thread.changed_at]


async def test_an_ended_intention_a_thread_rests_on_shows_its_end_never_when_it_was_said(
    world, scenario,
):
    plan = await world.intention(ROOM, content="Plan the trip")
    before = await world.closable(ROOM, B, content="Pick the dates")
    await world.close(ROOM, before, await world.message("msg-dates", "May", person=B))
    await world.edge(plan, before, "rests_on")
    async with scenario.engine.connect() as conn:
        said, end = (await conn.execute(sa.select(INTENTION.c.asserted_at, INTENTION.c.ended_at)
                                        .where(INTENTION.c.id == before))).one()
    thread = (await _reads(_Graph(scenario)).get_thread(
        A, thread_id=thread_address(UNIT, plan))).payload
    assert [(row.text, row.at) for row in thread.rests_on] == [("Pick the dates", end)]
    assert end != said


async def test_rooms_the_viewer_may_not_view_never_crowd_out_their_anchors(world, scenario):
    for index in range(THREAD_BUDGET.candidates + 1):
        await intention(scenario, f"a-hidden:{index:04d}", origin_room=f"signal:{OTHER_ROOM}",
                        exposure="external", owed_to=B, identities=[B])
    mine = await world.intention(ROOM, content="Mine to see")
    page = (await _reads(_Graph(scenario)).list_threads(A, unit=UNIT)).payload
    assert [t.id for t in page.items] == [thread_address(UNIT, mine)] and page.complete


async def test_no_access_question_is_asked_while_the_snapshot_is_open(world, scenario):
    keys = await _shared(world)
    await world.intention(ROOM, content="Owed to A", owed_to=A)
    held = 0
    asked: list[tuple[str, int]] = []

    def checkout(*_args: Any) -> None:
        nonlocal held
        held += 1

    def checkin(*_args: Any) -> None:
        nonlocal held
        held -= 1

    class _Access(IdentityAccess):
        async def platform_ids(self, platform: str, person_id: str) -> frozenset[str]:
            asked.append(("platform_ids", held))
            return await super().platform_ids(platform, person_id)

        async def direct_holder(self, platform: str, address: str) -> str | None:
            asked.append(("direct_holder", held))
            return await super().direct_holder(platform, address)

    class _Names(_Bindings):
        async def person(self, person: str) -> Any:
            asked.append(("person", held))
            return await super().person(person)

    graph = _Graph(scenario, managed_member_access(scenario.persons, _Access)[1])
    reads = _reads(graph, bindings=_Names())
    sa.event.listen(scenario.engine.sync_engine, "checkout", checkout)
    sa.event.listen(scenario.engine.sync_engine, "checkin", checkin)
    try:
        address = thread_address(UNIT, keys["revised"])
        assert (await reads.get_thread(A, thread_id=address)).outcome is ReadOutcome.OK
        assert (await reads.list_threads(A, unit=UNIT)).outcome is ReadOutcome.OK
    finally:
        sa.event.remove(scenario.engine.sync_engine, "checkout", checkout)
        sa.event.remove(scenario.engine.sync_engine, "checkin", checkin)
    assert {name for name, _ in asked} >= {"platform_ids", "person"}
    assert [(name, open_) for name, open_ in asked if open_] == []


async def _revised(world, text: str, times: int) -> tuple[str, str]:
    first = latest = await world.intention(ROOM, content=text)
    for index in range(times):
        latest = await world.intention(ROOM, op="revise", base=latest, content=f"{text} {index}")
    return first, latest


async def test_an_anchor_past_the_revision_bound_is_unavailable_never_absent(world, scenario):
    first, _ = await _revised(world, "Long plan", THREAD_BUDGET.revision_hops + 1)
    result = await _reads(_Graph(scenario)).get_thread(A, thread_id=thread_address(UNIT, first))
    assert result.outcome is ReadOutcome.UNAVAILABLE


async def test_a_thread_whose_shape_a_bound_stopped_is_unavailable(world, scenario):
    parent, _ = await _revised(world, "Parent plan", THREAD_BUDGET.revision_hops + 1)
    child = await world.intention(ROOM, content="Child step", serves=[parent])
    result = await _reads(_Graph(scenario)).get_thread(A, thread_id=thread_address(UNIT, child))
    assert result.outcome is ReadOutcome.UNAVAILABLE


async def test_a_matter_past_a_bound_takes_nothing_from_the_threads_beside_it(world, scenario):
    deep, _ = await _revised(world, "Deep plan", THREAD_BUDGET.revision_hops + 1)
    await world.intention(ROOM, content="Deep step", serves=[deep])
    plan = await world.intention(ROOM, content="Plain plan")
    step = await world.intention(ROOM, content="Plain step", serves=[plan])
    ids = tuple(thread_address(UNIT, key) for key in (deep, plan, step))
    reads = _reads(_Graph(scenario))

    listed = (await reads.list_threads(A, unit=UNIT)).payload
    named = (await reads.name_threads(A, unit=UNIT, ids=ids)).payload

    # The plain step still belongs to its plan, and the plan still has its name.
    assert "Plain plan" in {t.text for t in listed.items} and not listed.complete
    assert "Plain step" not in {t.text for t in listed.items}
    assert {key: thread.text for key, thread in named.items()} == {ids[1]: "Plain plan"}


async def test_a_busy_matter_loses_only_its_own_name(world, scenario):
    busy = await world.intention(ROOM, content="Busy plan")
    quiet = [await world.intention(ROOM, content=f"Quiet plan {n}") for n in range(3)]
    now = datetime.now(UTC)
    # More lines than one read of the graph's edges takes, all of them on one matter.
    for index in range(min(THREAD_BUDGET.anchors, THREAD_BUDGET.edges) + 1):
        await intention(scenario, f"step:{index:04d}", origin_room=f"signal:{ROOM}",
                        exposure="external", owed_to=A, identities=[A])
        await scenario.graph.create(EDGE, {
            "id": f"edge:step:{index:04d}", "unit": UNIT, "kind": "edge", "basis": "computed",
            "state": "live", "exposure": "external", "writer": "fixture", "type": "serves",
            "src_id": f"step:{index:04d}", "dst_id": busy, "asserted_at": now})
    ids = tuple(thread_address(UNIT, key) for key in (quiet[0], busy, *quiet[1:]))

    read = await _reads(_Graph(scenario)).name_threads(A, unit=UNIT, ids=ids)

    assert {thread.text for thread in read.payload.values()} == {
        f"Quiet plan {n}" for n in range(3)}


async def test_a_detail_a_bound_stopped_says_it_is_incomplete(world, scenario):
    # From the newest revision the walk back over earlier ones stops at its hop bound.
    _, latest = await _revised(world, "Long plan", THREAD_BUDGET.revision_hops + 1)
    reads = _reads(_Graph(scenario))
    result = await reads.get_thread(A, thread_id=thread_address(UNIT, latest))
    assert result.outcome is ReadOutcome.OK and not result.complete


async def test_words_with_no_room_never_show_even_through_their_lineage(world, scenario):
    plan = await world.intention(ROOM, content="Plan the gift")
    await world.scenario.item("msg-roomless", "A's direct words", room=DM_A, dm=True, person=A,
                              origin_room=None, exposure="external",
                              lineage=[["message", None, DM_A]])
    await world.edge(plan, "msg-roomless", "rests_on")
    thread = (await _reads(_Graph(scenario)).get_thread(
        A, thread_id=thread_address(UNIT, plan))).payload
    assert thread.rests_on == ()
