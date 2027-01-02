"""Contract suite for `MemoryOperations`: `FakeMemoryOperations` and the Postgres
`SqlMemoryIntake` apply a dispute or forget once per id, under one record, and
answer what they cannot act on without applying anything."""

# ruff: noqa: F811 - pytest resolves the imported engine fixture.

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, FORGET_REQUEST
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.schema import MEMORY_OPERATION
from nora.memory import MemoryCommitUncertainError, MemoryOperationIn
from nora.memory.wire import memory_intake
from nora.testing import FakeClaim, FakeMemoryOperations
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import (
    _PERSON,
    _UNIT,
    _registration,
    engine,  # noqa: F401
)

AT = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
DIGEST_1 = "1" * 64
DIGEST_2 = "2" * 64


class _Fake:
    def __init__(self) -> None:
        self.store = FakeMemoryOperations()

    async def claim(
        self, claim_id: str, *, replaces: str | None = None, about: tuple[str, ...] = (_PERSON,),
        part: str = "fact",
    ) -> None:
        if replaces is not None:
            self.store.claims[(_UNIT, replaces)].state = "superseded"
        self.store.claims[(_UNIT, claim_id)] = FakeClaim(about, replaces=replaces, part=part)

    async def forget_by(self, author: str, claim_id: str) -> None:
        claim = self.store.claims[(_UNIT, claim_id)]
        claim.forgotten = True
        if author in claim.identities and claim.state != "superseded":
            claim.state = "hidden"

    async def state(self, claim_id: str) -> str:
        return self.store.claims[(_UNIT, claim_id)].state

    async def effects(self) -> int:
        return len(self.store.effects)

    async def records(self) -> int:
        return len(self.store.records)


class _Sql:
    def __init__(self, engine: Any) -> None:
        self.engine = engine
        self.store = memory_intake(engine, _registration(), zone=HONG_KONG)

    async def claim(
        self, claim_id: str, *, replaces: str | None = None, about: tuple[str, ...] = (_PERSON,),
        part: str = "fact",
    ) -> None:
        row = {
            "id": claim_id, "kind": "claim", "unit": _UNIT, "basis": "inferred",
            "reasoning": "told", "confidence": "high", "part": part, "state": "live",
            "content": {"text": "generated"}, "writer": "generated", "exposure": "external",
            "identities": list(about), **({"grade": "holds"} if part == "grade" else {}),
        }
        graph = SqlCognitiveGraph(self.engine)
        if replaces is None:
            await graph.create(CLAIM, row)
        else:
            await graph.revise(CLAIM, {**row, "replaces": replaces})

    async def forget_by(self, author: str, claim_id: str) -> None:
        await self.store.forget(unit=_UNIT, author=author, targets=(claim_id,), at=AT)

    async def state(self, claim_id: str) -> str:
        async with self.engine.connect() as conn:
            return str(await conn.scalar(sa.select(CLAIM.c.state).where(CLAIM.c.id == claim_id)))

    async def _count(self, *tables: sa.Table) -> int:
        async with self.engine.connect() as conn:
            return sum([
                int(await conn.scalar(sa.select(sa.func.count()).select_from(t)) or 0)
                for t in tables
            ])

    async def effects(self) -> int:
        return await self._count(DISPUTE, FORGET_REQUEST)

    async def records(self) -> int:
        return await self._count(MEMORY_OPERATION)


@pytest.fixture(params=["fake", "sql"])
def world(request: pytest.FixtureRequest) -> Any:
    if request.param == "fake":
        return _Fake()
    return _Sql(request.getfixturevalue("engine"))


def _op(subject: str, *, kind: Any = "dispute", digest: str = DIGEST_1, **fields: Any) -> Any:
    values: dict[str, Any] = {
        "actor": _PERSON, "id": uuid4(), "kind": kind, "unit": _UNIT, "subject": subject,
        "digest": digest, "outcome": "complete", **fields,
    }
    return MemoryOperationIn(**values)


@pytest.mark.parametrize("kind", ["dispute", "forget"])
async def test_concurrent_applies_of_one_id_leave_one_effect_and_one_record(
    world: Any, kind: str,
) -> None:
    await world.claim("claim-1")
    op = _op("claim-1", kind=kind)
    first, second = await asyncio.gather(
        world.store.apply(op, at=AT), world.store.apply(op, at=AT),
    )
    assert sorted((first.status, second.status)) == ["repeat", "written"]
    assert first.record == second.record and first.record.outcome == "complete"
    assert (await world.effects(), await world.records()) == (1, 1)
    assert await world.state("claim-1") == "hidden"

    other = MemoryOperationIn(
        actor=op.actor, id=op.id, kind=op.kind, unit=op.unit, subject="claim-1",
        digest=DIGEST_2, outcome="complete",
    )
    assert (await world.store.apply(other, at=AT)).status == "conflict"
    assert (await world.effects(), await world.records()) == (1, 1)


