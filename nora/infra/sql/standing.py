"""Upsert the position because concurrent turns could race a read then insert. The caller
advances fold_count. Append history in the same transaction so a body over the limit rolls back
both writes.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.lineage import (
    BODY,
    HOLD_OPEN,
    I_OWE,
    WORKING_SET,
    Lineage,
    own_room_lineage,
    room_key,
)
from nora.domain.standing import (
    Standing,
    StandingHead,
    working_set_from_json,
    working_set_to_json,
)
from nora.infra.sql.schema import MESSAGES, STANDING, STANDING_REVISION

#: Apply room lineage to every section because they share the same source conversation.
SECTIONS: tuple[str, ...] = (BODY, HOLD_OPEN, I_OWE, WORKING_SET)


def _derived(standing: Standing) -> dict[str, Any]:
    """Prefer the newest folded message time, falling back to the fold instant."""
    as_of: Any = standing.updated_at
    if standing.last_folded_row_id is not None:
        as_of = sa.func.coalesce(
            sa.select(MESSAGES.c.ts)
            .where(
                MESSAGES.c.id == standing.last_folded_row_id,
                MESSAGES.c.hidden_at.is_(None),
            )
            .scalar_subquery(),
            standing.updated_at,
        )
    # Union supplied lineage with room defaults because replacement could erase inherited
    # restrictions.
    own = own_room_lineage(
        room_key(standing.platform, standing.conversation_id), SECTIONS,
    )
    merged = Lineage.of({
        s: tuple(dict.fromkeys((*own.section(s), *standing.lineage.section(s))))
        for s in SECTIONS
    })
    return {
        "lineage": merged.to_json(),
        "exclude_persons": list(standing.exclude_persons),
        "as_of": as_of,
    }


def _standing(row: sa.Row[*tuple[Any, ...]]) -> Standing:
    """Decode heads and revisions identically because the writer copies the same fields to both."""
    return Standing(
        platform=row.platform,
        conversation_id=row.conversation_id,
        body=row.body,
        fold_count=row.fold_count,
        updated_at=row.updated_at,
        last_folded_row_id=row.last_folded_row_id,
        working_set=working_set_from_json(row.working_set),
        lineage=Lineage.from_json(
            row.lineage, origin=room_key(row.platform, row.conversation_id),
        ),
        exclude_persons=tuple(row.exclude_persons or ()),
        # `hold_open` / `i_owe` (`0076_standing_sections`).
        hold_open=row.hold_open,
        i_owe=row.i_owe,
    )


class SqlStandingStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def read(
        self, *, platform: str, conversation_id: str
    ) -> Standing | None:
        stmt = sa.select(STANDING).where(
            STANDING.c.platform == platform,
            STANDING.c.conversation_id == conversation_id,
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).one_or_none()
        if row is None:
            return None
        return _standing(row)

    async def read_head(
        self, *, platform: str, conversation_id: str
    ) -> StandingHead | None:
        """Return a token only when the newest revision matches time, count and body. None for a
        missing token prevents a broken chain from authorizing a stale write.
        """
        head = await self.read(platform=platform, conversation_id=conversation_id)
        if head is None:
            return None
        stmt = (
            sa.select(
                STANDING_REVISION.c.id, STANDING_REVISION.c.updated_at,
                STANDING_REVISION.c.fold_count, STANDING_REVISION.c.body,
            )
            .where(
                STANDING_REVISION.c.platform == platform,
                STANDING_REVISION.c.conversation_id == conversation_id,
            )
            .order_by(
                STANDING_REVISION.c.updated_at.desc(),
                STANDING_REVISION.c.fold_count.desc(),
                STANDING_REVISION.c.id.desc(),
            )
            .limit(1)
        )
        async with self._engine.connect() as conn:
            newest = (await conn.execute(stmt)).one_or_none()
        matches = (
            newest is not None
            and newest.updated_at == head.updated_at
            and newest.fold_count == head.fold_count
            and newest.body == head.body
        )
        return StandingHead(
            standing=head, revision_id=str(newest.id) if matches and newest else None,
        )

    async def read_as_of(
        self, *, platform: str, conversation_id: str, before_ms: int
    ) -> Standing | None:
        """Include revisions at the cutoff because they were already effective. None signals a
        cold start when no fold is recorded yet.
        """
        stmt = (
            sa.select(STANDING_REVISION)
            .where(
                STANDING_REVISION.c.platform == platform,
                STANDING_REVISION.c.conversation_id == conversation_id,
                STANDING_REVISION.c.updated_at <= before_ms,
            )
            .order_by(
                STANDING_REVISION.c.updated_at.desc(),
                # Break ms ties by fold_count. Random UUIDs only make the order total.
                STANDING_REVISION.c.fold_count.desc(),
                STANDING_REVISION.c.id.desc(),
            )
            .limit(1)
        )
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).one_or_none()
        if row is None:
            return None
        return _standing(row)

    async def write(self, *, standing: Standing, source: str = "fold") -> None:
        """Upsert the current position and record the writer on the revision because provenance
        belongs to each historical position.
        """
        stmt = pg_insert(STANDING).values(
            platform=standing.platform,
            conversation_id=standing.conversation_id,
            body=standing.body,
            fold_count=standing.fold_count,
            updated_at=standing.updated_at,
            last_folded_row_id=standing.last_folded_row_id,
            working_set=working_set_to_json(standing.working_set),
            hold_open=standing.hold_open,
            i_owe=standing.i_owe,
            **_derived(standing),
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[STANDING.c.platform, STANDING.c.conversation_id],
            set_={
                "body": stmt.excluded.body,
                "fold_count": stmt.excluded.fold_count,
                "updated_at": stmt.excluded.updated_at,
                # Write both optional sections even when None because omitted keys would
                # preserve stale text.
                "hold_open": stmt.excluded.hold_open,
                "i_owe": stmt.excluded.i_owe,
                # Write the watermark with the position every time. Omitting it would silently
                # retain the old watermark even when the fold advanced.
                "last_folded_row_id": stmt.excluded.last_folded_row_id,
                # Write even an empty working set because omission silently retains undelivered
                # items the caller cleared.
                "working_set": stmt.excluded.working_set,
                # The derived-row columns (`0073_lineage`), recomputed by
                # `_derived` on every write and never kept from the old row.
                "lineage": stmt.excluded.lineage,
                "exclude_persons": stmt.excluded.exclude_persons,
                "as_of": stmt.excluded.as_of,
            },
        )
        # Append identical values in the same transaction so history cannot diverge from the
        # head. Allocate a new id even for identical folds because each write needs its own
        # revision.
        revision = sa.insert(STANDING_REVISION).values(
            platform=standing.platform,
            conversation_id=standing.conversation_id,
            body=standing.body,
            fold_count=standing.fold_count,
            updated_at=standing.updated_at,
            last_folded_row_id=standing.last_folded_row_id,
            source=source,
            working_set=working_set_to_json(standing.working_set),
            hold_open=standing.hold_open,
            i_owe=standing.i_owe,
            **_derived(standing),
        )
        async with self._engine.begin() as conn:
            await conn.execute(stmt)
            await conn.execute(revision)
