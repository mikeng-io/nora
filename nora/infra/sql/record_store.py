"""Persist the record of messages and read visible transcript windows. Keep pruning outside the
per-message path because scanning a conversation on every insert scales with its history.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.bounds import cut, over_fetch
from nora.domain.changes import ChangeKind
from nora.domain.media import TRANSCRIPT_MARKER_PATTERN, TranscriptKind
from nora.domain.models import (
    DeliveryStatus,
    EditedMessage,
    EditTarget,
    NormalizedMessage,
    ReactionRow,
    RowReactions,
    TranscriptRow,
    UnattributedRow,
    parse_mentions_json,
    parse_tags_everyone,
    recorded_edit_raw_json,
)
from nora.domain.observation_fold import StoredObservation, fold_target_reactions, to_row_reactions
from nora.domain.observations import SourceScope
from nora.domain.ports import RoomActivity
from nora.infra.sql.attachment_notices import tell_files
from nora.infra.sql.graph_exchanges import SqlExchanges
from nora.infra.sql.graph_revocations import graph_visible, visible_media, visible_message_parent
from nora.infra.sql.item_registration import (
    SqlItemRegistration,
    epoch_ms,
    message_graph_cues,
    of_units_on,
    touch_planes,
)
from nora.infra.sql.item_retention import EvidenceRevoked, hide_message_in, prune_sources
from nora.infra.sql.media_items import write_media_items
from nora.infra.sql.migrations_runner import head_revision
from nora.infra.sql.record_insert import (
    DirectOwnerResolver,
    MentionResolver,
    direct_line_owner,
    edit_mentions_json,
    publish_portal_line,
    record_insert_values,
    resolve_live_mentions,
)
from nora.infra.sql.schema import (
    MESSAGE_DELETE,
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
    PLATFORM_OBJECT_STATE,
    PLATFORM_OBSERVATION,
    TAG_TRACE,
)
from nora.infra.sql.transcript_rows import (
    _stored_from_json as _stored_from_json,
)
from nora.infra.sql.transcript_rows import (
    transcript_row as transcript_row,
)
from nora.infra.sql.transcript_rows import (
    with_reactions as with_reactions,
)

DEFAULT_MAX_PER_CONVERSATION = 500


def _received_by(stamp: Any, ms: int) -> Any:
    """Include all of millisecond `ms`: the stamp has microseconds, the caller's clock does not."""
    return sa.cast(stamp, sa.DateTime(timezone=True)) < epoch_ms(ms + 1)


def _latest_edit(*, edits_before: int | None = None, known_before: int | None = None) -> Any:
    """Bound edits by snapshot time because later edits cannot affect earlier reads."""
    stmt = sa.select(
        MESSAGE_EDIT.c.ts, MESSAGE_EDIT.c.body, MESSAGE_EDIT.c.raw_json,
        MESSAGE_EDIT.c.mentions_json, MESSAGE_EDIT.c.mention_persons_json,
        MESSAGE_EDIT.c.lineage, MESSAGE_EDIT.c.exposure,
    ).where(
        MESSAGE_EDIT.c.message_id == MESSAGES.c.id,
        graph_visible(MESSAGE_EDIT, unit=MESSAGES.c.unit),
    )
    if edits_before is not None:
        stmt = stmt.where(MESSAGE_EDIT.c.ts <= edits_before)
    if known_before is not None:
        stmt = stmt.where(_received_by(MESSAGE_EDIT.c.recorded_at, known_before))
    # Prefer arrival order because a skewed source timestamp can place an accepted edit before
    # the version it replaced.
    return stmt.order_by(MESSAGE_EDIT.c.id.desc()).limit(1).lateral("latest_edit")


def turn_id_for_message(messages: Any = MESSAGES) -> Any:
    """Resolve a sent row through the indexed ids its trace actually recorded."""
    return (
        sa.select(TAG_TRACE.c.turn_id)
        .where(
            messages.c.is_nora == 1,
            TAG_TRACE.c.sent_message_ids.op("@>")(sa.func.jsonb_build_array(messages.c.id)),
            TAG_TRACE.c.conversation_id == messages.c.conversation_id,
            TAG_TRACE.c.platform == messages.c.platform,
        )
        .order_by(TAG_TRACE.c.turn_id.desc()).limit(1).correlate(messages).scalar_subquery()
    )


def visible_at(known_before: int | None) -> Any:
    """Rows neither hidden nor revoked and, with a cutoff in ms, received by it."""
    visible = sa.and_(MESSAGES.c.hidden_at.is_(None), graph_visible(MESSAGES))
    if known_before is None:
        return visible
    return sa.and_(visible, _received_by(MESSAGES.c.created_at, known_before))


