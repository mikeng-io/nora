"""Index media by content hash across all sources. Surface index failures without disrupting
custody or message ingestion.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

import nora.memory as memory
from nora.domain.media import MediaObject
from nora.domain.ports import MediaLookup
from nora.infra.sql.graph_revocations import visible_media
from nora.infra.sql.schema import MEDIA_OBJECTS

log = logging.getLogger("nora.infra.sql.media_objects")
#: The reading fields a word search matches.
_SEARCHED = ("title", "content", "description", "provenance")


def _pass_ceiling() -> datetime | None:
    """The running pass's read ceiling; None live."""
    authority = memory.active_act_authority()
    context = authority.pass_context if authority is not None else None
    return context.ceiling if context is not None else None


class SqlMediaObjectStore:
    """Satisfies `nora.domain.ports.MediaObjectStore`."""

    def __init__(
        self, engine: AsyncEngine, *, metrics: Any = None, unit: str | None = None,
    ) -> None:
        self._engine = engine
        self._metrics = metrics
        self._unit = unit

    def for_audience(self, unit: str) -> SqlMediaObjectStore:
        return SqlMediaObjectStore(self._engine, metrics=self._metrics, unit=unit)

    def _readable_media(self) -> sa.Select[Any]:
        return sa.select(MEDIA_OBJECTS).where(visible_media(unit=self._unit))

    async def save(self, *, obj: MediaObject) -> bool:
        insert = pg_insert(MEDIA_OBJECTS).values(
            sha256=obj.sha256,
            media_type=obj.media_type,
            size=obj.size,
            source=obj.source,
            title=obj.title,
            description=obj.description,
            content=obj.content,
            describe_model=obj.describe_model,
            provenance=obj.provenance or {},
            created_at_ms=obj.created_at_ms,
        )
        stmt = insert.on_conflict_do_update(
            index_elements=[MEDIA_OBJECTS.c.sha256],
            # Repair only shells left when comprehension beats custody. A shell lacks the type
            # for media_fetch and sorts last. Preserve the completed reading and the first
            # source of real rows.
            set_={
                "media_type": insert.excluded.media_type,
                "size": insert.excluded.size,
                "source": insert.excluded.source,
                # Merge birth metadata over existing keys because replacement would lose
                # evidence from an earlier completed reading.
                "provenance": MEDIA_OBJECTS.c.provenance.op("||")(
                    insert.excluded.provenance
                ),
                "created_at_ms": insert.excluded.created_at_ms,
            },
            where=sa.and_(
                MEDIA_OBJECTS.c.media_type == "",
                MEDIA_OBJECTS.c.created_at_ms == 0,
            ),
        )
        try:
            async with self._engine.begin() as conn:
                await conn.execute(stmt)
            return True
        except Exception:
            log.exception("media_objects save failed; media stays deliverable")
            return False

    async def comprehend(
        self, *, sha256: str, title: str, description: str, content: str,
        model: str, provenance: dict[str, object] | None = None,
    ) -> bool:
        """Upsert as inbound because comprehension can precede custody and runs only on received
        bytes. Preserve source and creation time together on conflict and merge provenance so
        neither writer loses evidence.
        """
        insert = pg_insert(MEDIA_OBJECTS).values(
            sha256=sha256, media_type="", size=0, source="inbound",
            title=title, description=description, content=content,
            describe_model=model or None, provenance=provenance or {},
            created_at_ms=0,
        )
        # Ignore empty updates because a repeated voice-note write could erase an existing title
        # or model attribution.
        def _keep(
            column: sa.ColumnElement[Any], incoming: sa.ColumnElement[Any],
        ) -> sa.ColumnElement[Any]:
            return sa.func.coalesce(sa.func.nullif(incoming, ""), column)

        stmt = insert.on_conflict_do_update(
            index_elements=[MEDIA_OBJECTS.c.sha256],
            set_={
                "title": _keep(MEDIA_OBJECTS.c.title, insert.excluded.title),
                "description": _keep(
                    MEDIA_OBJECTS.c.description, insert.excluded.description),
                "content": _keep(MEDIA_OBJECTS.c.content, insert.excluded.content),
                # Use the model itself as the signal because video can have empty description
                # and custody can supply content. Empty model preserves prior attribution.
                "describe_model": sa.func.coalesce(
                    insert.excluded.describe_model,
                    MEDIA_OBJECTS.c.describe_model,
                ),
                # A reading names its model and ends what was owed; stored words alone do not.
                "provenance": sa.case(
                    (insert.excluded.describe_model.is_(None), MEDIA_OBJECTS.c.provenance),
                    else_=MEDIA_OBJECTS.c.provenance.op("-")(sa.literal("reading", sa.Text)),
                ).op("||")(insert.excluded.provenance),
            },
        )
        try:
            async with self._engine.begin() as conn:
                await conn.execute(stmt)
            return True
        except Exception:
            log.exception("media_objects comprehend failed; the read is not cached")
            return False

    async def search(
        self, *, query: str, limit: int = 20,
        sources: tuple[str, ...] = (), since_ms: int = 0,
    ) -> tuple[MediaObject, ...]:
        """`lookup_search` without the availability axis: an unreadable index
        is `()`, the same as no match. A caller that must tell them apart
        (`media_search`) uses `lookup_search`."""
        found = await self.lookup_search(
            query=query, limit=limit, sources=sources, since_ms=since_ms,
        )
        return tuple(found.objects.values())

    async def lookup_search(
        self, *, query: str, limit: int = 20,
        sources: tuple[str, ...] = (), since_ms: int = 0,
    ) -> MediaLookup:
        """Search description and generated provenance newest first. An empty query returns
        recent objects. Empty sources include every source, so the caller chooses the permitted
        scope.
        """
        m = MEDIA_OBJECTS.c
        ceiling = _pass_ceiling()
        text: Callable[[str], Any]
        if ceiling is None:
            stmt, text = self._readable_media(), m.__getitem__
        else:
            # A replayed pass matches each reading as held at its ceiling, under current
            # revocations; an object first recorded after it holds no reading and drops out.
            held = memory.wire.held_media(m.sha256, ceiling).lateral()
            stmt = sa.select(held.c.image).select_from(MEDIA_OBJECTS.join(held, sa.true())).where(
                visible_media(unit=self._unit), held.c.image.is_not(None))
            text = held.c.image.op("->>")
        # Require every word because matching any word admits unrelated items from a
        # multiword query. Title, description and content are searched together because
        # legible text may appear only in content; provenance as text, not `.astext`.
        conditions = [
            sa.or_(*(sa.cast(text(field), sa.Text).ilike(f"%{w}%") for field in _SEARCHED))
            for w in query.split() if w
        ]
        if sources:
            conditions.append(m.source.in_(sources))
        if since_ms > 0:
            conditions.append(m.created_at_ms >= since_ms)
        stmt = stmt.where(*conditions).order_by(m.created_at_ms.desc()).limit(limit)
        try:
            async with self._engine.connect() as conn:
                rows = (await conn.execute(stmt)).all()
        except Exception:
            log.exception("media_objects search failed; the index cannot read")
            return MediaLookup(available=False, reason="store")
        objects = ([_row_to_object(r) for r in rows] if ceiling is None
                   else [MediaObject(**r.image) for r in rows])
        return MediaLookup(available=True, objects={o.sha256: o for o in objects})

    async def get(self, *, sha256: str) -> MediaObject | None:
        stmt = self._readable_media().where(
            MEDIA_OBJECTS.c.sha256 == sha256
        )
        try:
            async with self._engine.connect() as conn:
                row = (await conn.execute(stmt)).first()
        except Exception:
            log.exception("media_object get failed; treating as a miss")
            return None
        return None if row is None else _row_to_object(row)

    async def lookup(self, *, sha256s: tuple[str, ...]) -> MediaLookup:
        """Read multiple hashes together and report availability separately because an index
        outage can look like a collection of unread photos.
        """
        if not sha256s:
            return MediaLookup(available=True, objects={})
        keyed = sa.select(sa.func.unnest(sa.bindparam("keys", type_=sa.ARRAY(sa.Text)))
                          .label("requested")).subquery()
        decisions = sa.select(
            keyed.c.requested, visible_media(keyed.c.requested, unit=self._unit).label("visible"),
        ).cte("media_decisions").prefix_with("MATERIALIZED", dialect="postgresql")
        ceiling = _pass_ceiling()
        if ceiling is None:
            stmt = sa.select(decisions, MEDIA_OBJECTS).select_from(
                decisions.outerjoin(MEDIA_OBJECTS, sa.and_(
                    decisions.c.visible, MEDIA_OBJECTS.c.sha256 == decisions.c.requested,
                )),
            )
        else:
            # Custody time cannot prove a reading. Keep current revocations even in replay.
            held = memory.wire.held_media(decisions.c.requested, ceiling).lateral()
            stmt = sa.select(decisions, held.c.image).select_from(
                decisions.outerjoin(held, decisions.c.visible),
            )
        try:
            async with self._engine.connect() as conn:
                rows = (await conn.execute(stmt, {"keys": list(dict.fromkeys(sha256s))})).all()
        except Exception:
            log.exception("media_objects lookup failed; the join cannot read")
            return MediaLookup(available=False, reason="store")
        return MediaLookup(
            available=True,
            objects=(
                {r.sha256: _row_to_object(r) for r in rows if r.sha256 is not None}
                if ceiling is None else
                {r.requested: MediaObject(**r.image) for r in rows if r.image is not None}
            ),
            revoked=frozenset(r.requested for r in rows if not r.visible),
        )

    async def by_prefix(
        self, *, handle: str, limit: int = 100,
    ) -> tuple[MediaObject, ...]:
        """Return every matching hash because a clipped prefix search can turn a collision into
        an apparently unique match.
        """
        stmt = (
            self._readable_media()
            .where(MEDIA_OBJECTS.c.sha256.like(handle + "%"))
            .order_by(MEDIA_OBJECTS.c.created_at_ms.desc())
            .limit(limit)
        )
        try:
            async with self._engine.connect() as conn:
                rows = (await conn.execute(stmt)).all()
        except Exception:
            log.exception("media_object by_prefix failed; treating as empty")
            return ()
        return tuple(_row_to_object(r) for r in rows)

    async def lookup_prefix(self, *, handle: str, limit: int = 100) -> MediaLookup:
        """`by_prefix`'s read with the axis it lacks: `available=False` when
        the index could not be read, never an empty answer."""
        stmt = (
            self._readable_media()
            .where(MEDIA_OBJECTS.c.sha256.like(handle + "%"))
            .order_by(MEDIA_OBJECTS.c.created_at_ms.desc())
            .limit(limit)
        )
        try:
            async with self._engine.connect() as conn:
                rows = (await conn.execute(stmt)).all()
        except Exception:
            log.exception("media_object lookup_prefix failed; the index cannot read")
            return MediaLookup(available=False, reason="store")
        return MediaLookup(available=True, objects={r.sha256: _row_to_object(r) for r in rows})


def _row_to_object(row: sa.Row[tuple[Any, ...]]) -> MediaObject:
    return MediaObject(
        sha256=row.sha256,
        media_type=row.media_type,
        size=row.size,
        source=row.source,
        description=row.description,
        provenance=dict(row.provenance or {}),
        describe_model=row.describe_model,
        created_at_ms=row.created_at_ms,
        # Read the title column alone because falling back to provenance changes the stored
        # object's round-trip value.
        title=row.title,
        content=row.content,
    )
