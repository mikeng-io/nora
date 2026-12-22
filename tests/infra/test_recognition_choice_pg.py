"""The recognition choice against real Postgres: turning off records the choice and erases
every reference in one transaction, the journal beside it is safe to repeat, and the holder's
own read shows the state only to them, partial when it cannot be read."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.api import recognition as wired_recognition
from nora.domain.api import (
    Caller,
    CallerKind,
    OperationOutcome,
    OperationRequest,
    ReadOutcome,
    ReadRequest,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema import FACE_REFERENCE, PERSON_CONSENT
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_PERSON
from nora.media import FaceReferenceErasure, SqlFaceReferences
from nora.media.domain.face_references import LearnedFace
from nora.memory.wire import SightingErasure
from nora.people import (
    IdentityItem,
    RecognitionOperations,
    SqlRecognitionChoice,
    identities_route,
    management_operations_route,
)
from nora.testing.managed import FakeBindingStore
from nora.testing.session_authority import FakeSessionAuthority

PERSON = "person-recog-a"
OTHER = "person-recog-b"
FORMER = "person-recog-a-old"
UNIT, ELSEWHERE = "unit-recog-1", "unit-recog-2"
TOLD_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
_WINDOW = timedelta(minutes=5)


class _Told:
    """Scaffolding: the notice reached `person` in the units given."""

    def __init__(self, told: Mapping[str, Mapping[str, datetime]]) -> None:
        self.told_in = told

    async def told(self, person_ids: tuple[str, ...]) -> Mapping[str, datetime]:
        return {unit: at for pid in person_ids for unit, at in self.told_in.get(pid, {}).items()}


class _Unreadable:
    async def told(self, person_ids: tuple[str, ...]) -> Mapping[str, datetime]:
        raise RuntimeError("notice store down")


class _FailingEraser:
    async def erase(self, conn: Any, person_ids: tuple[str, ...], *, unit: str | None) -> None:
        raise RuntimeError("graph eraser down")


class _ChoicesDown(SqlRecognitionChoice):
    async def choices(self, person_ids: Any) -> Any:
        raise RuntimeError("choice store down")


class _JournalCrash(SqlBindingStore):
    """Scaffolding: the journal's last write is lost once, as a crash between the two would."""

    crash = True

    async def update_operation(self, record: Any) -> Any:
        if self.crash:
            self.crash = False
            raise RuntimeError("process died")
        return await super().update_operation(record)


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_sql_engine(clean_pg_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(sa.insert(MANAGED_PERSON), [
                {"person_id": PERSON, "display_name": "Generated A"},
                {"person_id": OTHER, "display_name": "Generated B"},
            ])
            await conn.execute(sa.insert(MANAGED_ALIAS).values(
                former_person_id=FORMER, person_id=PERSON))
        yield engine
    finally:
        await engine.dispose()


def _caller(person: str = PERSON) -> Caller:
    return Caller(kind=CallerKind.PERSON, person_id=person, session_id="sess-1")


def _face(n: int) -> LearnedFace:
    return LearnedFace(
        vector=tuple(float(n) / 1000 + i / 10_000 for i in range(128)), matcher="matcher-v1",
        picture_sha256=f"{n:064x}", source=f"item-{n}", source_at=TOLD_AT,
        quality={"width": 96, "sharpness": 0.8},
    )


def _ops(engine: AsyncEngine, bindings: Any = None, *, erasers: Any = None,
         notice: Any = None, choices: Any = None) -> RecognitionOperations:
    return RecognitionOperations(
        bindings=bindings or SqlBindingStore(engine),
        choices=choices or SqlRecognitionChoice(engine),
        erasers=(FaceReferenceErasure(),) if erasers is None else erasers,
        notice=notice or _Told({PERSON: {UNIT: TOLD_AT}}),
    )


def _references(engine: AsyncEngine, notice: Any = None) -> SqlFaceReferences:
    bindings = SqlBindingStore(engine)
    return SqlFaceReferences(
        engine, choices=SqlRecognitionChoice(engine),
        notice=notice or _Told({PERSON: {UNIT: TOLD_AT}, OTHER: {UNIT: TOLD_AT}}),
        identity_ids=bindings.identity_ids, member_units=_in_unit, sightings=SightingErasure(),
    )


async def _in_unit(person_id: str) -> tuple[str, ...]:
    return (UNIT,)


async def _count(engine: AsyncEngine, table: sa.Table) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(table)) or 0)


