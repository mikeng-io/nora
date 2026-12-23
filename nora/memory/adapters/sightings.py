"""Sightings in the claim table: the check at their write, their erasure, and which ones rest on
a reference. A sighting is hidden, never deleted, as any claim a person withdraws is."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import aggregate_order_by, array
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.changes import media_changed, media_lost
from nora.domain.sightings import TakenBack
from nora.infra.sql.cognitive_graph_schema import CLAIM, DISPUTE, EDGE, FORGET_REQUEST
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.infra.sql.gallery_notices import holds_any, tell_media, text_array
from nora.infra.sql.graph_revocations import lock_claim_unit
from nora.infra.sql.schema import SOCIAL_ITEM
from nora.memory.adapters.sighting_limits import named_by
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
_STANDING = ("live", "awaiting_weighing")


def _of_item(*which: sa.ColumnElement[bool]) -> sa.ColumnElement[bool]:
    """Whether the claim cites one of the unit's social items that `which` selects."""
    edge, item = EDGE.alias("sighting_cites"), SOCIAL_ITEM
    return sa.exists(sa.select(1).select_from(edge.join(item, sa.and_(
        item.c.unit == edge.c.unit, item.c.graph_id == edge.c.dst_id,
    ))).where(
        edge.c.unit == _C.unit, edge.c.src_id == _C.id, edge.c.type == "cites", *which,
    ).correlate(CLAIM))


def _shows(picture: str) -> sa.ColumnElement[bool]:
    return sa.any_(sa.func.string_to_array(SOCIAL_ITEM.c.media_ref, ",")) == picture


def _with_post(*columns: Any) -> sa.Select[Any]:
    """`columns` of claims, and the pictures of each social item that a claim cites."""
    edge = EDGE.alias("sighting_cites")
    return sa.select(*columns, SOCIAL_ITEM.c.media_ref).select_from(CLAIM.join(edge, sa.and_(
        edge.c.unit == _C.unit, edge.c.src_id == _C.id, edge.c.type == "cites",
    )).join(SOCIAL_ITEM, sa.and_(
        SOCIAL_ITEM.c.unit == edge.c.unit, SOCIAL_ITEM.c.graph_id == edge.c.dst_id)))


