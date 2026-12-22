"""Leaving a unit erases what was learned of the person there: told by the managed membership
store, inside the transaction that ended a membership."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.managed import MembershipState
from nora.domain.managed_ports import TopologySource
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.recognition_lock import lock_people
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_MEMBERSHIP
from nora.people.domain.recognition import LearnedErasure


class LeaveUnitErasure:
    """A membership ended: when the person holds no other membership in its unit, they left
    that unit, and every owner erases what it learned of them there."""

    def __init__(self, topology: TopologySource, erasers: Sequence[LearnedErasure]) -> None:
        self._topology = topology
        self._erasers = tuple(erasers)

    async def _unit_of(self, scope: Scope) -> str | None:
        current: Scope | None = scope
        while current is not None and current.kind in (ScopeKind.ROOM, ScopeKind.SPACE):
            current = await self._topology.parent_of(current)
        return current.id if current is not None and current.kind is ScopeKind.UNIT else None

    async def __call__(self, conn: AsyncConnection, person_id: str, scope: Scope) -> None:
        unit = await self._unit_of(scope)
        if unit is None or not self._erasers:
            return
        held = (await conn.execute(
            sa.select(MANAGED_MEMBERSHIP.c.scope_kind, MANAGED_MEMBERSHIP.c.scope_id).where(
                MANAGED_MEMBERSHIP.c.person_id == person_id,
                MANAGED_MEMBERSHIP.c.state == MembershipState.MEMBER.value,
            )
        )).all()
        for row in held:
            if await self._unit_of(Scope(ScopeKind(row.scope_kind), row.scope_id)) == unit:
                return
        formers = await conn.scalars(sa.select(MANAGED_ALIAS.c.former_person_id).where(
            MANAGED_ALIAS.c.person_id == person_id))
        ids = (person_id, *sorted(formers))
        await lock_people(conn, ids)
        for eraser in self._erasers:
            await eraser.erase(conn, ids, unit=unit)