async def _choice_rows(engine: AsyncEngine) -> set[tuple[str, str]]:
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(PERSON_CONSENT.c.person_id, PERSON_CONSENT.c.state))
        return {(r.person_id, r.state) for r in rows}


async def test_off_erases_every_reference_and_completes(engine: AsyncEngine) -> None:
    refs = _references(engine)
    assert await refs.replace(UNIT, PERSON, [_face(1), _face(2)]) == 2
    assert await refs.replace(UNIT, OTHER, [_face(3)]) == 1

    answer = await _ops(engine).submit(_caller(), kind="turn_off_recognition",
                                       operation_id=uuid4())

    assert answer.outcome is OperationOutcome.COMPLETE
    assert answer.payload is not None and answer.payload.subject is None
    assert await _choice_rows(engine) == {(PERSON, "off")}
    assert [r.person_id for r in await refs.for_matching(UNIT)] == [OTHER]
    assert await _count(engine, FACE_REFERENCE) == 1


async def test_an_erase_that_fails_leaves_the_choice_and_the_references(
    engine: AsyncEngine,
) -> None:
    refs = _references(engine)
    await refs.replace(UNIT, PERSON, [_face(1)])
    ops = _ops(engine, erasers=(FaceReferenceErasure(), _FailingEraser()))

    answer = await ops.submit(_caller(), kind="turn_off_recognition", operation_id=uuid4())

    assert answer.outcome is OperationOutcome.UNAVAILABLE
    assert await _choice_rows(engine) == set()
    assert await _count(engine, FACE_REFERENCE) == 1


async def test_off_without_an_eraser_wired_is_unavailable(engine: AsyncEngine) -> None:
    answer = await _ops(engine, erasers=()).submit(
        _caller(), kind="turn_off_recognition", operation_id=uuid4())

    assert answer.outcome is OperationOutcome.UNAVAILABLE
    assert await _choice_rows(engine) == set()


async def test_the_route_without_recognition_answers_unavailable() -> None:
    route = management_operations_route(
        bindings=FakeBindingStore(), sessions=FakeSessionAuthority(), fresh_proof_window=_WINDOW)
    body = route.kinds[1].request_type.model_validate(
        {"id": uuid4(), "kind": "turn_off_recognition"})

    answer = await route.submit_handler(OperationRequest(caller=_caller(), payload=body))

    assert answer.outcome is OperationOutcome.UNAVAILABLE


async def test_off_sent_again_after_a_crash_completes_and_erases_nothing_more(
    engine: AsyncEngine,
) -> None:
    refs = _references(engine)
    await refs.replace(UNIT, PERSON, [_face(1)])
    ops = _ops(engine, bindings=_JournalCrash(engine))
    operation_id = uuid4()

    first = await ops.submit(_caller(), kind="turn_off_recognition", operation_id=operation_id)
    assert first.outcome is OperationOutcome.UNCERTAIN
    assert await _count(engine, FACE_REFERENCE) == 0
    await refs.replace(UNIT, PERSON, [_face(2)])  # off already: a learner stores nothing

    again = await ops.submit(_caller(), kind="turn_off_recognition", operation_id=operation_id)
    replay = await ops.submit(_caller(), kind="turn_off_recognition", operation_id=operation_id)

    assert again.outcome is OperationOutcome.COMPLETE
    assert replay.outcome is OperationOutcome.COMPLETE
    assert await _count(engine, FACE_REFERENCE) == 0
    assert await _choice_rows(engine) == {(PERSON, "off")}


async def test_an_on_left_open_is_never_applied_again(engine: AsyncEngine) -> None:
    ops = _ops(engine, bindings=_JournalCrash(engine))
    await ops.submit(_caller(), kind="turn_off_recognition", operation_id=uuid4())
    on_id = uuid4()
    ops._bindings.crash = True  # type: ignore[attr-defined]

    assert (await ops.submit(_caller(), kind="turn_on_recognition", operation_id=on_id)
            ).outcome is OperationOutcome.UNCERTAIN
    await ops.submit(_caller(), kind="turn_off_recognition", operation_id=uuid4())

    resent = await ops.submit(_caller(), kind="turn_on_recognition", operation_id=on_id)

    assert resent.outcome is OperationOutcome.UNCERTAIN
    assert await _choice_rows(engine) == {(PERSON, "off")}


async def test_on_needs_fresh_proof_and_off_does_not() -> None:
    route = management_operations_route(
        bindings=FakeBindingStore(), sessions=FakeSessionAuthority(), fresh_proof_window=_WINDOW)

    proof = {spec.kind: spec.fresh_proof for spec in route.kinds}

    assert proof == {"end_session": False, "turn_off_recognition": False,
                     "turn_on_recognition": True}