def transcript_select(
    *, edits_before: int | None = None, known_before: int | None = None,
    kind: TranscriptKind = "all", latest: Any = None,
) -> Any:
    """Select visible transcript rows with the latest edit at the requested instant.

    Withdrawal is current even for historical production reads. A sandbox
    snapshot carries its own historical row image and uses this same select."""
    if latest is None:
        latest = _latest_edit(edits_before=edits_before, known_before=known_before)
    turn_id = turn_id_for_message()
    hidden = visible_at(known_before)
    stmt = (
        sa.select(
            MESSAGES.c.id, MESSAGES.c.sender_id, MESSAGES.c.sender_name,
            MESSAGES.c.ts, MESSAGES.c.body, MESSAGES.c.is_nora,
            MESSAGES.c.delivery_status, MESSAGES.c.raw_json,
            MESSAGES.c.quoted_ts, MESSAGES.c.media_json, MESSAGES.c.person_id,
            MESSAGES.c.external_files_json, MESSAGES.c.unit,
            turn_id.label("turn_id"),
            latest.c.ts.label("edit_ts"), latest.c.body.label("edit_body"),
            latest.c.raw_json.label("edit_raw_json"),
            sa.func.coalesce(latest.c.mention_persons_json, MESSAGES.c.mention_persons_json)
            .label("mention_persons_json"),
        )
        .select_from(MESSAGES.outerjoin(latest, sa.true()))
        .where(hidden)
    )

    if kind == "text":
        body = sa.case((latest.c.ts.is_not(None), latest.c.body), else_=MESSAGES.c.body)
        text = sa.func.regexp_replace(
            sa.func.coalesce(body, ""), TRANSCRIPT_MARKER_PATTERN, "", "g",
        )
        return stmt.where(text.op("~")(r"[^[:space:]]"))
    if kind == "all":
        return stmt
    attachments = sa.func.jsonb_array_elements(sa.cast(MESSAGES.c.media_json, pg.JSONB))
    blob = attachments.column_valued("attachment")
    held = sa.select(1).where(
        sa.func.jsonb_typeof(blob.op("->")("sha256")) == "string",
        visible_media(blob.op("->>")("sha256"), unit=MESSAGES.c.unit),
    )
    if kind != "media":
        essence = sa.func.split_part(blob.op("->>")("media_type"), ";", 1)
        mime = sa.func.lower(sa.func.btrim(essence))
        held = held.where(mime.op("~")(f"^{kind}/[^/]+$"))
    return stmt.where(held.exists())


#: Cap standing actor and emoji tuples rather than transition history. Mark incomplete targets
#: so clipped counts cannot appear exact.
REACTION_STATES_MAX = 512