@pytest.mark.parametrize("kind", ["dispute", "forget"])
async def test_a_claim_the_actor_may_not_act_on_applies_nothing(world: Any, kind: str) -> None:
    await world.claim("claim-old")
    await world.claim("claim-new", replaces="claim-old")
    await world.claim("claim-other", about=("someone-else",))
    await world.claim("claim-grade", part="grade")
    await world.claim("claim-forgotten-old")
    await world.claim("claim-forgotten", replaces="claim-forgotten-old")
    await world.forget_by("someone-else", "claim-forgotten-old")
    applied = (await world.effects(), await world.records())
    for subject in ("claim-old", "claim-unknown", "claim-other", "claim-grade",
                    "claim-forgotten"):
        assert (await world.store.apply(_op(subject, kind=kind), at=AT)).status == "gone", subject
    assert (await world.effects(), await world.records()) == applied
    assert await world.state("claim-new") == "live"


async def test_a_forget_takes_a_disputed_claim_and_a_second_dispute_does_not(
    world: Any,
) -> None:
    await world.claim("claim-1")
    assert (await world.store.apply(_op("claim-1"), at=AT)).status == "written"
    assert (await world.store.apply(_op("claim-1"), at=AT)).status == "gone"
    assert (await world.store.apply(_op("claim-1", kind="forget"), at=AT)).status == "written"
    assert (await world.effects(), await world.records()) == (2, 2)
    assert await world.state("claim-1") == "hidden"


@pytest.mark.parametrize("disputed", [False, True])
async def test_a_second_forget_of_one_claim_applies_nothing(world: Any, disputed: bool) -> None:
    await world.claim("claim-1")
    if disputed:
        assert (await world.store.apply(_op("claim-1"), at=AT)).status == "written"
    assert (await world.store.apply(_op("claim-1", kind="forget"), at=AT)).status == "written"
    applied = (await world.effects(), await world.records())
    assert (await world.store.apply(_op("claim-1", kind="forget"), at=AT)).status == "gone"
    assert (await world.effects(), await world.records()) == applied


async def test_a_rejection_is_recorded_once_and_its_id_refuses_another_effect(
    world: Any,
) -> None:
    rejected = _op("claim-x", outcome="rejected", reason="no_such_claim")
    first = await world.store.record_rejection(rejected)
    again = await world.store.record_rejection(rejected)
    assert (first.status, again.status) == ("written", "repeat")
    assert first.record == again.record and first.record.reason == "no_such_claim"
    changed = MemoryOperationIn(
        actor=_PERSON, id=rejected.id, kind="forget", unit=_UNIT, subject="claim-x",
        digest=DIGEST_2, outcome="rejected", reason="no_such_claim",
    )
    assert (await world.store.record_rejection(changed)).status == "conflict"
    assert await world.store.operation(actor="someone-else", operation_id=rejected.id) is None


class _DropCommitEngine:
    """A real engine whose transactions roll back and then lose the commit's answer."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[Any]:
        async with self._inner.connect() as conn:
            yield _DropCommitConn(conn)


class _DropCommitConn:
    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def begin(self) -> Any:
        return _DropCommitTrans(await self._inner.begin())


class _DropCommitTrans:
    def __init__(self, inner: Any) -> None:
        self._inner = inner

    @property
    def is_active(self) -> bool:
        return bool(self._inner.is_active)

    async def commit(self) -> None:
        await self._inner.rollback()
        raise ConnectionResetError("lost commit reply")

    async def rollback(self) -> None:
        await self._inner.rollback()


async def test_a_commit_whose_answer_is_lost_is_uncertain(world: Any) -> None:
    await world.claim("claim-1")
    if isinstance(world, _Fake):
        world.store.lose_commit = True
        store: Any = world.store
    else:
        store = memory_intake(
            _DropCommitEngine(world.engine), _registration(),  # type: ignore[arg-type]
            zone=HONG_KONG)
    with pytest.raises(MemoryCommitUncertainError):
        await store.apply(_op("claim-1"), at=AT)


async def test_sql_checks_refuse_what_the_record_may_not_hold(engine: Any) -> None:
    base: dict[str, Any] = {
        "actor": _PERSON, "kind": "dispute", "unit": _UNIT, "subject": "claim-1",
        "digest": DIGEST_1, "outcome": "complete", "reason": None,
    }
    bad = (
        ({"kind": "message"}, "ck_memory_operation_kind"),
        ({"outcome": "pending"}, "ck_memory_operation_outcome"),
        ({"digest": "not-hex"}, "ck_memory_operation_digest"),
        ({"subject": ""}, "ck_memory_operation_ids"),
        ({"outcome": "rejected"}, "ck_memory_operation_outcome_reason"),
        ({"reason": "no_such_claim"}, "ck_memory_operation_outcome_reason"),
        ({"outcome": "rejected", "reason": "operation_conflict"}, "ck_memory_operation_reason"),
    )
    for change, constraint in bad:
        with pytest.raises(IntegrityError, match=constraint):
            async with engine.begin() as conn:
                await conn.execute(sa.insert(MEMORY_OPERATION).values(
                    {**base, **change, "id": uuid4()},
                ))