async def test_a_former_id_that_is_off_keeps_the_person_off_until_they_turn_on(
    engine: AsyncEngine,
) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.insert(PERSON_CONSENT).values(
            person_id=FORMER, consent="recognition", state="off", set_by=FORMER))
    refs, ops = _references(engine), _ops(engine)

    assert await refs.replace(UNIT, PERSON, [_face(1)]) == 0
    assert (await ops.own(PERSON)).state == "off"  # type: ignore[union-attr]

    on = await ops.submit(_caller(), kind="turn_on_recognition", operation_id=uuid4())

    assert on.outcome is OperationOutcome.COMPLETE
    assert await _choice_rows(engine) == {(PERSON, "on"), (FORMER, "on")}
    assert await refs.replace(UNIT, PERSON, [_face(1)]) == 1


async def test_another_persons_operation_reads_as_nothing(engine: AsyncEngine) -> None:
    bindings = SqlBindingStore(engine)
    route = management_operations_route(
        bindings=bindings, sessions=FakeSessionAuthority(), fresh_proof_window=_WINDOW,
        recognition=_ops(engine, bindings))
    operation_id = uuid4()
    body = route.kinds[1].request_type.model_validate(
        {"id": operation_id, "kind": "turn_off_recognition"})
    await route.submit_handler(OperationRequest(caller=_caller(), payload=body))

    own = await route.get_handler(ReadRequest(caller=_caller(), item_id=str(operation_id)))
    other = await route.get_handler(ReadRequest(caller=_caller(OTHER), item_id=str(operation_id)))

    assert own.outcome is ReadOutcome.OK and own.payload is not None
    assert own.payload.kind == "turn_off_recognition"
    assert other.outcome is ReadOutcome.NOTHING_FOUND
    assert await _choice_rows(engine) == {(PERSON, "off")}


async def _identity(engine: AsyncEngine, recognition: Any, person: str = PERSON,
                    item: str | None = PERSON) -> Any:
    route = identities_route(bindings=SqlBindingStore(engine), recognition=recognition)
    return await route.item_handler(ReadRequest(caller=_caller(person), item_id=item))


async def test_the_holder_reads_on_once_told_in_one_unit_and_learning_follows_the_unit(
    engine: AsyncEngine,
) -> None:
    notice = _Told({PERSON: {UNIT: TOLD_AT}})
    refs = _references(engine, notice)

    read = await _identity(engine, _ops(engine, notice=notice))

    assert read.outcome is ReadOutcome.OK and read.complete
    assert read.payload.model_dump(mode="json")["recognition"] == {
        "state": "on", "since": "2026-12-01T09:00:00Z"}
    assert await refs.replace(UNIT, PERSON, [_face(1)]) == 1
    assert await refs.replace(ELSEWHERE, PERSON, [_face(2)]) == 0
    assert [r.unit for r in await refs.for_matching(UNIT)] == [UNIT]


async def test_never_chose_and_never_told_is_not_started(engine: AsyncEngine) -> None:
    read = await _identity(engine, wired_recognition(engine=engine,
                                                     bindings=SqlBindingStore(engine)))

    assert read.payload.model_dump(mode="json")["recognition"] == {
        "state": "not_started", "since": None}


@pytest.mark.parametrize("broken", ["choice", "notice", "unwired"])
async def test_a_state_that_cannot_be_read_is_null_and_the_read_partial(
    engine: AsyncEngine, broken: str,
) -> None:
    recognition = {
        "choice": _ops(engine, choices=_ChoicesDown(engine)),
        "notice": _ops(engine, notice=_Unreadable()),
        "unwired": None,
    }[broken]

    read = await _identity(engine, recognition)

    assert read.outcome is ReadOutcome.OK and not read.complete
    assert read.failed_sources == ("people.recognition",)
    body = read.payload.model_dump(mode="json")
    assert body["recognition"] is None and body["id"] == PERSON


async def test_nobody_else_reads_the_field_or_that_it_is_missing(engine: AsyncEngine) -> None:
    other = await _identity(engine, _ops(engine), person=OTHER, item=PERSON)
    elsewhere = IdentityItem(id=PERSON, display_name="Generated A")

    assert other.outcome is ReadOutcome.NOTHING_FOUND and other.payload is None
    assert "recognition" not in elsewhere.model_dump(mode="json")