async def reaction_states(
    conn: Any, message_ids: Sequence[int], *, before_ms: int | None = None,
) -> dict[int, RowReactions]:
    """Fold both reaction sources across the entire message window in one statement so all
    targets share a database snapshot. Order the merge by the database's commit stamps, never
    a source clock.
    """
    if not message_ids:
        return {}
    obs = PLATFORM_OBSERVATION
    in_targets = sa.and_(MESSAGE_REACTION.c.message_id.in_(message_ids),
                         graph_visible(MESSAGE_REACTION))
    in_obs = sa.and_(obs.c.source_kind == "reaction", obs.c.target_message_id.in_(message_ids),
                     graph_visible(obs))
    if before_ms is not None:  # Sent by then, and also received by then.
        in_targets &= sa.and_(MESSAGE_REACTION.c.ts <= before_ms,
                              _received_by(MESSAGE_REACTION.c.created_at, before_ms))
        in_obs &= sa.func.greatest(obs.c.occurred_ms, obs.c.received_ms) <= before_ms
    meta = (
        sa.select(
            MESSAGE_REACTION.c.message_id,
            sa.func.count().label("recorded"),
            sa.func.max(MESSAGE_REACTION.c.ts).label("observed_at"),
        ).where(in_targets).group_by(MESSAGE_REACTION.c.message_id)
    ).cte("reaction_meta")
    latest = (
        sa.select(
            MESSAGE_REACTION.c.message_id, MESSAGE_REACTION.c.id,
            MESSAGE_REACTION.c.sender_id, MESSAGE_REACTION.c.emoji,
            MESSAGE_REACTION.c.removed, MESSAGE_REACTION.c.ts,
            sa.cast(
                sa.extract(
                    "epoch",
                    sa.cast(MESSAGE_REACTION.c.created_at,
                            sa.DateTime(timezone=True))) * 1_000_000,
                sa.BigInteger,
            ).label("at"),
        )
        .where(in_targets)
        .distinct(
            MESSAGE_REACTION.c.message_id, MESSAGE_REACTION.c.sender_id,
            MESSAGE_REACTION.c.emoji,
        )
        .order_by(
            MESSAGE_REACTION.c.message_id, MESSAGE_REACTION.c.sender_id,
            MESSAGE_REACTION.c.emoji, MESSAGE_REACTION.c.id.desc(),
        )
        .cte("latest_reactions")
    )
    # Each target's standing-tuple count, the yardstick the cap below is
    # measured against: a target short of it would fold a truncated set.
    expected = (
        sa.select(latest.c.message_id, sa.func.count().label("expected"))
        .group_by(latest.c.message_id)
    ).cte("reaction_expected")
    bounded = (
        sa.select(latest)
        .order_by(latest.c.message_id, latest.c.sender_id, latest.c.emoji)
        .limit(REACTION_STATES_MAX)
    ).cte("bounded_reactions")
    # The typed side: per-target totals for coverage, the bounded rows for
    # the fold — the same cap, the same "reduce where the rows are" rule.
    obs_meta = (
        sa.select(
            obs.c.target_message_id.label("mid"),
            sa.func.count().label("recorded"),
            sa.func.max(
                sa.func.coalesce(obs.c.occurred_ms, obs.c.received_ms)
            ).label("observed_at"),
        ).where(in_obs).group_by(obs.c.target_message_id)
    ).cte("obs_meta")
    obs_ranked = (
        sa.select(
            obs,
            sa.func.row_number().over(
                partition_by=obs.c.target_message_id,
                order_by=obs.c.id).label("rn"),
        ).where(in_obs)
    ).cte("obs_ranked")
    obs_bounded = (
        sa.select(obs_ranked).where(obs_ranked.c.rn <= REACTION_STATES_MAX)
    ).cte("obs_bounded")
    null_int = sa.cast(sa.null(), sa.BigInteger)
    null_text = sa.cast(sa.null(), sa.Text)
    null_json = sa.cast(sa.null(), pg.JSONB)
    union = sa.union_all(
        # Per-target union meta: real totals, never the capped window's.
        sa.select(
            sa.literal("m").label("tag"),
            sa.func.coalesce(meta.c.message_id, obs_meta.c.mid).label("mid"),
            (sa.func.coalesce(meta.c.recorded, 0)
             + sa.func.coalesce(obs_meta.c.recorded, 0)).label("a"),
            sa.func.greatest(
                sa.func.coalesce(meta.c.observed_at, 0),
                sa.func.coalesce(obs_meta.c.observed_at, 0)).label("b"),
            sa.func.coalesce(expected.c.expected, 0).label("c"),
            sa.func.coalesce(obs_meta.c.recorded, 0).label("d"),
            null_text.label("e"), null_text.label("f"), null_json.label("j"),
        ).select_from(
            meta.outerjoin(
                expected, meta.c.message_id == expected.c.message_id)
            .outerjoin(
                obs_meta, meta.c.message_id == obs_meta.c.mid, full=True)
        ),
        # Bounded latest-per-key legacy tuples, each carrying its commit clock for the merge.
        sa.select(
            sa.literal("s"), bounded.c.message_id,
            bounded.c.id, bounded.c.ts, bounded.c.at,
            bounded.c.removed, bounded.c.sender_id, bounded.c.emoji, null_json,
        ),
        # Bounded typed rows as JSON — the whole row the fold needs.
        sa.select(
            sa.literal("t"), obs_bounded.c.target_message_id,
            obs_bounded.c.id,
            sa.cast(
                sa.extract("epoch", obs_bounded.c.recorded_at) * 1_000_000,
                sa.BigInteger),
            null_int, null_int, null_text, null_text,
            sa.type_coerce(sa.func.to_jsonb(obs_bounded.table_valued()), pg.JSONB)),
    )
    rows = (await conn.execute(union)).all()
    meta_by: dict[int, tuple[int, int, int, int]] = {}
    standing: dict[int, list[ReactionRow]] = {}
    typed: dict[int, list[StoredObservation]] = {}
    skipped: dict[int, int] = {}
    for r in rows:
        mid = int(r.mid)
        if r.tag == "m":
            meta_by[mid] = (int(r.a), int(r.b), int(r.c), int(r.d))
        elif r.tag == "s":
            standing.setdefault(mid, []).append(ReactionRow(
                id=int(r.a), message_id=mid, sender_id=str(r.e),
                emoji=str(r.f), removed=bool(r.d), ts=int(r.b),
                created_at=int(r.c)))
        elif r.j is not None:
            stored = _stored_from_json(r.j if isinstance(r.j, dict) else json.loads(r.j))
            if stored is None:
                skipped[mid] = skipped.get(mid, 0) + 1
            else:
                typed.setdefault(mid, []).append(dataclasses.replace(stored, recorded_at=int(r.b)))
    out: dict[int, RowReactions] = {}
    for mid, (recorded, observed, expected_n, typed_total) in meta_by.items():
        partial = (
            len(standing.get(mid, ())) < expected_n
            or len(typed.get(mid, ())) < typed_total
            or skipped.get(mid, 0) > 0
        )
        tr = fold_target_reactions(
            standing.get(mid, ()), typed.get(mid, ()),
            recorded=recorded, observed_at=observed or None,
            partial=partial)
        if tr is not None:
            out[mid] = to_row_reactions(tr)
    return out


