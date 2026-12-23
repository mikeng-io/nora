"""Member lists and looks in Postgres (`nora.people.domain.people_in_reach`)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.changes import management_notice
from nora.domain.managed import (
    MembershipState,
    OperationJournalState,
    OperationRecord,
    PersonLifecycle,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.changes import publish
from nora.infra.sql.managed_rows import _operation_from
from nora.infra.sql.schema_managed import (
    MANAGED_IDENTITY_HOLD,
    MANAGED_MEMBERSHIP,
    MANAGED_OBSERVATION,
    MANAGED_OPERATION,
    MANAGED_PERSON,
    PERSON_LOOK,
)
from nora.people.domain.people_in_reach import KnownPerson, ListedPeople, Look

_P, _M, _L = MANAGED_PERSON.c, MANAGED_MEMBERSHIP.c, PERSON_LOOK.c
_ROOM = ScopeKind.ROOM.value


class SqlPeopleInReach:
    """People's own record of who is on which member list, and how each chose to be drawn."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def listed(self, viewer: str, rooms: Sequence[Scope]) -> ListedPeople:
        """One statement, so nobody is read half before and half after a change."""
        on_list = sa.and_(
            _M.person_id == _P.person_id, _M.scope_kind == _ROOM,
            _M.state == MembershipState.MEMBER.value,
            _M.scope_id.in_([room.id for room in rooms]),
        )
        query = (
            sa.select(
                _P.person_id, _P.display_name, _M.scope_id,
                sa.exists().where(MANAGED_IDENTITY_HOLD.c.person_id == _P.person_id).label("held"),
                _L.person_id.label("chose"), _L.hue, _L.shape, _L.eyes, _L.mouth,
            )
            .select_from(MANAGED_PERSON.outerjoin(MANAGED_MEMBERSHIP, on_list)
                         .outerjoin(PERSON_LOOK, _L.person_id == _P.person_id))
            .where(_P.lifecycle == PersonLifecycle.ACTIVE.value,
                   sa.or_(_M.scope_id.is_not(None), _P.person_id == viewer))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        people: dict[str, KnownPerson] = {}
        lists: dict[Scope, set[str]] = {}
        for row in rows:
            look = None if row.chose is None else Look(row.hue, row.shape, row.eyes, row.mouth)
            people[row.person_id] = KnownPerson(row.person_id, row.display_name, look, row.held)
            if row.scope_id is not None:
                lists.setdefault(Scope(ScopeKind.ROOM, row.scope_id), set()).add(row.person_id)
        return ListedPeople(people, {scope: frozenset(ids) for scope, ids in lists.items()})

    async def list_observed(self, rooms: Sequence[Scope]) -> datetime | None:
        """A source's mark is written before its list is, so it counts once its sync is done."""
        o, done = MANAGED_OBSERVATION.c, MANAGED_OPERATION.c
        whole = sa.and_(
            done.state == OperationJournalState.COMPLETE.value, done.outcome == "complete",
            done.snapshot["complete"].as_boolean(),
        )
        query = (
            sa.select(o.observed_ms, sa.func.coalesce(whole, sa.false()).label("whole"))
            .select_from(MANAGED_OBSERVATION.outerjoin(
                MANAGED_OPERATION, done.operation_id == o.operation_id))
            .where(o.scope_kind == _ROOM, o.scope_id.in_([room.id for room in rooms]))
        )
        async with self._engine.connect() as conn:
            marks = (await conn.execute(query)).all()
        if not marks or not all(mark.whole for mark in marks):
            return None
        return datetime.fromtimestamp(min(mark.observed_ms for mark in marks) / 1000, UTC)

    async def choose(self, person_id: str, look: Look, record: OperationRecord) -> OperationRecord:
        """The look, its record and its notice are one transaction."""
        fields = {"hue": look.hue, "shape": look.shape, "eyes": look.eyes, "mouth": look.mouth}
        async with self._engine.begin() as conn:
            written = await conn.execute(
                pg_insert(MANAGED_OPERATION)
                .values(operation_id=record.operation_id, kind=record.kind,
                        state=record.state.value, steps=dict(record.steps),
                        snapshot=dict(record.snapshot), outcome=record.outcome,
                        detail=record.detail)
                .on_conflict_do_nothing(index_elements=["operation_id"]))
            if written.rowcount:
                active = await conn.scalar(sa.select(_P.person_id).where(
                    _P.person_id == person_id, _P.lifecycle == PersonLifecycle.ACTIVE.value))
                if active is None:
                    raise RuntimeError("nobody active to draw")
                await conn.execute(
                    pg_insert(PERSON_LOOK).values(person_id=person_id, **fields)
                    .on_conflict_do_update(
                        index_elements=["person_id"],
                        set_={**fields, "chosen_at": sa.func.clock_timestamp()}))
                await publish(conn, management_notice("identities", person=person_id))
            row = (await conn.execute(sa.select(MANAGED_OPERATION).where(
                MANAGED_OPERATION.c.operation_id == record.operation_id))).one()
        return _operation_from(row)
