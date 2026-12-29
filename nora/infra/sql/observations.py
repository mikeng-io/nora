"""Commit the observation and folded head together. Lock the head before folding and reread
after losing a first-insert race. Await the hook inside the transaction so the commit includes
its work.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.models import EditTarget, ReactionRow
from nora.domain.observation_fold import (
    ObservationHead,
    StoredObservation,
    fold_target_reactions,
    rebuild_head,
    union_head,
)
from nora.domain.observation_render import parse_handle
from nora.domain.observations import (
    OBSERVATION_CONTRACT,
    Coverage,
    Observation,
    SourceScope,
    payload_from_dict,
    target_from_key,
    target_key,
)

from .cognitive_graph_store import SqlCognitiveGraph
from .graph_revocations import graph_visible, visible_message_parent
from .item_registration import SqlItemRegistration, epoch_ms
from .observation_heads import (
    SqlObservationHeadWriter,
    head_scope_where,
    room_where,
    row_to_head,
    scope_columns,
)
from .record_store import REACTION_STATES_MAX
from .schema import (
    MESSAGE_EDIT,
    MESSAGE_REACTION,
    MESSAGES,
    PLATFORM_OBJECT_STATE,
    PLATFORM_OBSERVATION,
)

OBS = PLATFORM_OBSERVATION
ST = PLATFORM_OBJECT_STATE

def _scope_where(scope: SourceScope) -> Any:
    if not scope.account_key:
        return room_where(OBS, scope)
    t = OBS
    return sa.and_(
        room_where(t, scope), t.c.account_key == scope.account_key)


def _row_to_stored(row: Any) -> StoredObservation:
    contract = int(row["contract"])
    if contract != OBSERVATION_CONTRACT:
        raise ValueError(f"unsupported stored observation contract {contract}")
    obs = Observation(
        object_kind=row["source_kind"],
        scope=SourceScope(
            platform=row["platform"], account_key=row["account_key"],
            conversation_id=row["conversation_id"],
            thread=row["thread"] or ""),
        object_ref=row["object_ref"],
        target=target_from_key(row["target_key"]),
        target_author_id=row["target_author_id"] or "",
        operation=row["operation"],
        payload=payload_from_dict(row["source_kind"], dict(row["payload"])),
        subject_ref=row["subject_ref"] or "",
        actor_id=row["actor_id"] or "",
        actor_status=row["actor_status"],
        occurred_ms=row["occurred_ms"],
        received_ms=int(row["received_ms"]),
        time_quality=row["time_quality"],
        source_revision=row["source_revision"],
        source_position=row["source_position"],
        revision_scope=row["revision_scope"] or "",
        coverage=Coverage.from_dict(dict(row["coverage"])),
    )
    return StoredObservation(
        id=int(row["id"]), event_id=row["event_id"],
        source_digest=row["source_digest"], observation=obs,
        target_message_id=row["target_message_id"],
        recorded_at=row.get("recorded_at"),
        delivered_message_id=row.get("delivered_message_id"))


#: `message_reaction.created_at` as epoch microseconds — the insertion stamp
#: `fold_target_reactions` orders legacy deltas by, computed where the
#: rows are so a text column never reaches the fold as a string.
_MR_AT = sa.cast(
    sa.extract(
        "epoch",
        sa.cast(MESSAGE_REACTION.c.created_at, sa.DateTime(timezone=True)))
    * 1_000_000, sa.BigInteger)
_OBS_AT = sa.cast(
    sa.extract("epoch", OBS.c.recorded_at) * 1_000_000, sa.BigInteger)
#: When an observation says it occurred, its receipt time when the platform gave none.
_OCCURRED = sa.func.coalesce(OBS.c.occurred_ms, OBS.c.received_ms)


def _known_by(before_ms: int | None) -> tuple[Any, ...]:
    """Rows that occurred and were received by `before_ms`; None bounds nothing."""
    if before_ms is None:
        return ()
    at = _OCCURRED
    return at <= before_ms, OBS.c.received_ms <= before_ms


def _rx_union_stmt(
    scope: SourceScope, refs: frozenset[str], *,
    unit: str | None, through_id: int | None = None, per_object: int = REACTION_STATES_MAX,
    before_ms: int | None = None,
) -> Any:
    """Count typed and legacy reactions before limiting so clipped reads remain detectable."""
    null_int = sa.cast(sa.null(), sa.BigInteger)
    null_text = sa.cast(sa.null(), sa.Text)
    null_json = sa.cast(sa.null(), pg.JSONB)
    observed_scope = sa.and_(_scope_where(scope), OBS.c.unit.is_not_distinct_from(unit))
    obs_where = sa.and_(
        observed_scope, OBS.c.source_kind == "reaction",
        OBS.c.object_ref.in_(tuple(refs)), graph_visible(OBS),
        sa.or_(OBS.c.target_message_id.is_(None), sa.exists().where(
            MESSAGES.c.id == OBS.c.target_message_id, visible_message_parent(),
        )))
    if through_id is not None:
        obs_where = sa.and_(obs_where, OBS.c.id <= through_id)
    obs_where = sa.and_(obs_where, *_known_by(before_ms))
    t_ranked = sa.select(
        OBS, _OBS_AT.label("at"),
        sa.func.row_number().over(
            partition_by=(OBS.c.account_key, OBS.c.thread,
                          OBS.c.object_ref),
            order_by=OBS.c.id).label("rn"),
    ).where(obs_where).cte("rx_t_ranked")
    t_bounded = sa.select(t_ranked).where(
        t_ranked.c.rn <= per_object).cte("rx_t_bounded")
    t_meta = sa.select(
        t_ranked.c.account_key, t_ranked.c.thread, t_ranked.c.object_ref,
        sa.func.count().label("total"),
        sa.func.max(sa.func.coalesce(
            t_ranked.c.occurred_ms, t_ranked.c.received_ms)).label("obs"),
    ).group_by(
        t_ranked.c.account_key, t_ranked.c.thread, t_ranked.c.object_ref,
    ).cte("rx_t_meta")
    mids = sa.select(t_bounded.c.target_message_id).where(
        t_bounded.c.target_message_id.isnot(None)).distinct().cte("rx_mids")
    # Legacy recording stamps must fall before the as-of bound. This is
    # recording order, not a PostgreSQL commit timestamp.
    mr_where = sa.and_(
        MESSAGE_REACTION.c.message_id.in_(sa.select(mids.c.target_message_id)),
        MESSAGE_REACTION.c.unit.is_not_distinct_from(unit),
        graph_visible(MESSAGE_REACTION),
    )
    if before_ms is not None:
        # A legacy reaction counts as of `before_ms` when sent and recorded by then.
        mr_where = sa.and_(
            mr_where, MESSAGE_REACTION.c.ts <= before_ms,
            sa.cast(MESSAGE_REACTION.c.created_at, sa.DateTime(timezone=True))
            <= sa.func.to_timestamp(before_ms / 1000.0))
    bound = None
    if through_id is not None:
        bound = sa.select(OBS.c.recorded_at).where(
            observed_scope, OBS.c.id == through_id).cte("rx_bound")
        mr_where = sa.and_(
            mr_where,
            sa.cast(MESSAGE_REACTION.c.created_at,
                    sa.DateTime(timezone=True))
            <= sa.select(bound.c.recorded_at).scalar_subquery())
    l_scope = sa.select(
        MESSAGE_REACTION.c.message_id, MESSAGE_REACTION.c.id,
        MESSAGE_REACTION.c.sender_id, MESSAGE_REACTION.c.emoji,
        MESSAGE_REACTION.c.removed, MESSAGE_REACTION.c.ts,
        _MR_AT.label("at"),
    ).where(mr_where).cte("rx_l_scope")
    l_meta = sa.select(
        l_scope.c.message_id, sa.func.count().label("recorded"),
        sa.func.max(l_scope.c.ts).label("observed_at"),
    ).group_by(l_scope.c.message_id).cte("rx_l_meta")
    l_latest = sa.select(l_scope).distinct(
        l_scope.c.message_id, l_scope.c.sender_id, l_scope.c.emoji
    ).order_by(
        l_scope.c.message_id, l_scope.c.sender_id, l_scope.c.emoji,
        l_scope.c.id.desc()).cte("rx_l_latest")
    l_expected = sa.select(
        l_latest.c.message_id, sa.func.count().label("n")
    ).group_by(l_latest.c.message_id).cte("rx_l_expected")
    l_bounded = sa.select(l_latest).limit(
        REACTION_STATES_MAX).cte("rx_l_bounded")
    selects = [
        sa.select(
            sa.literal("t").label("tag"), t_bounded.c.account_key.label("k1"),
            t_bounded.c.thread.label("k2"), t_bounded.c.object_ref.label("k3"),
            null_int.label("mid"), t_bounded.c.id.label("a"),
            t_bounded.c.at.label("b"), null_int.label("c"), null_int.label("d"),
            null_text.label("e"), null_text.label("f"),
            sa.type_coerce(
                sa.func.to_jsonb(t_bounded.table_valued()), pg.JSONB).label("j")),
        sa.select(
            sa.literal("n"), t_meta.c.account_key, t_meta.c.thread,
            t_meta.c.object_ref, null_int, t_meta.c.total, t_meta.c.obs,
            null_int, null_int, null_text, null_text, null_json),
        sa.select(
            sa.literal("l"), null_text, null_text, null_text, l_bounded.c.message_id,
            l_bounded.c.id, l_bounded.c.ts, l_bounded.c.at,
            l_bounded.c.removed, l_bounded.c.sender_id,
            l_bounded.c.emoji, null_json),
        sa.select(
            sa.literal("m"), null_text, null_text, null_text, l_meta.c.message_id,
            l_meta.c.recorded, l_meta.c.observed_at,
            sa.func.coalesce(l_expected.c.n, 0), null_int, null_text, null_text, null_json,
        ).select_from(
            l_meta.outerjoin(
                l_expected, l_meta.c.message_id == l_expected.c.message_id)),
    ]
    if bound is not None:
        selects.append(sa.select(
            sa.literal("b"), null_text, null_text, null_text, null_int,
            sa.func.count(bound.c.recorded_at),
            null_int, null_int, null_int, null_text, null_text, null_json))
    return sa.union_all(*selects)


def _split_rx_rows(
    rows: Any,
) -> tuple[
    dict[tuple[str, str, str], list[StoredObservation]],
    dict[tuple[str, str, str], tuple[int, int]],
    dict[int, list[ReactionRow]],
    dict[int, tuple[int, int, int]],
    int,
]:
    """Keep parse failures in the total because omitting them would hide incomplete coverage."""
    typed: dict[tuple[str, str, str], list[StoredObservation]] = {}
    tmeta: dict[tuple[str, str, str], tuple[int, int]] = {}
    legacy: dict[int, list[ReactionRow]] = {}
    lmeta: dict[int, tuple[int, int, int]] = {}
    bound = -1
    for r in rows:
        if r.tag == "t":
            try:
                j = r.j if isinstance(r.j, dict) else json.loads(r.j)
                stored = dataclasses.replace(
                    _row_to_stored(j), recorded_at=int(r.b))
            except (ValueError, TypeError, KeyError):
                continue
            typed.setdefault(
                (str(r.k1), str(r.k2), str(r.k3)), []).append(stored)
        elif r.tag == "n":
            tmeta[(str(r.k1), str(r.k2), str(r.k3))] = (
                int(r.a), int(r.b or 0))
        elif r.tag == "l":
            legacy.setdefault(int(r.mid), []).append(ReactionRow(
                id=int(r.a), message_id=int(r.mid), sender_id=str(r.e),
                emoji=str(r.f), removed=bool(r.d), ts=int(r.b),
                created_at=int(r.c)))
        elif r.tag == "m":
            lmeta[int(r.mid)] = (int(r.a), int(r.b or 0), int(r.c or 0))
        elif r.tag == "b":
            bound = int(r.a)
    return typed, tmeta, legacy, lmeta, bound


def _rx_fold(
    head: ObservationHead,
    typed: dict[tuple[str, str, str], list[StoredObservation]],
    tmeta: dict[tuple[str, str, str], tuple[int, int]],
    legacy: dict[int, list[ReactionRow]],
    lmeta: dict[int, tuple[int, int, int]],
    *, gap: bool = False, partial: bool = False,
) -> ObservationHead | None:
    """Refold both reaction stores so object heads agree with message annotations."""
    key = (head.account_key, head.thread, head.object_ref)
    rows = typed.get(key, [])
    ttotal, tobs = tmeta.get(key, (0, 0))
    mids = {r.target_message_id for r in rows if r.target_message_id}
    l_rows = [r for m in mids for r in legacy.get(m, ())]
    recorded = ttotal + sum(lmeta.get(m, (0, 0, 0))[0] for m in mids)
    observed = max([tobs] + [lmeta.get(m, (0, 0, 0))[1] for m in mids])
    partial = partial or len(rows) < ttotal or any(
        len(legacy.get(m, ())) < lmeta.get(m, (0, 0, 0))[2] for m in mids)
    tr = fold_target_reactions(
        l_rows, rows, recorded=recorded,
        observed_at=observed or None, partial=partial, gap=gap)
    if tr is None:
        return None
    return union_head(tr, object_ref=head.object_ref,
                      account_key=head.account_key, thread=head.thread)


#: Hash the same scoped UTF-8 bytes as Python because a bounded page scan cannot reliably
#: resolve handles.
def _handle_digest(table: Any) -> Any:
    return sa.func.substr(
        sa.func.encode(
            sa.func.sha256(sa.func.convert_to(
                sa.func.concat(
                    sa.func.coalesce(table.c.account_key, ""), sa.literal("|"),
                    sa.func.coalesce(table.c.thread, ""), sa.literal("|"),
                    table.c.source_kind, sa.literal(":"), table.c.object_ref),
                "UTF8")), "hex"), 1, 12)


_HANDLE_DIGEST = _handle_digest(ST)


class SqlObservationStore:
    def __init__(
        self, engine: AsyncEngine, *, registration: SqlItemRegistration | None = None,
    ) -> None:
        self._engine = engine
        self._registration = registration
        self._heads = SqlObservationHeadWriter(SqlCognitiveGraph(engine), registration)

    def _room_unit(self, scope: SourceScope) -> str | None:
        return self._registration.scope.room_unit(
            scope.platform, scope.conversation_id,
        ) if self._registration else None

    def _head_scope(self, scope: SourceScope) -> Any:
        return sa.and_(
            head_scope_where(scope), ST.c.unit.is_not_distinct_from(self._room_unit(scope)),
        )

    async def append(
        self, *, observation: Observation, event_id: str, source_digest: str,
        target_message_id: int | None = None,
        delivered_message_id: int | None = None, tx_hook: Any = None,
    ) -> int | None:
        obs = observation
        scope = obs.scope
        unit = self._room_unit(scope)
        async with self._engine.begin() as conn:
            await self._heads.begin_room_write(conn, scope, unit)
            stmt = pg_insert(OBS).values(
                contract=OBSERVATION_CONTRACT, source_kind=obs.object_kind,
                event_id=event_id, source_digest=source_digest,
                **scope_columns(scope),
                object_ref=obs.object_ref, operation=obs.operation,
                target_key=target_key(obs.target, author_id=obs.target_author_id),
                target_author_id=obs.target_author_id or None,
                target_message_id=target_message_id,
                delivered_message_id=delivered_message_id,
                actor_id=obs.actor_id or None,
                actor_status=obs.actor_status,
                subject_ref=obs.subject_ref or None,
                occurred_ms=obs.occurred_ms,
                received_ms=obs.received_ms,
                time_quality=obs.time_quality,
                source_revision=obs.source_revision,
                source_position=obs.source_position,
                revision_scope=obs.revision_scope or None,
                payload=obs.payload.to_dict(),
                coverage=obs.coverage.to_dict(),
            ).on_conflict_do_nothing(
                constraint="uq_platform_observation_source",
            )
            if (registration := self._registration) is None:
                row_id = (await conn.execute(stmt.returning(OBS.c.id))).scalar()
            else:
                row_id = await registration.insert_once(
                    conn, OBS, stmt, platform=scope.platform, event_kind=obs.object_kind,
                    unit=unit, stimulate=not obs.by_bot,
                    room=scope.conversation_id,
                    occurred_at=epoch_ms(obs.received_ms if obs.occurred_ms is None
                                         else obs.occurred_ms),
                    identities=(
                        await registration.scope.person_id(scope.platform, obs.actor_id),
                        await registration.scope.person_id(scope.platform, obs.target_author_id),
                    ),
                )
            if row_id is None:
                return None  # replay of an admitted source event: no effect
            stored = StoredObservation(
                id=int(row_id), event_id=event_id,
                source_digest=source_digest, observation=obs,
                target_message_id=target_message_id)
            await self._heads.apply(conn, stored, unit=unit)
            if tx_hook is not None:
                awaited = tx_hook(conn, int(row_id))
                if inspect.isawaitable(awaited):
                    await awaited
            return int(row_id)

    async def rebuild_heads(self, *, scope: SourceScope, through_id: int) -> None:
        """Replace the room's heads with a replay of its retained observations."""
        unit = self._room_unit(scope)
        async with self._engine.begin() as conn:
            await self._heads.begin_room_write(conn, scope, unit)
            parents = (await conn.execute(sa.select(OBS).where(
                _scope_where(scope), OBS.c.unit.is_not_distinct_from(unit),
                OBS.c.id <= through_id, OBS.c.state == "live",
            ).order_by(OBS.c.id))).mappings().all()
            groups: dict[tuple[str, str, str], list[Any]] = {}
            for row in parents:
                key = (row["account_key"], row["source_kind"], row["object_ref"])
                groups.setdefault(key, []).append(row)
            for (_, kind, ref), evidence in groups.items():
                observed = [_row_to_stored(row) for row in evidence]
                head = rebuild_head(observed, kind=kind, object_ref=ref)
                if head is not None:
                    await self._heads.restore(conn, observed[-1], head, evidence)
            await self._heads.retire_uncovered(conn, scope, unit, set(groups))

    async def _union_reactions(
        self, scope: SourceScope, heads: list[ObservationHead],
    ) -> list[ObservationHead]:
        """Batch both reaction sources so page heads agree with individual annotations."""
        refs = {h.object_ref for h in heads if h.kind == "reaction"}
        if not refs:
            return heads
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                _rx_union_stmt(scope, frozenset(refs), unit=self._room_unit(scope)))).all()
        typed, tmeta, legacy, lmeta, _ = _split_rx_rows(rows)
        folded = (
            _rx_fold(h, typed, tmeta, legacy, lmeta)
            if h.kind == "reaction" else h for h in heads
        )
        return [head for head in folded if head is not None]

    async def current(
        self, *, scope: SourceScope, kind: str, object_ref: str,
    ) -> ObservationHead | None:
        async with self._engine.connect() as conn:
            row = (await conn.execute(
                sa.select(ST).where(
                    ST.c.state == "live", self._head_scope(scope),
                    ST.c.source_kind == kind, ST.c.object_ref == object_ref,
                    graph_visible(ST),
                )
            )).mappings().one_or_none()
        head = None if row is None else row_to_head(row)
        if head is not None and kind == "reaction":
            head = next(iter(await self._union_reactions(scope, [head])), None)
        return head

    async def heads(
        self, *, scope: SourceScope, kind: str | None = None,
        limit: int = 100, before_ms: int | None = None,
    ) -> list[ObservationHead]:
        if before_ms is not None:
            return await self._heads_as_of(scope, kind, limit, before_ms)
        where = self._head_scope(scope)
        if kind is not None:
            where = sa.and_(where, ST.c.source_kind == kind)
        async with self._engine.connect() as conn:
            # Sort by last touch before limiting so recent changes to older objects remain
            # visible.
            rows = (await conn.execute(
                sa.select(ST).where(ST.c.state == 'live', where, graph_visible(ST))
                .order_by(ST.c.updated_at.desc(), ST.c.id)
                .limit(max(limit, 0)))).mappings().all()
        return await self._union_reactions(
            scope, [row_to_head(r) for r in rows])

    async def _heads_as_of(
        self, scope: SourceScope, kind: str | None, limit: int, before_ms: int,
    ) -> list[ObservationHead]:
        """Objects known by `before_ms`, newest first, each folded from those rows alone."""
        where = [self._observation_scope(scope), *_known_by(before_ms)]
        if kind is not None:
            where.append(OBS.c.source_kind == kind)
        async with self._engine.connect() as conn:
            touched = (await conn.execute(
                sa.select(OBS.c.source_kind, OBS.c.object_ref).where(*where)
                .group_by(OBS.c.source_kind, OBS.c.object_ref)
                .order_by(sa.func.max(_OCCURRED).desc(), sa.func.max(OBS.c.id).desc())
                .limit(max(limit, 0)))).all()
        return [head for kind_, ref in touched
                if (head := await self._known_head(scope, kind_, ref, before_ms)) is not None]

    async def _known_head(
        self, scope: SourceScope, kind: str, object_ref: str, before_ms: int,
    ) -> ObservationHead | None:
        head, partial = await self.as_of(
            scope=scope, kind=kind, object_ref=object_ref, through_id=None, before_ms=before_ms)
        # A fold cut short cannot establish the state at the boundary.
        return None if partial else head

    async def head_for_handle(
        self, *, scope: SourceScope, handle: str, before_ms: int | None = None,
    ) -> ObservationHead | None:
        kind, digest = parse_handle(handle)
        if not kind:
            return None
        if before_ms is not None:
            async with self._engine.connect() as conn:
                refs = (await conn.scalars(
                    sa.select(OBS.c.object_ref).where(
                        self._observation_scope(scope), *_known_by(before_ms),
                        OBS.c.source_kind == kind,
                        sa.literal(digest) == _handle_digest(OBS))
                    .distinct().limit(2))).all()
            return (await self._known_head(scope, kind, refs[0], before_ms)
                    if len(refs) == 1 else None)
        async with self._engine.connect() as conn:
            row = (await conn.execute(
                sa.select(ST).where(
                    ST.c.state == 'live', self._head_scope(scope), ST.c.source_kind == kind,
                    sa.literal(digest) == _HANDLE_DIGEST, graph_visible(ST)))
            ).mappings().one_or_none()
        head = None if row is None else row_to_head(row)
        if head is not None and kind == "reaction":
            head = next(iter(await self._union_reactions(scope, [head])), None)
        return head

    def _observation_scope(self, scope: SourceScope) -> Any:
        return sa.and_(
            _scope_where(scope), OBS.c.unit.is_not_distinct_from(self._room_unit(scope)),
            OBS.c.state == "live", graph_visible(OBS),
        )

    async def history(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        after_id: int = 0, limit: int = 1000, before_ms: int | None = None,
    ) -> list[StoredObservation]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(OBS).where(
                    self._observation_scope(scope), OBS.c.source_kind == kind,
                    OBS.c.object_ref == object_ref, OBS.c.id > after_id,
                    *_known_by(before_ms))
                .order_by(OBS.c.id).limit(max(limit, 0)))).mappings().all()
        return [_row_to_stored(r) for r in rows]

    async def as_of(
        self, *, scope: SourceScope, kind: str, object_ref: str,
        through_id: int | None, limit: int = 1000, before_ms: int | None = None,
    ) -> tuple[ObservationHead | None, bool]:
        """Fold at most the retained row limit. More history means the result is partial and
        cannot establish state at the requested boundary.
        """
        if kind == "reaction":
            async with self._engine.connect() as conn:
                rows = (await conn.execute(_rx_union_stmt(
                    scope, frozenset({object_ref}), unit=self._room_unit(scope),
                    through_id=through_id, per_object=max(limit, 0) + 1,
                    before_ms=before_ms))).all()
            typed, tmeta, legacy, lmeta, bound = _split_rx_rows(rows)
            all_rows = sorted(
                (r for v in typed.values() for r in v), key=lambda r: r.id)
            more = len(all_rows) > max(limit, 0)
            kept = all_rows[: max(limit, 0)]
            ttotal = sum(t[0] for t in tmeta.values())
            tobs = max([t[1] for t in tmeta.values()] or [0])
            mids = {r.target_message_id for r in kept
                    if r.target_message_id}
            l_rows = [r for m in mids for r in legacy.get(m, ())]
            recorded = ttotal + sum(
                lmeta.get(m, (0, 0, 0))[0] for m in mids)
            observed = max(
                [tobs] + [lmeta.get(m, (0, 0, 0))[1] for m in mids])
            partial = more or len(all_rows) < ttotal or any(
                len(legacy.get(m, ())) < lmeta.get(m, (0, 0, 0))[2]
                for m in mids)
            tr = fold_target_reactions(
                l_rows, kept, recorded=recorded,
                observed_at=observed or None, partial=partial,
                gap=bound == 0 and bool(mids))
            if tr is None:
                return None, more
            account_key = thread = ""
            if kept:
                last = kept[-1].observation.scope
                account_key, thread = last.account_key, last.thread
            return union_head(
                tr, object_ref=object_ref, account_key=account_key,
                thread=thread), more
        through = () if through_id is None else (OBS.c.id <= through_id,)
        async with self._engine.connect() as conn:
            kept_rows = (await conn.execute(
                sa.select(OBS).where(
                    self._observation_scope(scope), OBS.c.source_kind == kind,
                    OBS.c.object_ref == object_ref, *_known_by(before_ms), *through)
                .order_by(OBS.c.id).limit(
                    max(limit, 0) + 1))).mappings().all()
        more = len(kept_rows) > max(limit, 0)
        head = rebuild_head(
            [_row_to_stored(r) for r in kept_rows[: max(limit, 0)]],
            kind=kind, object_ref=object_ref)
        return head, more

    async def recent(
        self, *, scope: SourceScope, since_ms: int = 0, limit: int = 50,
        before_ms: int | None = None,
    ) -> list[StoredObservation]:
        # A row known only after `before_ms` stays out even when it says it occurred earlier.
        at = _OCCURRED
        where = [self._observation_scope(scope), at >= since_ms, *_known_by(before_ms)]
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(OBS).where(*where)
                .order_by(at.desc(), OBS.c.id.desc())
                .limit(max(limit, 0)))).mappings().all()
        return [_row_to_stored(r) for r in rows]

    async def by_ids(
        self, *, scope: SourceScope, ids: tuple[int, ...], limit: int = 200,
        before_ms: int | None = None,
    ) -> list[StoredObservation]:
        """Specific observation rows of one scope, bounded — the grounder's
        batch read of the rows agenda stimuli name. A row of ANOTHER scope
        never resolves here: the scope is the read boundary."""
        if not ids:
            return []
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(OBS).where(
                    self._observation_scope(scope), OBS.c.id.in_(tuple(ids)),
                    *_known_by(before_ms))
                .order_by(OBS.c.id).limit(max(limit, 0)))).mappings().all()
        return [_row_to_stored(r) for r in rows]

    async def resolve_targets(
        self, *, scope: SourceScope, target_key: str, message_id: int,
    ) -> int:
        async with self._engine.begin() as conn:
            res = await conn.execute(
                sa.update(PLATFORM_OBSERVATION).where(
                    self._observation_scope(scope), OBS.c.target_key == target_key,
                    OBS.c.target_message_id.is_(None))
                .values(target_message_id=message_id))
            return int(res.rowcount or 0)

    async def unresolved_targets(
        self, *, scope: SourceScope, limit: int = 200,
    ) -> list[StoredObservation]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(OBS).where(
                    self._observation_scope(scope), OBS.c.target_key.isnot(None),
                    OBS.c.target_message_id.is_(None))
                .order_by(OBS.c.id).limit(max(limit, 0)))).mappings().all()
        return [_row_to_stored(r) for r in rows]

    async def aclose(self) -> None:
        await self._engine.dispose()