class SqlRecordStore:
    """Satisfies `nora.domain.ports.RecordStore`."""

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        max_per_conversation: int | None = DEFAULT_MAX_PER_CONVERSATION,
        horizons: Mapping[str, int] | None = None,
        metrics: Any = None,
        mention_persons: MentionResolver | None = None,
        direct_owner: DirectOwnerResolver | None = None,
        registration: SqlItemRegistration | None = None,
        delivery_acts: Any = None,
        self_ids: Callable[[str], frozenset[str]] = lambda _: frozenset(),
        on_evidence_revoked: EvidenceRevoked | None = None, device_notices: bool = False,
    ) -> None:
        self._engine = engine
        self._max_per_conversation = max_per_conversation
        self._horizons = {k: v for k, v in (horizons or {}).items() if k != "fetched_pages"}
        self._metrics = metrics
        self._mention_persons = mention_persons
        self._direct_owner = direct_owner
        self._registration = registration
        self._exchanges = SqlExchanges() if registration is not None else None
        self.delivery_acts = delivery_acts
        self._self_ids = self_ids
        self._on_evidence_revoked = on_evidence_revoked
        self._device_notices = device_notices

    async def append(
        self,
        *,
        message: NormalizedMessage,
        is_nora: bool = False,
        delivery_status: DeliveryStatus = DeliveryStatus.PENDING,
        person_id: str | None = None,
        tx_hook: Any = None,
        owner_required: bool = False, stimulate: bool = True,
    ) -> int:
        registration = self._registration
        # A line of hers on its way now, or said in a portal room, where nothing is sent.
        saying = is_nora and (delivery_status == DeliveryStatus.PENDING or owner_required)
        if (saying and registration is not None
                and (at := registration.semantic_now()) is not None):
            message = dataclasses.replace(message, timestamp=int(at.timestamp() * 1000))
        unit = registration.scope.message_unit(message) if registration is not None else None
        author = person_id
        if registration is not None and unit is not None and author is None and not is_nora:
            author = await registration.scope.person_id(message.platform, message.sender_id)
        mentions = await resolve_live_mentions(message, self._mention_persons)
        owner = await direct_line_owner(
            message, person_id, is_nora, self._direct_owner, self._metrics, owner_required)
        stmt = sa.insert(MESSAGES).values(**record_insert_values(
            message, is_nora, delivery_status, person_id, mentions, owner,
        )).returning(MESSAGES.c.id)
        async with self._engine.begin() as conn:
            if unit is not None and self._exchanges is not None:
                await self._exchanges.lock(conn, (unit, message.platform, message.conversation_id))
            if registration is not None:
                stmt = stmt.values(**await registration.planes(
                    conn, MESSAGES, platform=message.platform,
                    unit=unit, room=message.conversation_id,
                    occurred_at=epoch_ms(message.timestamp), identities=(author,), own=is_nora,
                    mentioned_people=tuple(json.loads(mentions or "[]")),
                    cues=() if is_nora else await message_graph_cues(
                        conn, message, self._self_ids(message.platform)),
                    linked=owner_required and not is_nora,
                    stimulate=stimulate and not message.by_bot))
            row_id = int((await conn.execute(stmt)).scalar_one())
            tells = is_nora and self._device_notices
            await publish_portal_line(conn, message, owner, nora_line=row_id if tells else None)
            if message.media_blobs or message.raw.get("files"):
                await tell_files(conn, ChangeKind.CONTENT_CHANGED, MESSAGES.c.id == row_id)
            if unit is not None and self._exchanges is not None:
                await write_media_items(conn, row_id, message.media_blobs)
                await self._exchanges.refresh_message(conn, row_id)
            # Commit the source mapping and projection with the message.
            if tx_hook is not None:
                await tx_hook(conn, row_id)
        return row_id

    async def recent(
        self, *, conversation_id: str, limit: int, as_of_ms: int | None = None,
        kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        """Newest matching rows, oldest first, projected at `as_of_ms`."""
        return await self._newest(conversation_id=conversation_id, limit=limit,
                                  as_of_ms=as_of_ms, kind=kind)

    async def media_rows(
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        """Bound both posts and edits by the caller's instant so historical media reads cannot
        see future changes."""
        if limit <= 0:
            return []
        where = [
            MESSAGES.c.platform == platform, MESSAGES.c.conversation_id == conversation_id,
            MESSAGES.c.ts >= since_ts, MESSAGES.c.is_nora == 0,
            # NULL, never [], means Nora holds nothing for this row.
            MESSAGES.c.media_json.is_not(None),
        ]
        if as_of_ms is not None:
            where.append(MESSAGES.c.ts < as_of_ms + 1)
        stmt = (
            transcript_select(edits_before=as_of_ms, known_before=as_of_ms)
            .where(*where)
            .order_by(MESSAGES.c.ts.desc(), MESSAGES.c.id.desc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
            states = await reaction_states(conn, [r.id for r in rows], before_ms=as_of_ms)
        return with_reactions([self._row(r) for r in rows], states)

    async def external_file_rows(
        self, *, platform: str, conversation_id: str, since_ts: int, limit: int,
        as_of_ms: int | None = None,
    ) -> list[TranscriptRow]:
        """See `nora.domain.ports.RecordStore.external_file_rows`. The
        `media_rows` query with the other column; raises on a database error."""
        if limit <= 0:
            return []
        where = [
            MESSAGES.c.platform == platform, MESSAGES.c.conversation_id == conversation_id,
            MESSAGES.c.ts >= since_ts, MESSAGES.c.is_nora == 0,
            MESSAGES.c.external_files_json.is_not(None),
        ]
        if as_of_ms is not None:
            where.append(MESSAGES.c.ts < as_of_ms + 1)
        stmt = (
            transcript_select(edits_before=as_of_ms, known_before=as_of_ms)
            .where(*where)
            .order_by(MESSAGES.c.ts.desc(), MESSAGES.c.id.desc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
            states = await reaction_states(conn, [r.id for r in rows], before_ms=as_of_ms)
        return with_reactions([self._row(r) for r in rows], states)

    async def by_ids(
        self, *, platform: str, conversation_id: str, ids: Sequence[int],
        as_of_ms: int | None = None,
    ) -> tuple[dict[int, TranscriptRow], frozenset[int]]:
        """Apply the same visibility, edit and reaction rules as recent reads when selecting
        specific message ids.
        """
        wanted = {int(i) for i in ids}
        if not wanted:
            return {}, frozenset()
        stmt = (
            transcript_select(edits_before=as_of_ms, known_before=as_of_ms)
            .where(
                MESSAGES.c.platform == platform,
                MESSAGES.c.conversation_id == conversation_id,
                MESSAGES.c.id.in_(wanted),
            )
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
            states = await reaction_states(conn, [r.id for r in rows], before_ms=as_of_ms)
            gone = frozenset(
                r[0] for r in (
                    await conn.execute(
                        sa.select(MESSAGE_DELETE.c.message_id)
                        .where(
                            MESSAGE_DELETE.c.message_id.in_([r.id for r in rows]),
                            graph_visible(MESSAGE_DELETE),
                            *([] if as_of_ms is None
                              else [MESSAGE_DELETE.c.ts <= as_of_ms]),
                        )
                        .distinct())).all())
        found = with_reactions([self._row(r) for r in rows], states)
        return {r.id: r for r in found}, gone

    async def recent_before(
        self, *, conversation_id: str, before_ts: int, limit: int,
        as_of_ms: int | None = None, kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        """See `nora.domain.ports.RecordStore.recent_before`."""
        return await self._newest(conversation_id=conversation_id, limit=limit,
                                  before_ts=before_ts, as_of_ms=as_of_ms, kind=kind)

    async def _newest(
        self, *, conversation_id: str, limit: int, before_ts: int | None = None,
        as_of_ms: int | None = None, kind: TranscriptKind = "all",
    ) -> list[TranscriptRow]:
        """Share over-fetch, tie-breaking and edit bounds across recent windows."""
        if limit <= 0:
            return []
        where = [MESSAGES.c.conversation_id == conversation_id]
        if before_ts is not None:
            where.append(MESSAGES.c.ts < before_ts)
        if as_of_ms is not None:
            where.append(MESSAGES.c.ts < as_of_ms + 1)
        stmt = (
            transcript_select(edits_before=as_of_ms, known_before=as_of_ms, kind=kind)
            .where(*where)
            .order_by(MESSAGES.c.ts.desc(), MESSAGES.c.id.desc())
            # Fetch one extra row because a full transcript window alone cannot prove clipping.
            .limit(over_fetch(limit))
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
            # Cut before reversing because the query returns newest first and reversing first
            # would discard recent rows.
            kept = cut(rows, limit=limit, site="audit.recent", metrics=self._metrics)
            states = await reaction_states(conn, [r.id for r in kept], before_ms=as_of_ms)
        return with_reactions([self._row(r) for r in reversed(kept)], states)

    async def depth_to(self, *, conversation_id: str, ts: int,
                       as_of_ms: int | None = None) -> int | None:
        """Count through the lowest id at a tied timestamp because quote lookup selects that
        row. Require an exact timestamp hit or the depth would point to an unrelated message."""
        stmt = sa.select(sa.func.count().label("depth"),
                         sa.func.count().filter(MESSAGES.c.ts == ts).label("matches")).where(
            MESSAGES.c.conversation_id == conversation_id, MESSAGES.c.ts >= ts,
            visible_at(as_of_ms), sa.true() if as_of_ms is None else MESSAGES.c.ts < as_of_ms + 1)
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).one()
        return int(row.depth) if row.matches else None

    async def since(
        self, *, conversation_id: str, after_id: int, limit: int
    ) -> list[TranscriptRow]:
        """Filter out Nora's rows before limiting so the ascending cursor page counts only human
        messages.
        """
        if limit <= 0:
            return []
        stmt = (
            transcript_select()
            .where(
                MESSAGES.c.conversation_id == conversation_id,
                MESSAGES.c.id > after_id,
                MESSAGES.c.is_nora == 0,
            )
            .order_by(MESSAGES.c.id.asc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
            states = await reaction_states(conn, [r.id for r in rows])
        return with_reactions([self._row(r) for r in rows], states)

    async def since_including_nora(
        self, *, conversation_id: str, after_id: int, limit: int
    ) -> list[TranscriptRow]:
        """Include Nora's rows for position folds because her own replies change her position.
        Keep the human-only cursor separate.
        """
        if limit <= 0:
            return []
        stmt = (
            transcript_select()
            .where(
                MESSAGES.c.conversation_id == conversation_id,
                MESSAGES.c.id > after_id,
            )
            .order_by(MESSAGES.c.id.asc())
            .limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
            states = await reaction_states(conn, [r.id for r in rows])
        return with_reactions([self._row(r) for r in rows], states)

    @staticmethod
    def _row(r: Any) -> TranscriptRow:
        return transcript_row(r)

    async def find_edited(
        self, *, conversation_id: str, target: EditTarget, sender_id: str,
    ) -> EditedMessage | None:
        """Preserve hidden target identity for deletion and authorship checks. Prefer the
        earliest message when a platform reuses handles.
        """
        prefer: Any = sa.literal(0)
        if target.message_id:
            match = sa.or_(
                MESSAGES.c.platform_message_id == target.message_id,
                # `@>` needs a jsonb operand: `jsonb_build_array` binds
                # '["id"]', a bare string would not parse as jsonb at all.
                MESSAGES.c.platform_message_ids_json.contains(
                    sa.func.jsonb_build_array(target.message_id)))
        elif target.sent_ts is not None and sender_id:
            # Match edit timestamps as well as the original because later edits can target the
            # version the sender saw.
            edited_at_that_ts = sa.exists().where(
                MESSAGE_EDIT.c.message_id == MESSAGES.c.id,
                MESSAGE_EDIT.c.ts == target.sent_ts,
            )
            # Prefer matching authors without requiring identical ids because Signal can
            # represent the same sender differently. The caller resolves authorship.
            match = sa.or_(MESSAGES.c.ts == target.sent_ts, edited_at_that_ts)
            prefer = sa.case((MESSAGES.c.sender_id == sender_id, 0), else_=1)
        else:
            return None
        latest = _latest_edit()
        visible = (MESSAGES.c.hidden_at.is_(None) & graph_visible(MESSAGES))
        quoted = MESSAGES.alias("quoted")
        replies_to_nora = sa.exists().where(
            quoted.c.conversation_id == MESSAGES.c.conversation_id,
            quoted.c.ts == MESSAGES.c.quoted_ts,
            quoted.c.is_nora == 1, graph_visible(quoted),
        )
        stmt = (
            sa.select(
                MESSAGES.c.id, MESSAGES.c.ts, MESSAGES.c.sender_id,
                MESSAGES.c.person_id, MESSAGES.c.is_nora, MESSAGES.c.platform_message_id,
                sa.case((visible, MESSAGES.c.body)).label("body"),
                sa.case((visible, MESSAGES.c.mentions_json)).label("mentions_json"),
                sa.case((visible, MESSAGES.c.raw_json)).label("raw_json"),
                sa.case((visible, MESSAGES.c.media_json)).label("media_json"),
                (~visible).label("hidden"),
                sa.case((visible, latest.c.ts)).label("edit_ts"),
                sa.case((visible, latest.c.body)).label("edit_body"),
                sa.case((visible, latest.c.mentions_json)).label("edit_mentions_json"),
                sa.case((visible, latest.c.raw_json)).label("edit_raw_json"),
                (visible & replies_to_nora).label("replies_to_nora"),
                sa.select(sa.func.array_agg(MESSAGE_EDIT.c.ts))
                .where(MESSAGE_EDIT.c.message_id == MESSAGES.c.id)
                .scalar_subquery().label("edit_timestamps"),
            )
            .select_from(MESSAGES.outerjoin(latest, sa.true()))
            .where(MESSAGES.c.conversation_id == conversation_id, match)
            .order_by(prefer, MESSAGES.c.id.asc())
            .limit(1)
        )
        async with self._engine.connect() as conn:
            r = (await conn.execute(stmt)).first()
        if r is None:
            return None
        edited = r.edit_ts is not None
        return EditedMessage(
            id=r.id, ts=r.ts, sender_id=r.sender_id, person_id=r.person_id,
            is_nora=bool(r.is_nora),
            body=r.edit_body if edited else r.body,
            mentions=parse_mentions_json(
                r.edit_mentions_json if edited else r.mentions_json
            ),
            first_body=r.body,
            platform_message_id=r.platform_message_id or "",
            replies_to_nora=bool(r.replies_to_nora),
            edited_ts=r.edit_ts,
            tags_everyone=parse_tags_everyone(r.edit_raw_json if edited else r.raw_json),
            media_json=r.media_json,
            edit_timestamps=frozenset(int(t) for t in (r.edit_timestamps or ())),
            hidden=bool(r.hidden),
        )

    async def quoted_ts_of(self, *, conversation_id: str, ts: int) -> int:
        exact = sa.select(MESSAGES.c.ts).where(
            MESSAGES.c.conversation_id == conversation_id, MESSAGES.c.ts == ts,
        ).limit(1)
        via_edit = (
            sa.select(sa.case((visible_message_parent() & graph_visible(MESSAGE_EDIT),
                               MESSAGES.c.ts)).label("ts"))
            .select_from(MESSAGES.join(MESSAGE_EDIT, MESSAGE_EDIT.c.message_id == MESSAGES.c.id))
            .where(MESSAGES.c.conversation_id == conversation_id, MESSAGE_EDIT.c.ts == ts)
            .order_by(MESSAGES.c.id.asc())
            .limit(1)
        )
        async with self._engine.connect() as conn:
            if (await conn.execute(exact)).first() is not None:
                return ts
            row = (await conn.execute(via_edit)).first()
        return int(row.ts) if row is not None and row.ts is not None else ts

    async def append_edit(
        self, *, message_id: int, message: NormalizedMessage, tx_hook: Any = None,
    ) -> None:
        """See `nora.domain.ports.RecordStore.append_edit`. One INSERT; the
        edited row is never touched."""
        raw_mentions = edit_mentions_json(message)
        mentions = (
            await resolve_live_mentions(message, self._mention_persons)
            if raw_mentions is not None else None
        )
        stmt = sa.insert(MESSAGE_EDIT).values(
            message_id=message_id,
            ts=message.timestamp,
            body=message.body,
            raw_json=recorded_edit_raw_json(message),
            mentions_json=raw_mentions,
            mention_persons_json=mentions,
        )
        async with self._engine.begin() as conn:
            from nora.infra.sql.observations import relink_arriving_targets

            if self._exchanges is not None:
                await self._exchanges.lock_message(conn, message_id)  # Before the unit's row.
            original = (await conn.execute(sa.select(
                MESSAGES.c.platform, MESSAGES.c.conversation_id, MESSAGES.c.sender_id,
                MESSAGES.c.person_id, MESSAGES.c.is_nora,
            ).where(MESSAGES.c.id == message_id))).one()
            registration = self._registration
            if registration is not None:
                stmt = stmt.values(**await registration.planes(
                    conn, MESSAGE_EDIT, platform=message.platform,
                    unit=registration.scope.message_unit(message),
                    room=original.conversation_id, occurred_at=epoch_ms(message.timestamp),
                    identities=(original.person_id,), own=bool(original.is_nora) or message.by_bot,
                    mentioned_people=tuple(json.loads(mentions or "[]")),
                    cues=() if original.is_nora else await message_graph_cues(
                        conn, message, self._self_ids(message.platform)),
                ))
            await conn.execute(stmt)
            await tell_files(conn, ChangeKind.ACCESS_CHANGED, MESSAGES.c.id == message_id)
            if self._exchanges is not None:
                await self._exchanges.refresh_message(conn, message_id)
            await relink_arriving_targets(
                conn, scope=SourceScope(
                    platform=original.platform, account_key="",
                    conversation_id=original.conversation_id),
                platform_message_id=None, sent_ts=message.timestamp,
                sender_id=original.sender_id)
            if tx_hook is not None:
                await tx_hook(conn, message_id)

    async def append_reaction(
        self, *, message_id: int, message: NormalizedMessage, person_id: str | None,
    ) -> int:
        """Record the delta and refresh existing reaction-head discovery."""
        touch = message.touch
        stmt = sa.insert(MESSAGE_REACTION).values(
            message_id=message_id,
            sender_id=message.sender_id,
            person_id=person_id,
            emoji=touch.emoji if touch is not None else "",
            removed=int(touch.removed) if touch is not None else 0,
            ts=message.timestamp,
            raw_json=json.dumps(message.raw),
            created_at=sa.func.clock_timestamp(),
        ).returning(MESSAGE_REACTION.c.id)
        async with self._engine.begin() as conn:
            stmt = stmt.values(**await touch_planes(
                self._registration, conn, MESSAGE_REACTION, message_id, message, person_id,
                own=message.sender_id in self._self_ids(message.platform),
            ))
            result = await conn.execute(stmt)
            row_id = int(result.scalar_one())
            target_link = sa.exists().where(
                PLATFORM_OBSERVATION.c.source_kind == "reaction",
                PLATFORM_OBSERVATION.c.target_message_id == message_id,
                PLATFORM_OBSERVATION.c.unit.is_not_distinct_from(PLATFORM_OBJECT_STATE.c.unit),
                *(PLATFORM_OBSERVATION.c[name] == PLATFORM_OBJECT_STATE.c[name]
                  for name in ("platform", "account_key", "conversation_id",
                               "thread", "object_ref")))
            at = sa.func.statement_timestamp()
            await conn.execute(sa.update(PLATFORM_OBJECT_STATE).where(
                PLATFORM_OBJECT_STATE.c.source_kind == "reaction",
                PLATFORM_OBJECT_STATE.c.state == "live", target_link,
            ).values(updated_at=at, asserted_at=at))
        return row_id

    async def append_delete(
        self, *, message_id: int, message: NormalizedMessage, person_id: str | None,
    ) -> int:
        """One INSERT; the deleted row is never touched (`RecordStore.append_delete`)."""
        stmt = sa.insert(MESSAGE_DELETE).values(
            message_id=message_id, sender_id=message.sender_id, person_id=person_id,
            ts=message.timestamp, raw_json=json.dumps(message.raw),
        ).returning(MESSAGE_DELETE.c.id)
        async with self._engine.begin() as conn:
            await tell_files(conn, ChangeKind.ACCESS_CHANGED, MESSAGES.c.id == message_id)
            if self._exchanges is not None:
                await self._exchanges.lock_message(conn, message_id)
            stmt = stmt.values(**await touch_planes(
                self._registration, conn, MESSAGE_DELETE, message_id, message, person_id,
                own=message.sender_id in self._self_ids(message.platform)))
            result = await conn.execute(stmt)
            if self._exchanges is not None:
                await self._exchanges.refresh_message(conn, message_id)
        return int(result.scalar_one())

    async def hide_message(self, *, message_id: int, now_ms: int) -> bool:
        """Hide a message once, retaining the first withdrawal time."""
        async with self._engine.begin() as conn:
            return await hide_message_in(
                conn, message_id, now_ms, exchanges=self._exchanges,
                on_evidence_revoked=self._on_evidence_revoked)

    async def aclose(self) -> None:
        await self._engine.dispose()

    async def set_delivery_outcome(
        self, *, row_id: int, status: DeliveryStatus, ts: int | None = None,
        platform_message_id: str | None = None,
        platform_message_ids: tuple[str, ...] | None = None,
    ) -> None:
        """Record delivery and the platform's actual timestamp for later target resolution."""
        values: dict[str, Any] = {"delivery_status": status.value}
        if ts is not None:
            values["ts"] = ts
        if platform_message_id:
            values["platform_message_id"] = platform_message_id
        if platform_message_ids:
            # JSONB takes the LIST — `json.dumps` here would store a JSON
            # STRING, and `@>` would stop matching every element inside it.
            values["platform_message_ids_json"] = list(dict.fromkeys(
                str(i) for i in platform_message_ids if i))
        stmt = sa.update(MESSAGES).where(MESSAGES.c.id == row_id).values(**values)
        async with self._engine.begin() as conn:
            old_ts = None
            if self._exchanges is not None:
                old_ts = await self._exchanges.lock_message(conn, row_id)
            await conn.execute(stmt)
            if old_ts is not None and self._exchanges is not None:
                await self._exchanges.refresh_message(conn, row_id, old_ts=old_ts)

    async def unattributed(self, *, limit: int) -> list[UnattributedRow]:
        """Sort by timestamp then id because catch-up delivery can reorder messages. Skip Nora
        because she cannot resolve to a person. Nonpositive limits select nothing.
        """
        if limit <= 0:
            return []
        stmt = (
            sa.select(
                MESSAGES.c.id, MESSAGES.c.platform, MESSAGES.c.sender_id,
                MESSAGES.c.ts, MESSAGES.c.body, MESSAGES.c.conversation_id,
                MESSAGES.c.raw_json,
                # The custody index a reader joins what a photo showed on.
                MESSAGES.c.media_json, MESSAGES.c.unit,
            )
            .where(MESSAGES.c.person_id.is_(None), MESSAGES.c.is_nora == 0,
                   sa.or_(MESSAGES.c.unit.is_(None), of_units_on(self._engine, MESSAGES.c.unit)),
                   visible_message_parent())  # Withdrawn stays out though its sender is mapped.
            .order_by(MESSAGES.c.ts.asc(), MESSAGES.c.id.asc()).limit(limit)
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(stmt)).all()
        return [
            UnattributedRow(
                id=r.id, platform=r.platform, sender_id=r.sender_id, ts=r.ts,
                body=r.body, conversation_id=r.conversation_id, raw_json=r.raw_json,
                media_json=r.media_json, unit=r.unit,
            )
            for r in rows
        ]

    async def set_person_id(self, *, row_id: int, person_id: str) -> None:
        """Attribute rows individually because a backlog-wide update would hold locks for the
        whole batch.
        """
        stmt = sa.update(MESSAGES).where(MESSAGES.c.id == row_id).values(person_id=person_id)
        async with self._engine.begin() as conn:
            await conn.execute(stmt)

    async def room_activity(
        self, *, conversation_id: str, since_ts: int,
        platform: str | None = None, as_of_ms: int | None = None,
    ) -> RoomActivity:
        """Count human rows since the cutoff and take the latest timestamp across all human
        rows. When there are none, preserve SQL NULL as None.
        """
        stmt = sa.select(
            sa.func.count().filter(MESSAGES.c.ts >= since_ts).label("recent"),
            # Count resolved people across accounts. Use sender ids only when identity is unknown.
            sa.func.count(sa.distinct(
                sa.func.coalesce(MESSAGES.c.person_id, MESSAGES.c.sender_id)
            )).filter(MESSAGES.c.ts >= since_ts).label("speakers"),
            sa.func.max(MESSAGES.c.ts).label("last_ts"),
        ).where(
            MESSAGES.c.conversation_id == conversation_id,
            MESSAGES.c.is_nora == 0,
            visible_message_parent(),
        )
        if platform is not None:
            stmt = stmt.where(MESSAGES.c.platform == platform)
        if as_of_ms is not None:
            stmt = stmt.where(MESSAGES.c.ts <= as_of_ms,
                              _received_by(MESSAGES.c.created_at, as_of_ms))
        async with self._engine.connect() as conn:
            row = (await conn.execute(stmt)).one()
        return RoomActivity(
            count=int(row.recent),
            last_ts=None if row.last_ts is None else int(row.last_ts),
            speakers=int(row.speakers),
        )

    async def stats(self) -> dict[str, Any]:
        """Report the code's migration head alongside counters. This value cannot detect a
        database lagging behind the code.
        """
        stmt = sa.select(
            sa.func.count(),
            sa.func.count(sa.distinct(MESSAGES.c.conversation_id)),
            sa.func.coalesce(sa.func.sum(MESSAGES.c.is_nora), 0),
        ).select_from(MESSAGES)
        async with self._engine.connect() as conn:
            total, conversations, nora = (await conn.execute(stmt)).one()
        return {
            "messages": int(total),
            "conversations": int(conversations),
            "nora_messages": int(nora),
            "schema_revision": head_revision(),
        }

    async def prune_all(self, *, now: datetime | None = None) -> int:
        """Sweep configured horizons and trim each conversation to its count bound."""
        return await prune_sources(
            self._engine, self._horizons, self._max_per_conversation,
            now=now or datetime.now(UTC), metrics=self._metrics,
        )
