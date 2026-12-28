"""Read scoped transcript windows, references and prior sends.

Lexical matches use the current edit and exclude withdrawn words.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.lineage import PORTAL, UNRESOLVED, Lineage
from nora.domain.media import TranscriptKind
from nora.domain.models import RowReactions
from nora.domain.transcript_history import (
    RECORD_QUERY_MAX,
    RECORD_REF_TABLES,
    RecordHit,
    RecordQuery,
    RecordRefHit,
)
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.record_store import (
    _latest_edit,
    reaction_states,
    transcript_row,
    transcript_select,
    with_reactions,
)
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGE_REACTION, MESSAGES

__all__ = ["WORD_SIMILARITY_MIN", "SqlTranscriptHistory"]

_EARLIEST_MS, _LATEST_MS = -(2**63), 2**62
#: Her lines one read of a page's turns returns, far above what they say.
_TURN_LINES_MAX = 1000

#: Lower the trigram threshold because embedded Chinese names can score below PostgreSQL's
#: default.
WORD_SIMILARITY_MIN = 0.5


class SqlTranscriptHistory:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def query(
        self,
        q: RecordQuery,
        *,
        as_of_ms: int | None = None,
    ) -> tuple[tuple[RecordHit, ...], bool, frozenset[int]]:
        """Find matching transcript rows through the given time in the supplied rooms."""
        return await self._query(q, as_of_ms=as_of_ms, limit=max(0, min(q.limit, RECORD_QUERY_MAX)))

    async def context_rows(
        self,
        q: RecordQuery,
        *,
        as_of_ms: int,
        unit: str | None = None,
        wake_rooms: frozenset[str] | None = None,
        direct: bool = False,
    ) -> tuple[tuple[RecordHit, ...], bool, frozenset[int]]:
        """Code-selected context read. Its dynamic limit comes from the rendered
        character budget; model-facing query retains its existing row ceiling.
        A wake read shows only direct rows when `direct`, and only group rows otherwise.
        """
        return await self._query(
            q, as_of_ms=as_of_ms, limit=max(0, q.limit), known_before=as_of_ms, unit=unit,
            wake_rooms=wake_rooms, direct=direct,
        )

    async def direct_rows(
        self, owners: frozenset[str], *, portal: bool, end_ms: int, as_of_ms: int, limit: int,
        kind: TranscriptKind = "all",
    ) -> tuple[tuple[RecordHit, ...], bool, bool]:
        """Direct lines one of `owners` held the address of when written, in their portal room or
        else on their accounts: the newest `limit` of `kind` before `end_ms` as known at
        `as_of_ms`, whether more exist, and whether any such line they wrote has no owner."""
        if not owners or limit <= 0:
            return (), False, False
        lines = RecordQuery((), _EARLIEST_MS, end_ms, limit=limit)
        hits, more, _ = await self._query(
            lines, as_of_ms=as_of_ms, limit=limit, known_before=as_of_ms, owners=owners,
            portal=portal, kind=kind,
        )
        whole = RecordQuery((), _EARLIEST_MS, as_of_ms + 1, limit=1)
        unowned, _, _ = await self._query(
            whole, as_of_ms=as_of_ms, limit=1, known_before=as_of_ms, owners=owners,
            unowned=True, portal=portal,
        )
        return hits, more, bool(unowned)

    async def direct_lines(
        self, owners: frozenset[str], ids: frozenset[int], *, as_of_ms: int,
        portal: bool | None = True,
    ) -> tuple[RecordHit, ...]:
        """Lines among `ids` whose address one of `owners` held, as known at `as_of_ms`: of their
        portal room, or with `portal` None of any, through the same guarded select as
        `direct_rows`."""
        if not owners or not ids:
            return ()
        lines = RecordQuery((), _EARLIEST_MS, as_of_ms + 1, limit=len(ids))
        hits, _, _ = await self._query(
            lines, as_of_ms=as_of_ms, limit=len(ids), known_before=as_of_ms, owners=owners,
            portal=portal, row_ids=ids,
        )
        return hits

    async def direct_line(
        self, owners: frozenset[str], digest: str, *, as_of_ms: int,
    ) -> RecordHit | None:
        """The direct line registered under `digest`, in any room whose address one of `owners`
        held, as known at `as_of_ms`, through the same guarded select as `direct_rows`."""
        if not owners:
            return None
        lines = RecordQuery((), _EARLIEST_MS, as_of_ms + 1, limit=1)
        hits, _, _ = await self._query(
            lines, as_of_ms=as_of_ms, limit=1, known_before=as_of_ms, owners=owners,
            portal=None, digest=digest,
        )
        return hits[0] if hits else None

    async def turn_lines(
        self, owners: frozenset[str], turns: frozenset[int], *, since_ms: int,
    ) -> tuple[RecordHit, ...]:
        """Her lines of portal `turns` said since `since_ms`, by their handle `turn:<id>:<n>`, as
        they are now and through the same guarded select as `direct_rows`."""
        if not owners or not turns:
            return ()
        lines = RecordQuery((), since_ms, _LATEST_MS, limit=_TURN_LINES_MAX)
        hits, more, _ = await self._query(
            lines, as_of_ms=None, limit=_TURN_LINES_MAX, owners=owners, portal=True, turns=turns,
        )
        if more:
            raise RuntimeError("more lines of hers than one read of turns returns")
        return hits

    async def _query(
        self,
        q: RecordQuery,
        *,
        as_of_ms: int | None,
        limit: int,
        known_before: int | None = None,
        unit: str | None = None,
        wake_rooms: frozenset[str] | None = None,
        direct: bool = False,
        owners: frozenset[str] | None = None,
        unowned: bool = False,
        portal: bool | None = False,
        kind: TranscriptKind = "all",
        row_ids: frozenset[int] | None = None,
        turns: frozenset[int] | None = None,
        digest: str | None = None,
    ) -> tuple[tuple[RecordHit, ...], bool, frozenset[int]]:
        if not (q.rooms or owners) or limit == 0 or q.end_ms <= q.start_ms:
            return (), False, frozenset()
        latest = _latest_edit(edits_before=as_of_ms, known_before=known_before)
        if owners:
            in_rooms = _owned_lines(
                latest, owners, unowned=unowned, portal=portal, ids=row_ids, turns=turns,
                digest=digest)
        else:
            in_rooms = sa.or_(*(
                sa.and_(MESSAGES.c.platform == platform, MESSAGES.c.conversation_id == cid)
                for platform, cid in q.rooms
            ))
        if unit is not None:
            in_rooms = sa.and_(in_rooms, MESSAGES.c.unit == unit)
        fields, filters = _wake_projection(latest, wake_rooms, direct=direct)
        stmt = (
            transcript_select(
                edits_before=as_of_ms, known_before=known_before, latest=latest, kind=kind)
            .add_columns(
                MESSAGES.c.platform, MESSAGES.c.conversation_id, MESSAGES.c.graph_id, *fields,
            )
            .where(in_rooms, MESSAGES.c.ts >= q.start_ms, MESSAGES.c.ts < q.end_ms, *filters)
        )
        if as_of_ms is not None:
            stmt = stmt.where(MESSAGES.c.ts < as_of_ms + 1)
        if q.related_persons:
            stmt = stmt.where(
                sa.or_(
                    MESSAGES.c.person_id.in_(q.related_persons),
                    sa.cast(
                        sa.func.coalesce(stmt.selected_columns.mention_persons_json, "[]"), JSONB
                    ).op("?|")(array(q.related_persons, type_=sa.Text)),
                )
            )
        if q.person_id is not None:
            stmt = stmt.where(MESSAGES.c.person_id == q.person_id)
        needle = (q.text or "").strip()
        contains: Any = None
        if needle:
            # Match only visible text at the requested instant because even a hidden-body hit
            # would reveal that deleted words existed.
            edit_seen = [
                MESSAGE_EDIT.c.message_id == MESSAGES.c.id,
                graph_visible(MESSAGE_EDIT, unit=MESSAGES.c.unit),
            ]
            delete_seen = [
                MESSAGE_DELETE.c.message_id == MESSAGES.c.id,
                graph_visible(MESSAGE_DELETE, unit=MESSAGES.c.unit),
            ]
            if as_of_ms is not None:
                edit_seen.append(MESSAGE_EDIT.c.ts <= as_of_ms)
                delete_seen.append(MESSAGE_DELETE.c.ts <= as_of_ms)
            edited = sa.exists().where(*edit_seen)
            newest_edit = (
                sa.select(MESSAGE_EDIT.c.body)
                .where(*edit_seen)
                .order_by(MESSAGE_EDIT.c.id.desc())
                .limit(1)
                .scalar_subquery()
            )
            current = sa.func.coalesce(newest_edit, MESSAGES.c.body)
            deleted = sa.exists().where(*delete_seen)
            # Each half is written against `messages.body` where it can be, so
            # `idx_messages_body_trgm` serves the unedited majority.
            contains = sa.or_(
                sa.and_(MESSAGES.c.body.icontains(needle, autoescape=True), ~edited),
                newest_edit.icontains(needle, autoescape=True),
            )
            # `<%` is pg_trgm's word-similarity operator, true at or above
            # `pg_trgm.word_similarity_threshold` (set below for this
            # transaction): the indexable spelling of `word_similarity(...) >=`.
            near_enough = sa.or_(
                sa.and_(sa.literal(needle).op("<%")(MESSAGES.c.body), ~edited),
                sa.literal(needle).op("<%")(newest_edit),
            )
            similar = sa.func.word_similarity(sa.literal(needle), current)
            stmt = (
                stmt.add_columns(contains.label("contains"))
                .where(sa.or_(contains, near_enough), ~deleted)
                .order_by(contains.desc(), similar.desc(), MESSAGES.c.ts.desc(),
                          MESSAGES.c.id.desc())
            )
        else:
            stmt = stmt.order_by(MESSAGES.c.ts.desc(), MESSAGES.c.id.desc())
        stmt = stmt.limit(limit + 1)
        async with self._engine.begin() as conn:
            await conn.execute(sa.text(
                f"SET LOCAL pg_trgm.word_similarity_threshold = {WORD_SIMILARITY_MIN}"
            ))
            rows = (await conn.execute(stmt)).all()
            more = len(rows) > limit
            rows = rows[:limit]
            ids = [r.id for r in rows]
            reactions = await reaction_states(conn, ids, before_ms=as_of_ms)
            gone = await self._deleted(conn, ids, before_ms=as_of_ms)
        near = frozenset(r.id for r in rows if needle and not r.contains)
        hits = sorted(
            _record_hits(rows, reactions, gone, wake_rooms),
            key=lambda h: (h.row.ts, h.row.id),
        )
        return tuple(hits), more, near

    async def by_refs(
        self, refs: Sequence[tuple[str, int]], rooms: Sequence[tuple[str, str]],
        *, as_of_ms: int | None = None,
    ) -> tuple[RecordRefHit, ...]:
        """Resolve event references within the supplied rooms at the caller's cut.
        Withheld and withdrawn rows have no result.
        """
        if not refs or not rooms:
            return ()
        in_rooms: sa.ColumnElement[bool] = sa.or_(*(
            sa.and_(MESSAGES.c.platform == platform, MESSAGES.c.conversation_id == cid)
            for platform, cid in rooms
        ))
        wanted: dict[str, set[int]] = {t: set() for t in RECORD_REF_TABLES}
        for table, row_id in refs:
            if table in wanted:
                wanted[table].add(row_id)
        async with self._engine.connect() as conn:
            emoji: dict[int, tuple[int, str, bool]] = {}
            if wanted["message_reaction"]:
                for r in (await conn.execute(
                    sa.select(
                        MESSAGE_REACTION.c.id, MESSAGE_REACTION.c.message_id,
                        MESSAGE_REACTION.c.emoji, MESSAGE_REACTION.c.removed,
                    ).where(MESSAGE_REACTION.c.id.in_(wanted["message_reaction"]),
                            graph_visible(MESSAGE_REACTION))
                )).all():
                    emoji[int(r.id)] = (
                        int(r.message_id), str(r.emoji), bool(r.removed)
                    )
            deleted_of: dict[int, int] = {}
            if wanted["message_delete"]:
                for dr in (await conn.execute(
                    sa.select(MESSAGE_DELETE.c.id, MESSAGE_DELETE.c.message_id)
                    .where(MESSAGE_DELETE.c.id.in_(wanted["message_delete"]),
                           graph_visible(MESSAGE_DELETE))
                )).all():
                    deleted_of[int(dr.id)] = int(dr.message_id)
            message_ids = (
                wanted["messages"]
                | {m for m, _, _ in emoji.values()} | set(deleted_of.values())
            )
            if not message_ids:
                return ()
            rows = (await conn.execute(
                transcript_select(edits_before=as_of_ms)
                .add_columns(MESSAGES.c.platform, MESSAGES.c.conversation_id)
                .where(in_rooms, MESSAGES.c.id.in_(message_ids))
            )).all()
            ids = [r.id for r in rows]
            reactions = await reaction_states(conn, ids, before_ms=as_of_ms)
            gone = await self._deleted(conn, ids, before_ms=as_of_ms)
        hits = {
            int(r.id): RecordHit(
                platform=r.platform, conversation_id=r.conversation_id,
                row=with_reactions([transcript_row(r)], reactions)[0],
                reactions=(
                    reactions[r.id].counts if r.id in reactions else ()
                ),
                deleted=r.id in gone,
            )
            for r in rows
        }
        out: list[RecordRefHit] = []
        for mid in sorted(wanted["messages"]):
            if mid in hits:
                out.append(RecordRefHit("messages", mid, hits[mid]))
        for rid, (mid, mark, rem) in sorted(emoji.items()):
            if mid in hits:
                out.append(RecordRefHit(
                    "message_reaction", rid, hits[mid], emoji=mark, removed=rem,
                ))
        for rid, mid in sorted(deleted_of.items()):
            if mid in hits:
                out.append(RecordRefHit("message_delete", rid, hits[mid]))
        return tuple(out)

    async def own_sends(
        self, rooms: Sequence[tuple[str, str]], *, start_ms: int, end_ms: int,
        limit: int, as_of_ms: int | None = None,
    ) -> tuple[RecordHit, ...]:
        """Include only delivered sends within the half-open interval because queued and failed
        messages cannot explain a human response.
        """
        if not rooms or limit <= 0 or end_ms <= start_ms:
            return ()
        in_rooms: sa.ColumnElement[bool] = sa.or_(*(
            sa.and_(MESSAGES.c.platform == platform, MESSAGES.c.conversation_id == cid)
            for platform, cid in rooms
        ))
        stmt = (
            transcript_select(edits_before=as_of_ms)
            .add_columns(MESSAGES.c.platform, MESSAGES.c.conversation_id)
            .where(
                in_rooms, MESSAGES.c.ts >= start_ms, MESSAGES.c.ts < end_ms,
                MESSAGES.c.is_nora == 1, MESSAGES.c.delivery_status == "sent",
            )
            .order_by(MESSAGES.c.ts.desc(), MESSAGES.c.id.desc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
            ids = [r.id for r in rows]
            reactions = await reaction_states(conn, ids, before_ms=as_of_ms)
            gone = await self._deleted(conn, ids, before_ms=as_of_ms)
        return tuple(sorted(
            (
                RecordHit(
                    platform=r.platform, conversation_id=r.conversation_id,
                    row=with_reactions([transcript_row(r)], reactions)[0],
                    reactions=(
                        reactions[r.id].counts if r.id in reactions else ()
                    ),
                    deleted=r.id in gone,
                )
                for r in rows
            ),
            key=lambda h: (h.row.ts, h.row.id),
        ))

    @staticmethod
    async def _deleted(
        conn: Any, ids: list[int], *, before_ms: int | None = None,
    ) -> frozenset[int]:
        if not ids:
            return frozenset()
        rows = await conn.execute(
            sa.select(MESSAGE_DELETE.c.message_id)
            .where(
                MESSAGE_DELETE.c.message_id.in_(ids),
                graph_visible(MESSAGE_DELETE),
                *([] if before_ms is None else [MESSAGE_DELETE.c.ts <= before_ms]),
            )
            .distinct()
        )
        return frozenset(r[0] for r in rows)



def _owned_lines(
    latest: Any, owners: frozenset[str], *, unowned: bool, portal: bool | None,
    ids: frozenset[int] | None = None, turns: frozenset[int] | None = None,
    digest: str | None = None,
) -> sa.ColumnElement[bool]:
    # Live direct lines one of `owners` held the address of; with `unowned`, their own unowned;
    # with `ids`, only those rows; with `turns`, only hers under a handle `turn:<id>:<n>`; with
    # `digest`, only the line registered under it.
    handle = MESSAGES.c.platform_message_id
    owned = (
        sa.and_(MESSAGES.c.direct_owner.is_(None), MESSAGES.c.is_nora == 0,
                MESSAGES.c.person_id.in_(sorted(owners)))
        if unowned else MESSAGES.c.direct_owner.in_(sorted(owners))
    )
    return sa.and_(
        MESSAGES.c.conversation_type == "dm", owned,
        sa.true() if portal is None
        else MESSAGES.c.platform == PORTAL if portal else MESSAGES.c.platform != PORTAL,
        MESSAGES.c.state == "live",
        MESSAGES.c.exposure != "operator",
        sa.or_(latest.c.ts.is_(None), latest.c.exposure != "operator"),
        sa.true() if ids is None else MESSAGES.c.id.in_(sorted(ids)),
        sa.true() if digest is None else MESSAGES.c.graph_id == f"item:{digest}",
        sa.true() if turns is None else sa.and_(
            MESSAGES.c.is_nora == 1, handle.startswith("turn:"),
            sa.func.split_part(handle, ":", 2).in_(sorted(str(turn) for turn in turns))),
    )


def _wake_projection(
    latest: Any, rooms: frozenset[str] | None, *, direct: bool = False,
) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    if rooms is None:
        return (), ()
    return (
        MESSAGES.c.lineage, MESSAGES.c.origin_room, latest.c.lineage.label("edit_lineage"),
    ), (
        MESSAGES.c.conversation_type == ("dm" if direct else "group"),
        MESSAGES.c.origin_room.in_(sorted(rooms)),
        MESSAGES.c.state == "live", MESSAGES.c.exposure != "operator",
        sa.or_(latest.c.ts.is_(None), latest.c.exposure != "operator"),
    )


def _record_hits(
    rows: Sequence[sa.Row[Any]], reactions: Mapping[int, RowReactions],
    gone: frozenset[int], wake_rooms: frozenset[str] | None,
) -> Iterator[RecordHit]:
    for row in rows:
        if wake_rooms is not None:
            lineage = tuple(Lineage.from_json(row.lineage, origin=row.origin_room).union(
                Lineage.from_json(row.edit_lineage, origin=row.origin_room),
            ).entries())
            if any(
                ref not in wake_rooms if (ref := entry.origin) is not None
                else entry.kind == UNRESOLVED for entry in lineage
            ):
                continue
        yield RecordHit(
            platform=row.platform, conversation_id=row.conversation_id,
            row=with_reactions([transcript_row(row)], reactions)[0],
            reactions=reactions[row.id].counts if row.id in reactions else (),
            deleted=row.id in gone, graph_id=row.graph_id,
        )