async def _resolve_target_row(
    conn: AsyncConnection, *, platform: str, conversation_id: str,
    target: EditTarget, target_author_id: str = "",
) -> int | None:
    """Leave ambiguous targets unresolved because a timestamp alone can match several rows."""
    if not target.message_id and target.sent_ts is None:
        return None
    # `SqlRecordStore`'s edit-target rule: a second edit can name the first
    # edit's timestamp, so a timestamp target matches the message OR one of
    # its edits.
    edited_at = sa.exists().where(
        MESSAGE_EDIT.c.message_id == MESSAGES.c.id,
        MESSAGE_EDIT.c.ts == target.sent_ts)
    match = (sa.or_(
             MESSAGES.c.platform_message_id == target.message_id,
             MESSAGES.c.platform_message_ids_json.contains(
                 sa.func.jsonb_build_array(target.message_id)))
             if target.message_id else
             sa.or_(MESSAGES.c.ts == target.sent_ts, edited_at))
    where = sa.and_(MESSAGES.c.platform == platform,
                    MESSAGES.c.conversation_id == conversation_id, match)
    if target_author_id:
        where = sa.and_(where, MESSAGES.c.sender_id == target_author_id)
    rows = (await conn.execute(
        sa.select(MESSAGES.c.id).where(where).limit(2))).all()
    if len(rows) != 1:
        return None
    return int(rows[0].id)