async def hold_nameable(
    conn: AsyncConnection, *, unit: str, claim: Mapping[str, Any], item: str,
    provenance: Mapping[str, Any], consent: SightingConsent | None,
) -> None:
    """Refuse a sighting whose person may not be named, or whose item already names them, or did
    until someone disputed or forgot it. Holds the person's lock, then the unit's claim lock."""
    person = claim["identities"][0] if claim["identities"] else None
    ids = None if consent is None or person is None else await consent.nameable(
        conn, unit=unit, person_id=person, item=item, reference=nearest_picture(claim["trace"]),
        seen_in=provenance.get("seen_in", ()),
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
    await tell_media(
        conn, media_changed, SOCIAL_ITEM.c.unit == unit, SOCIAL_ITEM.c.graph_id == item)


async def tell_names_lost(conn: AsyncConnection, *which: sa.ColumnElement[bool]) -> None:
    """Say so before a write that ends the live sightings that `which` selects."""
    await tell_media(conn, media_lost, named_by(
        SOCIAL_ITEM.c.unit, SOCIAL_ITEM.c.graph_id, *which))


class SightingErasure:
    """People's erase port for sightings: hides every one of a person, in one unit or all."""

    async def erase(
        self, conn: AsyncConnection, person_ids: tuple[str, ...], *, unit: str | None,
    ) -> None:
        await self._hide(conn, person_ids, *(() if unit is None else (_C.unit == unit,)))

    async def erase_reference(
        self, conn: AsyncConnection, person_ids: tuple[str, ...], picture: str, *,
        said: Collection[str],
    ) -> None:
        """Hide the sightings that came nearest to `picture`, or that name the person in a post
        that shows it, unless the post shows one of `said`, which they confirmed: then the name
        stays on that one."""
        await self._hide(conn, person_ids, sa.or_(
            _C.trace == nearest_key(picture), _of_item(_shows(picture))),
            but=_of_item(holds_any(text_array(said))))

    async def erase_resting(
        self, conn: AsyncConnection, person_ids: tuple[str, ...], unit: str, reference: str,
    ) -> None:
        """Hide the unit's sightings of the person that came nearest to `reference`."""
        await self._hide(conn, person_ids, _C.unit == unit, _C.trace == nearest_key(reference))

    async def rested_on(
        self, conn: AsyncConnection, person_ids: tuple[str, ...], picture: str,
    ) -> frozenset[tuple[str, str, frozenset[str]]]:
        """Of each sighting of them in a post that shows `picture`, standing or hidden since: the
        unit, the picture of its nearest reference, and the post's pictures."""
        rows = await conn.execute(_with_post(_C.unit, _C.trace).where(
            _C.part == SIGHTING_PART, _C.identities.overlap(list(person_ids)),
            _C.state.in_((*_STANDING, "hidden")), _shows(picture)))
        return frozenset((row.unit, nearest_picture(row.trace), frozenset(row.media_ref.split(",")))
                         for row in rows)

    async def taken_back(
        self, conn: AsyncConnection, person_ids: Collection[str],
    ) -> tuple[TakenBack, ...]:
        """Every sighting that one of them disputed or forgot, whomever it is about."""
        d, f, ids = DISPUTE.c, FORGET_REQUEST.c, list(person_ids)
        rows = (await conn.execute(sa.union_all(
            _with_post(d.author, _C.identities, d.asserted_at).join(DISPUTE, sa.and_(
                d.unit == _C.unit, d.claim_id == _C.id,
            )).where(_C.part == SIGHTING_PART, d.author.in_(ids)),
            _with_post(f.author, _C.identities, f.asserted_at).join(FORGET_REQUEST, sa.and_(
                f.unit == _C.unit, f.targets.contains(array([_C.id])),
            )).where(_C.part == SIGHTING_PART, f.author.in_(ids)),
        ))).all()
        return tuple(TakenBack(
            row.author, tuple(row.identities), tuple((row.media_ref or "").split(",")),
            row.asserted_at) for row in rows)

    @staticmethod
    async def _hide(
        conn: AsyncConnection, person_ids: tuple[str, ...], *which: sa.ColumnElement[bool],
        but: sa.ColumnElement[bool] | None = None,
    ) -> None:
        """Hide those that `which` selects, but not those that `but` does."""
        held = (_C.part == SIGHTING_PART, _C.identities.overlap(list(person_ids)),
                _C.state.not_in(("superseded", "tombstoned", "hidden")), *which)
        for unit in sorted(await conn.scalars(sa.select(_C.unit).distinct().where(*held))):
            await lock_claim_unit(conn, unit)
        # Told of the ones that stay too: the name is gone from one of the post's pictures.
        await tell_names_lost(conn, *held)
        await conn.execute(sa.update(CLAIM).where(
            *held, *(() if but is None else (~but,))).values(state="hidden"))


class SqlSightings:
    """What recognition needs to know of the sightings a unit holds."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def of(self, unit: str, person_id: str) -> tuple[HeldSighting, ...]:
        """The unit's standing sightings of one person that Nora found herself: one they told
        her stands on their word, whatever she learns."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(sa.select(_C.id, _C.trace).where(
                _C.unit == unit, _C.part == SIGHTING_PART, _C.state.in_(_STANDING),
                _C.identities.contains([person_id]), _C.reasoning != "told",
            ).order_by(_C.id))
            return tuple(HeldSighting(row.id, nearest_picture(row.trace)) for row in rows)

    async def people(self, unit: str) -> frozenset[str]:
        """Everyone a live sighting of the unit names."""
        async with self._engine.connect() as conn:
            return frozenset(await conn.scalars(sa.select(_C.identities[1]).distinct().where(
                _C.unit == unit, _C.part == SIGHTING_PART, _C.state.in_(_STANDING))))

    async def ended(self, unit: str) -> str:
        """A digest of the ids of the unit's sightings that stand no more."""
        async with self._engine.connect() as conn:
            return await conn.scalar(sa.select(sa.func.md5(sa.func.coalesce(
                sa.func.string_agg(_C.id, aggregate_order_by(sa.literal(","), _C.id)), ""))).where(
                _C.unit == unit, _C.part == SIGHTING_PART, _C.state.not_in(_STANDING))) or ""
