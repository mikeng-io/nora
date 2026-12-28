"""The recognition choice against real Postgres: turning off records the choice and erases
every reference in one transaction, the journal beside it is safe to repeat, and the holder's
own read shows the state only to them, partial when it cannot be read."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.api import recognition as wired_recognition
from nora.config import RecognitionConfig
from nora.domain.api import (
    Caller,
    CallerKind,
    OperationOutcome,
    OperationRequest,
    ReadOutcome,
    ReadRequest,
)
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.schema import FACE_REFERENCE, PERSON_CONSENT
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_PERSON
from nora.media import FaceReferenceErasure, SqlFaceReferences
from nora.media.domain.face_references import LearnedFace
from nora.memory.wire import SightingErasure
from nora.people import (
    AuthorityService,
    IdentityItem,
    PeopleInReach,
    RecognitionOperations,
    SocialChoiceOperations,
    SqlPeopleInReach,
    SqlRecognitionChoice,
    identities_route,
    management_operations_route,
)
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.infra.recognition_world import matched

PERSON = "person-recog-a"
OTHER = "person-recog-b"
FORMER = "person-recog-a-old"
UNIT, ELSEWHERE = "unit-recog-1", "unit-recog-2"
POSTED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
_WINDOW = timedelta(minutes=5)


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


def _caller(person: str = PERSON) -> Caller:
    return Caller(kind=CallerKind.PERSON, person_id=person, session_id="sess-1")


def _face(n: int) -> LearnedFace:
    return LearnedFace(
        vector=tuple(float(n) / 1000 + i / 10_000 for i in range(128)), matcher="matcher-v1",
        picture_sha256=f"{n:064x}", source=f"item-{n}", source_at=POSTED_AT,
        quality={"width": 96, "sharpness": 0.8},
    )


def _ops(engine: AsyncEngine, bindings: Any = None, *, erasers: Any = None,
         choices: Any = None, running: bool = True) -> RecognitionOperations:
    return RecognitionOperations(
        bindings=bindings or SqlBindingStore(engine),
        choices=choices or SqlRecognitionChoice(engine),
        erasers=(FaceReferenceErasure(),) if erasers is None else erasers,
        running=running,
    )


def _references(engine: AsyncEngine) -> SqlFaceReferences:
    bindings = SqlBindingStore(engine)
    return SqlFaceReferences(
        engine, choices=SqlRecognitionChoice(engine),
        identity_ids=bindings.identity_ids, member_units=_in_unit, sightings=SightingErasure(),
    )


async def _in_unit(person_id: str) -> tuple[str, ...]:
    return (UNIT,)


async def _count(engine: AsyncEngine, table: sa.Table) -> int:
    async with engine.connect() as conn:
        return int(await conn.scalar(sa.select(sa.func.count()).select_from(table)) or 0)


async def _choice_rows(engine: AsyncEngine) -> set[tuple[str, str]]:
    """What is stored under the ids of the one who acts here."""
    async with engine.connect() as conn:
        rows = await conn.execute(sa.select(
            PERSON_CONSENT.c.person_id, PERSON_CONSENT.c.state,
        ).where(PERSON_CONSENT.c.person_id != OTHER))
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
    assert [r.person_id for r in await matched(refs, UNIT)] == [OTHER]
    assert await _count(engine, FACE_REFERENCE) == 1


async def test_an_erase_that_fails_leaves_the_choice_and_the_references(
    engine: AsyncEngine,
) -> None:
    refs = _references(engine)
    await refs.replace(UNIT, PERSON, [_face(1)])
    ops = _ops(engine, erasers=(FaceReferenceErasure(), _FailingEraser()))

    answer = await ops.submit(_caller(), kind="turn_off_recognition", operation_id=uuid4())

    assert answer.outcome is OperationOutcome.UNAVAILABLE
    assert await _choice_rows(engine) == {(PERSON, "on")}
    assert await _count(engine, FACE_REFERENCE) == 1


async def test_off_without_an_eraser_wired_is_unavailable(engine: AsyncEngine) -> None:
    answer = await _ops(engine, erasers=()).submit(
        _caller(), kind="turn_off_recognition", operation_id=uuid4())

    assert answer.outcome is OperationOutcome.UNAVAILABLE
    assert await _choice_rows(engine) == {(PERSON, "on")}


async def test_the_route_without_recognition_answers_unavailable() -> None:
    route = management_operations_route(
        bindings=FakeBindingStore(), sessions=FakeSessionAuthority(),
        statements=FakeStatementRecord(), fresh_proof_window=_WINDOW)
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


class _LinkedMeanwhile(SqlBindingStore):
    """Scaffolding: another account is linked after the operation first read the person's ids."""

    reads = 0

    async def identity_ids(self, person_id: str) -> tuple[str, ...] | None:
        self.reads += 1
        return (PERSON,) if self.reads <= 2 else (PERSON, OTHER)


