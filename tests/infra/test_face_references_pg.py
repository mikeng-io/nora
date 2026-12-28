"""Face references against real Postgres: a learner and an off never interleave, in either
order, on two real connections; a person's own removal and refusal keep a picture out of
learning; leaving a unit erases that unit's references."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.composition_recognition import recognition_erasers
from nora.domain.api import Caller, CallerKind, OperationOutcome
from nora.domain.managed import MembershipState, OutcomeStatus, room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.cognitive_graph_schema import CLAIM
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.recognition_lock import lock_people
from nora.infra.sql.schema import FACE_REFERENCE, FACE_REFUSAL, PERSON_CONSENT
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_PERSON
from nora.media import FaceReferenceErasure, SqlFaceReferences
from nora.media.adapters.face_references import Removed
from nora.media.domain.face_references import LearnedFace
from nora.memory.wire import SightingErasure
from nora.people import RecognitionOperations, SqlRecognitionChoice
from nora.people.adapters.recognition_leave import LeaveUnitErasure, LinkErasure
from nora.testing.managed import FakeTopologySource
from tests.infra.recognition_world import matched, refuse, remove

PERSON = "person-face-a"
OTHER = "person-face-b"
FORMER = "person-face-a-old"
UNIT, ELSEWHERE = "unit-face-1", "unit-face-2"
AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
ROOM_1, ROOM_2, ROOM_3, ROOM_4 = (room_scope_id("signal", f"group-{n}") for n in (1, 2, 3, 4))


class _Gate:
    """An eraser that holds the off's transaction open until released."""

    def __init__(self) -> None:
        self.entered, self.release = asyncio.Event(), asyncio.Event()

    async def erase(self, conn: Any, person_ids: tuple[str, ...], *, unit: str | None) -> None:
        self.entered.set()
        await self.release.wait()


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = serve_every_unit(create_sql_engine(clean_pg_url))
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.insert(MANAGED_PERSON), [
                {"person_id": PERSON, "display_name": "Generated A"},
                {"person_id": OTHER, "display_name": "Generated B"},
            ])
            await conn.execute(sa.insert(MANAGED_ALIAS).values(
                former_person_id=FORMER, person_id=PERSON))
        for person in (PERSON, OTHER):  # Both said yes, or nothing could be held of them.
            await SqlRecognitionChoice(engine).turn_on((person,), set_by=person)
        yield engine
    finally:
        await engine.dispose()


def _face(n: int) -> LearnedFace:
    return LearnedFace(
        vector=tuple(float(n) / 1000 + i / 10_000 for i in range(128)), matcher="matcher-v1",
        picture_sha256=f"{n:064x}", source=f"item-{n}", source_at=AT, quality={"width": 96},
    )


def _references(engine: AsyncEngine) -> SqlFaceReferences:
    return SqlFaceReferences(
        engine, choices=SqlRecognitionChoice(engine),
        identity_ids=SqlBindingStore(engine).identity_ids, member_units=_in_both,
        sightings=SightingErasure(),
    )


async def _in_both(person_id: str) -> tuple[str, ...]:
    return (UNIT, ELSEWHERE)


async def _sighting(engine: AsyncEngine, unit: str, person: str) -> None:
    """A standing sighting of the person, as recognition leaves one."""
    await SqlCognitiveGraph(engine).create(CLAIM, {
        "id": f"sighting-{unit}-{person}", "unit": unit, "kind": "claim", "basis": "inferred",
        "part": "sighting", "reasoning": "abduced", "confidence": "high", "state": "live",
        "exposure": "external", "writer": "recognition", "occasion": "recognition",
        "identities": [person], "content": "generated",
    })


async def _seen(engine: AsyncEngine) -> set[tuple[str, str]]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(CLAIM.c.unit, CLAIM.c.identities).where(
            CLAIM.c.part == "sighting", CLAIM.c.state == "live"))
        return {(row.unit, row.identities[0]) for row in rows}