async def resolve_target_message_id(
    engine: AsyncEngine, *, platform: str, conversation_id: str,
    target: EditTarget | None, target_author_id: str = "",
) -> int | None:
    """Resolve a target only with enough evidence to identify one message. Keep unresolved
    references for later arrival rather than guessing.
    """
    if target is None or (not target.message_id and target.sent_ts is None):
        return None
    async with engine.connect() as conn:
        return await _resolve_target_row(
            conn, platform=platform, conversation_id=conversation_id,
            target=target, target_author_id=target_author_id)


async def relink_arriving_targets(
    conn: AsyncConnection, *, scope: SourceScope,
    platform_message_id: str | None, sent_ts: int | None,
    sender_id: str | None,
) -> int:
    """Relink matching observations inside the arriving message or edit transaction so the
    record and its references become visible together.
    """
    keys: list[str] = []
    if platform_message_id:
        keys.append(f"id:{platform_message_id}")
    if sent_ts is not None:
        keys.append(f"ts:{sent_ts}")
        if sender_id:
            keys.append(f"ts:{sent_ts}:author:{sender_id}")
    if not keys:
        return 0
    pending = sa.and_(_scope_where(scope), OBS.c.target_key.in_(keys),
                      OBS.c.target_message_id.is_(None))
    if not (await conn.execute(sa.select(sa.exists().where(pending)))).scalar_one():
        return 0
    linked = 0
    # Resolve each address once, not once per retained vote/reaction row.
    # There are at most three addresses; author-qualified native ids share
    # an address with bare ids, so those need their own unique-match read.
    for key in keys:
        authors = ("", sender_id) if key.startswith("id:") and sender_id else ("",)
        for author in authors:
            qualified_author = (
                sender_id or "" if ":author:" in key else author)
            target = target_from_key(key)
            if target is None:
                continue
            resolved = await _resolve_target_row(
                conn, platform=scope.platform,
                conversation_id=scope.conversation_id,
                target=target, target_author_id=qualified_author)
            if resolved is None:
                continue
            author_match = (OBS.c.target_author_id == qualified_author
                            if qualified_author else
                            sa.or_(OBS.c.target_author_id.is_(None),
                                   OBS.c.target_author_id == ""))
            result = await conn.execute(
                sa.update(PLATFORM_OBSERVATION).where(
                    pending, OBS.c.target_key == key, author_match)
                .values(target_message_id=resolved))
            linked += result.rowcount
    return linked