async def test_an_id_linked_while_the_operation_runs_is_turned_off_too(
    engine: AsyncEngine,
) -> None:
    refs = _references(engine)
    await refs.replace(UNIT, PERSON, [_face(1)])
    await refs.replace(UNIT, OTHER, [_face(2)])

    answer = await _ops(engine, bindings=_LinkedMeanwhile(engine)).submit(
        _caller(), kind="turn_off_recognition", operation_id=uuid4())

    assert answer.outcome is OperationOutcome.COMPLETE
    assert await _count(engine, FACE_REFERENCE) == 0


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
        bindings=FakeBindingStore(), sessions=FakeSessionAuthority(),
        statements=FakeStatementRecord(), fresh_proof_window=_WINDOW)

    proof = {spec.kind: spec.fresh_proof for spec in route.kinds}

    assert (proof["turn_off_recognition"], proof["turn_on_recognition"]) == (False, True)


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
        bindings=bindings, sessions=FakeSessionAuthority(),
        statements=FakeStatementRecord(), fresh_proof_window=_WINDOW,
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


def _nobody_else(engine: AsyncEngine) -> PeopleInReach:
    """Access that answers, over an installation with no room."""
    bindings, topology = SqlBindingStore(engine), FakeTopologySource()
    return PeopleInReach(
        topology=topology, reads=SqlPeopleInReach(engine), room_label=lambda _p, _c: "",
        authority=AuthorityService(bindings, FakeStatementRecord(), FakeGrantStore(), topology))


async def _forget_the_answers(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.delete(PERSON_CONSENT))


async def test_a_yes_that_somebody_else_set_is_none_until_they_say_it_themselves(
    engine: AsyncEngine,
) -> None:
    ops = _ops(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.update(PERSON_CONSENT).values(set_by=OTHER))
    assert (await ops.own(PERSON)).state == "unanswered"  # type: ignore[union-attr]

    said = await ops.submit(_caller(), kind="turn_on_recognition", operation_id=uuid4())

    assert said.outcome is OperationOutcome.COMPLETE
    assert (await ops.own(PERSON)).state == "on"  # type: ignore[union-attr]


async def _identity(engine: AsyncEngine, recognition: Any, person: str = PERSON,
                    item: str | None = PERSON) -> Any:
    async def _on(_person: str) -> bool:
        return False

    bindings = SqlBindingStore(engine)
    social = SocialChoiceOperations(
        bindings=bindings, registry=FakeIdentityRegistry(), social_off=_on)
    route = identities_route(bindings=bindings, recognition=recognition, social=social,
                             people=_nobody_else(engine))
    return await route.item_handler(ReadRequest(caller=_caller(person), item_id=item))


async def test_the_holder_reads_that_they_have_not_answered_and_then_what_they_said(
    engine: AsyncEngine,
) -> None:
    await _forget_the_answers(engine)
    ops = _ops(engine)

    async def shown() -> dict[str, Any]:
        read = await _identity(engine, ops)
        assert read.outcome is ReadOutcome.OK and read.complete
        return read.payload.model_dump(mode="json")["recognition"]

    assert await shown() == {"state": "unanswered", "since": None, "told": True, "everywhere": True,
                             "group_pictures": False}
    await ops.submit(_caller(), kind="turn_off_recognition", operation_id=uuid4())
    assert (await shown())["state"] == "off"
    await ops.submit(_caller(), kind="turn_on_recognition", operation_id=uuid4())
    again = await shown()
    assert again["state"] == "on" and again["since"] is not None


async def test_where_nobody_is_recognised_it_reads_not_started_and_an_off_still_shows(
    engine: AsyncEngine,
) -> None:
    ops = wired_recognition(engine=engine, bindings=SqlBindingStore(engine),
                            settings=RecognitionConfig())

    read = await _identity(engine, ops)
    assert read.payload.model_dump(mode="json")["recognition"] == {
        "state": "not_started", "since": None, "told": True, "everywhere": True,
        "group_pictures": False}

    await ops.submit(_caller(), kind="turn_off_recognition", operation_id=uuid4())
    assert (await ops.own(PERSON)).state == "off"  # type: ignore[union-attr]


async def test_a_learner_stores_only_in_a_unit_the_person_belongs_to(engine: AsyncEngine) -> None:
    refs = _references(engine)

    assert await refs.replace(UNIT, PERSON, [_face(1)]) == 1
    assert await refs.replace(ELSEWHERE, PERSON, [_face(2)]) == 0
    assert [r.unit for r in await matched(refs, UNIT)] == [UNIT]


@pytest.mark.parametrize("broken", ["choice", "unwired"])
async def test_a_state_that_cannot_be_read_is_null_and_the_read_partial(
    engine: AsyncEngine, broken: str,
) -> None:
    recognition = {
        "choice": _ops(engine, choices=_ChoicesDown(engine)),
        "unwired": None,
    }[broken]

    read = await _identity(engine, recognition)

    assert read.outcome is ReadOutcome.OK and not read.complete
    assert read.failed_sources == ("people.recognition",)
    body = read.payload.model_dump(mode="json")
    assert body["recognition"] is None and body["id"] == PERSON


async def test_nobody_else_reads_the_field_or_that_it_is_missing(engine: AsyncEngine) -> None:
    other = await _identity(engine, _ops(engine), person=OTHER, item=PERSON)
    elsewhere = IdentityItem.model_validate(
        {"id": PERSON, "name": "Generated A", "self": False, "look": None})

    assert other.outcome is ReadOutcome.NOTHING_FOUND and other.payload is None
    assert "recognition" not in elsewhere.model_dump(mode="json")