def _off(engine: AsyncEngine, *erasers: Any) -> Any:
    ops = RecognitionOperations(
        bindings=SqlBindingStore(engine), choices=SqlRecognitionChoice(engine),
        erasers=(FaceReferenceErasure(), *erasers), running=True,
    )
    caller = Caller(kind=CallerKind.PERSON, person_id=PERSON, session_id="sess-1")
    return ops.submit(caller, kind="turn_off_recognition", operation_id=uuid4())


async def _held(engine: AsyncEngine) -> list[tuple[str, str]]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(FACE_REFERENCE.c.unit, FACE_REFERENCE.c.person_id)
                                  .order_by(FACE_REFERENCE.c.unit, FACE_REFERENCE.c.person_id))
        return [(r.unit, r.person_id) for r in rows]


async def _said_no(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as conn:
        return list(await conn.scalars(sa.select(PERSON_CONSENT.c.person_id).where(
            PERSON_CONSENT.c.state == "off")))


async def _a_lock_is_waited_on(engine: AsyncEngine, unless: asyncio.Task[Any] | None = None,
                               ) -> None:
    # Another connection blocked on an advisory lock proves the interleaving is real; `unless`
    # finishing first means nothing waited.
    async with engine.connect() as conn:
        for _ in range(200):
            waiting = await conn.scalar(sa.text(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
                "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"))
            if waiting or (unless is not None and unless.done()):
                return
            await asyncio.sleep(0.05)
    raise AssertionError("no connection ever waited on the recognition lock")


async def test_an_off_waits_for_a_learner_holding_the_lock_then_erases(
    engine: AsyncEngine,
) -> None:
    refs = _references(engine)
    async with engine.connect() as learner:
        transaction = await learner.begin()
        assert await refs.replace_on(learner, UNIT, (PERSON, FORMER), [_face(1)]) == 1
        off = asyncio.create_task(_off(engine))
        await _a_lock_is_waited_on(engine)
        assert not off.done()
        await transaction.commit()

    assert (await off).outcome is OperationOutcome.COMPLETE
    assert await _held(engine) == []


async def test_a_learner_that_read_on_before_an_off_stores_nothing_after_it(
    engine: AsyncEngine,
) -> None:
    refs, gate = _references(engine), _Gate()
    off = asyncio.create_task(_off(engine, gate))
    await gate.entered.wait()

    learner = asyncio.create_task(refs.replace(UNIT, PERSON, [_face(1)]))
    try:
        await _a_lock_is_waited_on(engine, unless=learner)
    finally:
        gate.release.set()

    assert (await off).outcome is OperationOutcome.COMPLETE
    assert await learner == 0
    assert await _held(engine) == []


async def test_removing_the_last_reference_turns_the_person_off(engine: AsyncEngine) -> None:
    refs = _references(engine)
    await refs.replace(UNIT, PERSON, [_face(1)])
    await refs.replace(ELSEWHERE, PERSON, [_face(2)])
    first, second = sorted((r.id, r.unit) for r in await matched(refs, UNIT)
                           + await matched(refs, ELSEWHERE))

    assert await remove(refs, FORMER, first[0]) == Removed(turned_off=False)
    assert await _said_no(engine) == []
    assert await remove(refs, PERSON, second[0]) == Removed(turned_off=True)

    async with engine.connect() as conn:
        refused = set(await conn.scalars(sa.select(FACE_REFUSAL.c.picture_sha256)))
    assert await _said_no(engine) == [PERSON]
    assert refused == {_face(1).picture_sha256, _face(2).picture_sha256}


async def test_a_learning_run_that_drops_every_reference_never_turns_anyone_off(
    engine: AsyncEngine,
) -> None:
    refs = _references(engine)
    await refs.replace(UNIT, PERSON, [_face(1)])

    assert await refs.replace(UNIT, PERSON, []) == 0
    assert await _said_no(engine) == []


async def test_a_refused_picture_is_never_learned_again_and_does_not_turn_off(
    engine: AsyncEngine,
) -> None:
    refs = _references(engine)
    await refs.replace(UNIT, PERSON, [_face(1), _face(2)])

    await refuse(refs, PERSON, _face(1).picture_sha256)
    kept = await refs.replace(UNIT, PERSON, [_face(1), _face(2), _face(3)])

    pictures = {r.face.picture_sha256 for r in await matched(refs, UNIT)}
    assert kept == 2 and pictures == {_face(2).picture_sha256, _face(3).picture_sha256}
    await refuse(refs, PERSON, _face(2).picture_sha256)
    await refuse(refs, PERSON, _face(3).picture_sha256)
    assert await _said_no(engine) == []
    assert await _held(engine) == []


async def test_nobody_removes_or_refuses_for_someone_else(engine: AsyncEngine) -> None:
    refs = _references(engine)
    await refs.replace(UNIT, PERSON, [_face(1)])
    reference = (await matched(refs, UNIT))[0]

    assert await remove(refs, OTHER, reference.id) is None
    await refuse(refs, OTHER, _face(1).picture_sha256)

    assert await _held(engine) == [(UNIT, PERSON)]


async def test_an_unknown_person_is_never_matched(engine: AsyncEngine) -> None:
    refs = _references(engine)
    await refs.replace(UNIT, PERSON, [_face(1)])
    async with engine.begin() as conn:
        await conn.execute(sa.update(FACE_REFERENCE).values(person_id="person-face-gone"))

    assert await matched(refs, UNIT) == []


async def test_a_leave_during_a_learning_write_leaves_no_reference(engine: AsyncEngine) -> None:
    refs, units = _references(engine), [UNIT]

    async def member_units(person_id: str) -> tuple[str, ...]:
        return tuple(units)

    refs._member_units = member_units
    async with engine.connect() as leaving:
        transaction = await leaving.begin()
        await lock_people(leaving, (PERSON, FORMER))
        learner = asyncio.create_task(refs.replace(UNIT, PERSON, [_face(1)]))
        await _a_lock_is_waited_on(engine, unless=learner)
        units.clear()
        await transaction.commit()

    assert await learner == 0
    assert await _held(engine) == []


@pytest.mark.parametrize("write", ["reference", "name"])
async def test_a_link_to_an_id_that_is_off_during_a_write_leaves_nothing(
    engine: AsyncEngine, write: str,
) -> None:
    refs, choices = _references(engine), SqlRecognitionChoice(engine)
    bindings = SqlBindingStore(engine)
    await refs.replace(UNIT, PERSON, [_face(1)])
    await choices.turn_off(("person-face-c",), set_by="person-face-c", erasers=())
    before = await bindings.identity_ids(PERSON)
    await bindings.add_alias(former_id="person-face-c", person_id=PERSON)
    read, stale = refs._identity_ids, [before]

    async def ids_read_before_the_link(person_id: str) -> tuple[str, ...] | None:
        return stale.pop() if stale else await read(person_id)

    refs._identity_ids = ids_read_before_the_link
    if write == "reference":
        assert await refs.replace(UNIT, PERSON, [_face(2)]) == 0
    else:
        async with engine.begin() as conn:
            assert await refs.nameable(conn, unit=UNIT, person_id=PERSON, item="item-1",
                                       reference=_face(1).picture_sha256) is None


@pytest.mark.parametrize("how", ["accounts", "former id"])
@pytest.mark.parametrize("off", [True, False])
async def test_linking_an_id_that_is_off_erases_what_was_learned_of_either(
    engine: AsyncEngine, off: bool, how: str,
) -> None:
    refs, choices = _references(engine), SqlRecognitionChoice(engine)
    bindings = SqlBindingStore(engine, linked=LinkErasure(choices, recognition_erasers()))
    linked = OTHER if how == "accounts" else "person-face-c"
    for person in (PERSON, OTHER):
        await refs.replace(UNIT, person, [_face(1)])
        await _sighting(engine, UNIT, person)
    if off:
        await choices.turn_off((linked,), set_by=linked, erasers=())

    done = await (bindings.consolidate(survivor=PERSON, former=OTHER) if how == "accounts"
                  else bindings.add_alias(former_id=linked, person_id=PERSON))

    assert done.status is OutcomeStatus.COMPLETE
    left = [] if how == "accounts" else [(UNIT, OTHER)]
    assert await _held(engine) == (left if off else [(UNIT, PERSON), (UNIT, OTHER)])
    assert await _seen(engine) == set(left if off else [(UNIT, PERSON), (UNIT, OTHER)])


def _membership(engine: AsyncEngine) -> SqlBindingStore:
    topology = FakeTopologySource(rooms={ROOM_1: UNIT, ROOM_2: UNIT, ROOM_3: ELSEWHERE})
    return SqlBindingStore(
        engine, membership_left=LeaveUnitErasure(topology, recognition_erasers()))


async def test_leaving_a_unit_erases_what_was_learned_there_and_no_other(
    engine: AsyncEngine,
) -> None:
    refs, bindings = _references(engine), _membership(engine)
    for person, room in ((PERSON, ROOM_1), (PERSON, ROOM_2), (PERSON, ROOM_3), (OTHER, ROOM_3)):
        await bindings.set_membership(person_id=person, scope=Scope(ScopeKind.ROOM, room),
                                      member=True, source="roster")
    await refs.replace(UNIT, PERSON, [_face(1)])
    await refs.replace(ELSEWHERE, PERSON, [_face(2)])
    await refs.replace(ELSEWHERE, OTHER, [_face(3)])
    for unit, person in ((UNIT, PERSON), (ELSEWHERE, PERSON), (ELSEWHERE, OTHER)):
        await _sighting(engine, unit, person)

    # An operator removal: still in the unit through another room, so nothing goes.
    await bindings.set_membership(person_id=PERSON, scope=Scope(ScopeKind.ROOM, ROOM_1),
                                  member=False, source="operator")
    assert await _held(engine) == [(UNIT, PERSON), (ELSEWHERE, PERSON), (ELSEWHERE, OTHER)]
    assert await _seen(engine) == {(UNIT, PERSON), (ELSEWHERE, PERSON), (ELSEWHERE, OTHER)}

    # The roster loses the last room of the unit.
    await bindings.drop_membership_support(
        person_id=PERSON, scope=Scope(ScopeKind.ROOM, ROOM_2), source="roster")
    assert await _held(engine) == [(ELSEWHERE, PERSON), (ELSEWHERE, OTHER)]
    assert await _seen(engine) == {(ELSEWHERE, PERSON), (ELSEWHERE, OTHER)}

    # A process that cannot place every room erases nothing and leaves the membership to Nora.
    for known in (ROOM_3, ROOM_4):
        partial = FakeTopologySource(rooms={known: ELSEWHERE})
        partial.partial = True
        door = SqlBindingStore(
            engine, membership_left=LeaveUnitErasure(partial, recognition_erasers()))
        for room in (ROOM_3, ROOM_4):
            await bindings.set_membership(person_id=OTHER, scope=Scope(ScopeKind.ROOM, room),
                                          member=True, source="roster")
        with pytest.raises(RuntimeError, match="not known"):
            await door.drop_membership_support(
                person_id=OTHER, scope=Scope(ScopeKind.ROOM, ROOM_3), source="roster")
        assert await _held(engine) == [(ELSEWHERE, PERSON), (ELSEWHERE, OTHER)]
        assert len([m for m in await bindings.memberships_for(OTHER)
                    if m.state is MembershipState.MEMBER]) == 2
    await bindings.drop_membership_support(
        person_id=OTHER, scope=Scope(ScopeKind.ROOM, ROOM_4), source="roster")

    # An operator removal of the last room of the other unit.
    await bindings.set_membership(person_id=OTHER, scope=Scope(ScopeKind.ROOM, ROOM_3),
                                  member=False, source="operator")
    assert await _held(engine) == [(ELSEWHERE, PERSON)]
    assert await _seen(engine) == {(ELSEWHERE, PERSON)}
