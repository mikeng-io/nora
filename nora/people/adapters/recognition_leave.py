"""Leaving a unit erases what was learned of the person there, and linking an identity to one that
said no erases what was learned of either: told by the managed store, inside the transaction that
ended the membership or made the link."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Protocol

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.managed import MembershipState
from nora.domain.managed_ports import TopologySource
from nora.domain.management import Scope, ScopeKind
from nora.infra.sql.recognition_lock import lock_people
from nora.infra.sql.schema_managed import MANAGED_ALIAS, MANAGED_MEMBERSHIP
from nora.people.domain.recognition import LearnedErasure


async def _family(conn: AsyncConnection, person_id: str) -> tuple[str, ...]:
    formers = await conn.scalars(sa.select(MANAGED_ALIAS.c.former_person_id).where(
        MANAGED_ALIAS.c.person_id == person_id))
    return (person_id, *sorted(formers))


class _Choices(Protocol):
    async def agreed(
        self, conn: AsyncConnection, people: Collection[tuple[str, ...]],
    ) -> Collection[tuple[str, ...]]: ...


class LinkErasure:
    """A person gained a former id: unless they still said yes, nothing stays learned of them."""

    def __init__(self, choices: _Choices, erasers: Sequence[LearnedErasure]) -> None:
        self._choices = choices
        self._erasers = tuple(erasers)

    async def __call__(self, conn: AsyncConnection, person_id: str) -> None:
        ids = await _family(conn, person_id)
        await lock_people(conn, ids)
        if not await self._choices.agreed(conn, (ids,)):
            for eraser in self._erasers:
                await eraser.erase(conn, ids, unit=None)


class LeaveUnitErasure:
    """A membership ended: when the person holds no other membership in its unit, they left
    that unit, and every owner erases what it learned of them there. Where a room cannot be
    placed and may exist all the same, it raises: the membership stands until Nora ends it."""

    def __init__(self, topology: TopologySource, erasers: Sequence[LearnedErasure]) -> None:
        self._topology = topology
        self._erasers = tuple(erasers)

    async def _unit_of(self, scope: Scope) -> str | None:
        current: Scope | None = scope
        while current is not None and current.kind in (ScopeKind.ROOM, ScopeKind.SPACE):
            current = await self._topology.parent_of(current)
        if current is not None and current.kind is ScopeKind.UNIT:
            return current.id
        if current is None and not await self._topology.rooms_known():
            raise RuntimeError("a membership's room is not known to this process")
        return None

    async def __call__(self, conn: AsyncConnection, person_id: str, scope: Scope) -> None:
        if not self._erasers:
            return
        unit = await self._unit_of(scope)
        if unit is None:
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
        ids = await _family(conn, person_id)
        await lock_people(conn, ids)
        for eraser in self._erasers:
            await eraser.erase(conn, ids, unit=unit)
