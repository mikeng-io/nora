"""Sightings in the claim table: the check at their write, their erasure, and which ones rest on
a reference. A sighting is hidden, never deleted, as any claim a person withdraws is."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, EDGE, FORGET_REQUEST
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_ports import AdmissionWriteRefusedError
from nora.memory.domain.sightings import (
    SIGHTING_PART,
    HeldSighting,
    SightingConsent,
    nearest_key,
    nearest_picture,
)

_C = CLAIM.c
#: Told which items (unit, graph id) are about to lose a name, on the writer's transaction.
LosingNames = Callable[[AsyncConnection, Collection[tuple[str, str]]], Awaitable[None]]
_STANDING = ("live", "awaiting_weighing")


def _of_item(*which: sa.ColumnElement[bool]) -> sa.ColumnElement[bool]:
    """Whether the claim cites one of the unit's social items that `which` selects."""
    edge, item = EDGE.alias("sighting_cites"), SOCIAL_ITEM
    return sa.exists(sa.select(1).select_from(edge.join(item, sa.and_(
        item.c.unit == edge.c.unit, item.c.graph_id == edge.c.dst_id,
    ))).where(
        edge.c.unit == _C.unit, edge.c.src_id == _C.id, edge.c.type == "cites", *which,
    ).correlate(CLAIM))


async def hold_nameable(
    conn: AsyncConnection, *, unit: str, claim: Mapping[str, Any], item: str,
    consent: SightingConsent | None,
) -> None:
    """Refuse a sighting whose person may not be named, or whose item already names them, or did
    until someone disputed or forgot it. Holds the person's lock, then the unit's claim lock."""
    person = claim["identities"][0] if claim["identities"] else None
    ids = None if consent is None or person is None else await consent.nameable(
        conn, unit=unit, person_id=person, item=item, reference=nearest_picture(claim["trace"]),
    )
    if ids is None:
        raise AdmissionWriteRefusedError(Refusal("not_nameable", "identities"))
    await lock_claim_unit(conn, unit)
    said_no = sa.or_(
        sa.exists().where(DISPUTE.c.unit == _C.unit, DISPUTE.c.claim_id == _C.id),
        sa.exists().where(
            FORGET_REQUEST.c.unit == _C.unit, FORGET_REQUEST.c.targets.contains(array([_C.id])),
        ),
    )
    if await conn.scalar(sa.select(sa.exists().where(
        _C.unit == unit, _C.part == SIGHTING_PART, _C.identities.overlap(list(ids)),
        _of_item(SOCIAL_ITEM.c.graph_id == item), sa.or_(_C.state.in_(_STANDING), said_no),
    ))):
        raise AdmissionWriteRefusedError(Refusal("already_sighted", "citations", item))
    # The `about` edge every claim carries needs the person's own pointer entity.
    await SqlCognitiveGraph.identity_pointer_in(conn, unit, claim["identities"][0])


class SightingErasure:
    """People's erase port for sightings: hides every one of a person, in one unit or all.
    `losing` is told, in the same transaction, which items (unit, graph id) lose a live name."""

    def __init__(self, losing: LosingNames | None = None) -> None:
        self._losing = losing

    async def erase(
        self, conn: AsyncConnection, person_ids: tuple[str, ...], *, unit: str | None,
    ) -> None:
        await self._hide(conn, person_ids, *(() if unit is None else (_C.unit == unit,)))

    async def erase_reference(
        self, conn: AsyncConnection, person_ids: tuple[str, ...], picture: str,
    ) -> None:
        """Hide the sightings that came nearest to `picture`, or that name the person in it."""
        shown = _of_item(
            sa.any_(sa.func.string_to_array(SOCIAL_ITEM.c.media_ref, ",")) == picture)
        await self._hide(conn, person_ids, sa.or_(_C.trace == nearest_key(picture), shown))

    async def _hide(
        self, conn: AsyncConnection, person_ids: tuple[str, ...], *which: sa.ColumnElement[bool],
    ) -> None:
        held = (_C.part == SIGHTING_PART, _C.identities.overlap(list(person_ids)),
                _C.state.not_in(("superseded", "tombstoned", "hidden")), *which)
        for unit in sorted(await conn.scalars(sa.select(_C.unit).distinct().where(*held))):
            await lock_claim_unit(conn, unit)
        if self._losing is not None:
            cited = await conn.execute(sa.select(EDGE.c.unit, EDGE.c.dst_id).distinct().join_from(
                CLAIM, EDGE, sa.and_(EDGE.c.unit == _C.unit, EDGE.c.src_id == _C.id,
                                     EDGE.c.type == "cites")).where(*held, _C.state == "live"))
            await self._losing(conn, tuple(cited.tuples()))
        await conn.execute(sa.update(CLAIM).where(*held).values(state="hidden"))


class SqlSightings:
    """What recognition needs to know of the sightings a unit holds."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def of(self, unit: str, person_id: str) -> tuple[HeldSighting, ...]:
        """The unit's standing sightings of one person."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(sa.select(_C.id, _C.trace).where(
                _C.unit == unit, _C.part == SIGHTING_PART, _C.state.in_(_STANDING),
                _C.identities.contains([person_id]),
            ).order_by(_C.id))
            return tuple(HeldSighting(row.id, nearest_picture(row.trace)) for row in rows)

    async def people(self, unit: str) -> frozenset[str]:
        """Everyone a live sighting of the unit names."""
        async with self._engine.connect() as conn:
            return frozenset(await conn.scalars(sa.select(_C.identities[1]).distinct().where(
                _C.unit == unit, _C.part == SIGHTING_PART, _C.state.in_(_STANDING))))
