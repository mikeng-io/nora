"""`SqlRecordQuery` — the Record read behind `record_query`.

One method: the messages of some rooms in an interval, optionally one
person's, optionally matching some text, each with its newest edit folded in
(`transcript_select`, the one select every transcript read shares), its
reactions and whether it was deleted.

**Which rooms is the caller's decision, made before this runs.** This store
reads exactly the `(platform, conversation_id)` pairs it is handed; the
lineage predicate (`nora.agent.lineage`) chose them for the turn's room. A
store that filtered afterwards would have read another room's words into the
process first.

**Lexical search is pg_trgm**: a message matches when its CURRENT text (its
newest edit, else its body) CONTAINS the words (`ilike`, the note tier's
operator and reason, `nora.infra.sql.notes`), or when pg_trgm's word
similarity finds them inside it at `WORD_SIMILARITY_MIN` or above. The second
half is the word-similarity operator: a CJK run is one token to full-text search, and
plain `similarity` scored the true in-sentence match 0.18, under its own
default. Containment ranks first, then word similarity, then the newest; a
hit that does not contain the words is marked `near`.
`idx_messages_body_trgm` (migration `0073_lineage`) serves both operators on
unedited messages. **A deleted message never matches text, and an earlier
version of an edited one is never searched**: a hit is a claim that the words
are there, and it would make that claim about words their author took back.

`__init__(self, engine)` and nothing else, the house shape for a store.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.record_query import (
    RECORD_QUERY_MAX,
    RECORD_REF_TABLES,
    RecordHit,
    RecordQuery,
    RecordRefHit,
)
from nora.infra.sql.audit import (
    reaction_states,
    transcript_row,
    transcript_select,
    with_reactions,
)
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema import MESSAGE_DELETE, MESSAGE_EDIT, MESSAGE_REACTION, MESSAGES

__all__ = ["WORD_SIMILARITY_MIN", "SqlRecordQuery"]

#: pg_trgm's word similarity at which a message counts as mentioning the
#: words. 0.5 fits the real case, a three-character
#: Cantonese term inside a sentence (`word_similarity('大步行', '我今日去咗大步行')`
#: = 0.5), where pg_trgm's own default (0.6) misses it; an unrelated Chinese
#: string scored 0.
WORD_SIMILARITY_MIN = 0.5


class SqlRecordQuery:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def query(
        self,
        q: RecordQuery,
        *,
        as_of_ms: int | None = None,
    ) -> tuple[tuple[RecordHit, ...], bool, frozenset[int]]:
        """The hits, oldest first; whether more matched than were returned;
        and the ids of hits that only NEAR-match `q.text` (no literal
        containment). No rooms, or a non-positive limit, reads nothing.
        `as_of_ms` folds edits, reactions and deletes at the caller's instant
        and caps the window at it — the same bound `by_refs` carries, for the
        one `record_query` branch a session's bound clock replays."""
        return await self._query(q, as_of_ms=as_of_ms, limit=max(0, min(q.limit, RECORD_QUERY_MAX)))

    async def context_rows(
        self,
        q: RecordQuery,
        *,
        as_of_ms: int,
        unit: str | None = None,
    ) -> tuple[tuple[RecordHit, ...], bool, frozenset[int]]:
        """Code-selected context read. Its dynamic limit comes from the rendered
        character budget; model-facing query retains its existing row ceiling.
        """
        return await self._query(
            q, as_of_ms=as_of_ms, limit=max(0, q.limit), known_before=as_of_ms, unit=unit,
        )

    async def _query(
        self,
        q: RecordQuery,
        *,
        as_of_ms: int | None,
        limit: int,
        known_before: int | None = None,
        unit: str | None = None,
    ) -> tuple[tuple[RecordHit, ...], bool, frozenset[int]]:
        if not q.rooms or limit == 0 or q.end_ms <= q.start_ms:
            return (), False, frozenset()
        in_rooms: sa.ColumnElement[bool] = sa.or_(*(
            sa.and_(MESSAGES.c.platform == platform, MESSAGES.c.conversation_id == cid)
            for platform, cid in q.rooms
        ))
        if unit is not None:
            in_rooms = sa.and_(in_rooms, MESSAGES.c.unit == unit)
        stmt = (
            transcript_select(edits_before=as_of_ms, known_before=known_before)
            .add_columns(MESSAGES.c.platform, MESSAGES.c.conversation_id)
            .where(in_rooms, MESSAGES.c.ts >= q.start_ms, MESSAGES.c.ts < q.end_ms)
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
            # WHAT IS SAID NOW (or as of `as_of_ms`), and only by a message
            # still standing. A text
            # match is a claim about the words: matched against an earlier
            # version of an edited message, or against a deleted one, a hit
            # would prove the words were there even with the body withheld.
            # So the current text is the newest
            # edit's, or the body when there is none, and a deleted message
            # never matches.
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
        )
        return tuple(hits), more, near

    async def by_refs(
        self, refs: Sequence[tuple[str, int]], rooms: Sequence[tuple[str, str]],
        *, as_of_ms: int | None = None,
    ) -> tuple[RecordRefHit, ...]:
        """The messages the `(table, row id)` refs of message stimuli name
        (`messages`, `message_reaction`, `message_delete`), read for the
        Cognition session's grounding.

        Not `record_query`: no interval, no search, and NOT behind
        `[record_query] enabled`, which decides whether a MODEL is offered a
        tool, not whether code may read the rows that raised its own stimuli.
        The caller's rooms are the whole boundary, as for `query` (a row of a
        room not listed is never selected), and the withdrawal cascade's hidden
        rows are excluded by the same `transcript_select` every read shares. A
        ref that names nothing readable (hidden, another room, gone) simply has
        no hit; the caller counts it, it never guesses one.

        `as_of_ms` reads the rows as they stood at that instant — WITH the
        historical session's evidence time: the newest edit no later than T,
        platform deletes recorded later than T not yet applied, reactions
        later than T absent. `hidden` is a CURRENT withdrawal, never an
        event-time fold: a hidden row stays out at every instant (see
        `transcript_select`). None (every live caller) is the current
        state."""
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
        """Nora's OWN delivered sends in these rooms over `[start_ms, end_ms)`,
        oldest first, at most the `limit` newest (D1, DEC-245): what a session's
        agenda shows beside the messages that raised it, so it can tell what
        they are answering. Only rows `messages` marks hers and `sent` (a queued
        or failed send never reached the room); the same select as every
        transcript read, so a hidden row is absent and an unsent one is marked
        deleted. The caller's rooms are the whole boundary, as for `query`.
        `as_of_ms` carries `by_refs`'s same bound into the edit/delete/
        reaction/hidden folds; `end_ms` (the caller's session instant) still
        bounds the window itself."""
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
