"""Write social items and their observed changes in each observing unit."""

from __future__ import annotations

from collections.abc import Sequence, Set
from datetime import datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.changes import media_changed, media_lost
from nora.domain.cues import graph_item_cues
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.social_stream import (
    HIDING_STATES,
    PARTLY_READ,
    PLACE_STATE,
    BackfillEnd,
    ItemState,
    Origin,
    PerceptionOutcome,
    PollStage,
    RecordedCounts,
    SocialItem,
    counts_changed,
    has_read,
)
from nora.infra.sql.cognitive_graph_schema import REGISTRY
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.gallery_notices import tell_media
from nora.infra.sql.graph_revocations import graph_visible, lock_claim_unit
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.graph_writes import unlink_withdrawn
from nora.infra.sql.held_media import readable, social_item_hidden
from nora.infra.sql.item_registration import DEFAULT_EMISSION_POLICY, SqlItemRegistration
from nora.infra.sql.schema import (
    SOCIAL_ITEM,
    SOCIAL_ITEM_COUNT,
    SOCIAL_ITEM_STATE,
    SOCIAL_PERCEPTION,
    SOCIAL_POLL,
)


def current_place(i: Any, *, at: datetime | None = None) -> Any:
    """The item's current tagged place: the latest place state row's, else the recorded one."""
    fields = i.c if isinstance(i, sa.FromClause) else i
    st = SOCIAL_ITEM_STATE
    placed = [st.c.network == fields["network"], st.c.item_id == fields["item_id"],
              st.c.unit.is_not_distinct_from(fields["unit"]), st.c.source_state == PLACE_STATE,
              graph_visible(st)]
    if at is not None:
        placed.append(st.c.recorded_at <= at)
    latest = (sa.select(st.c.place).where(*placed).correlate_except(st)
              .order_by(st.c.recorded_at.desc(), st.c.id.desc()).limit(1).scalar_subquery())
    return sa.case((sa.exists().where(*placed).correlate_except(st), latest),
                   else_=fields["location"])


def held_place(item: sa.FromClause) -> sa.ColumnElement[bool]:
    """Whether this unit's copy ever held a place tag.

    A citing row may be written after its pass read the tag, so the latest tag is not enough.
    """
    i, st = item.c, SOCIAL_ITEM_STATE
    return sa.or_(
        sa.func.coalesce(i.location, "") != "",
        sa.exists().where(
            st.c.network == i.network, st.c.item_id == i.item_id,
            st.c.unit.is_not_distinct_from(i.unit), st.c.source_state == PLACE_STATE,
            sa.func.coalesce(st.c.place, "") != "",
        ).correlate_except(st),
    )


def read_something() -> sa.ColumnElement[bool]:
    """`has_read` of a stored attempt."""
    p = SOCIAL_PERCEPTION.c
    return sa.or_(p.outcome == "ok", sa.func.coalesce(p.reason, "").startswith(
        PARTLY_READ, autoescape=True))


_NO_FILE = sa.func.coalesce(SOCIAL_ITEM.c.media_ref, "") == ""


def _the_item(network: str, item_id: str) -> tuple[sa.ColumnElement[bool], ...]:
    return SOCIAL_ITEM.c.network == network, SOCIAL_ITEM.c.item_id == item_id


class SocialItemWrites:
    """The social stream's observed source writes."""

    def __init__(
        self, engine: AsyncEngine, *, opted_out: Set[str] = frozenset(),
        metrics: Any = None, registration: SqlItemRegistration | None = None,
    ) -> None:
        self._engine = engine
        self._opted_out = opted_out
        self._metrics = metrics
        self._registration = registration

    async def insert_item(
        self, item: SocialItem, *, person: str, origin: Origin, seen_at: datetime,
        media_ref: str | None = None, location: str | None = None,
        tagged: tuple[str, ...] = (), mentioned: tuple[str, ...] = (),
        read_id: str | None = None,
    ) -> bool:
        """Record one item. True when it is new; False when `(network, item_id)`
        was already recorded, in which case nothing was written and the first
        row stands unchanged."""
        stmt = (
            pg_insert(SOCIAL_ITEM)
            .values(
                network=item.network, item_id=item.item_id, person=person,
                account=item.account, source_kind=item.kind, taken_at=item.taken_at,
                expires_at=item.expires_at, caption=item.caption, alt_text=item.alt_text,
                location=location, tagged=list(tagged), mentioned=list(mentioned),
                media_ref=media_ref, seen_at=seen_at, origin=origin, collab=item.collab,
                read_id=read_id,
            )
            .on_conflict_do_nothing(index_elements=["network", "item_id", "unit"])
        )
        wrote = False
        async with self._engine.begin() as conn:
            if (reg := self._registration) is None:
                wrote = bool((await conn.execute(stmt)).rowcount)
            else:
                added: list[str] = []
                for unit in await reg.scope.person_units(person) or (None,):
                    inserted = await reg.insert_once(
                        conn, SOCIAL_ITEM, stmt, unit=unit, identities=(person,),
                        occurred_at=item.taken_at, cues=graph_item_cues(item.caption),
                        platform=item.network, event_kind=item.kind,
                    )
                    if inserted is not None:
                        wrote = True
                        added += filter(None, (unit,))
                await tell_media(
                    conn, media_changed, *_the_item(item.network, item.item_id),
                    SOCIAL_ITEM.c.unit.in_(added))
        return wrote

    async def without_file(self, *, network: str, item_ids: Sequence[str]) -> frozenset[str]:
        """The recorded items among `item_ids` that a unit may read and that hold no file."""
        async with self._engine.connect() as conn:
            rows = await conn.execute(sa.select(SOCIAL_ITEM.c.item_id, SOCIAL_ITEM.c.unit).where(
                SOCIAL_ITEM.c.network == network, SOCIAL_ITEM.c.item_id.in_(item_ids),
                _NO_FILE, *readable(self._opted_out),
            ))
            return frozenset(row.item_id for row in rows if self._is_on(row.unit))

    async def fill_media(self, *, network: str, item_id: str, media_ref: str) -> None:
        """Give an item recorded without a file the one that has arrived; none is ever replaced.
        A withdrawn copy lost its media on purpose and stays without."""
        async with self._engine.begin() as conn:
            filled = (await conn.scalars(
                sa.update(SOCIAL_ITEM)
                .where(*_the_item(network, item_id), _NO_FILE, *readable(()))
                .values(media_ref=media_ref).returning(SOCIAL_ITEM.c.id),
            )).all()
            await tell_media(conn, media_changed, SOCIAL_ITEM.c.id.in_(filled))

    async def record_poll(
        self, *, network: str, person: str, stage: PollStage, outcome: str,
        latest_reel_media: int | None = None, media_count: int | None = None,
        total_clips_count: int | None = None, advanced_marker: bool = False,
        advanced_counts: bool = False, latency_ms: int | None = None,
        id: str | None = None, cursor: str | None = None,
        end_reason: BackfillEnd | None = None,
    ) -> None:
        """Append one probe or read. A read passes its own `id`, the
        `read_id` its items were recorded with; a back-fill page its next
        `cursor`, None when the walk ended on it, and its `end_reason`."""
        values = {
            "network": network, "person": person, "stage": stage, "outcome": outcome,
            "latest_reel_media": latest_reel_media, "media_count": media_count,
            "total_clips_count": total_clips_count, "advanced_marker": advanced_marker,
            "advanced_counts": advanced_counts, "latency_ms": latency_ms,
            "cursor": cursor, "end_reason": end_reason,
        }
        if id is not None:
            values["id"] = id
        async with self._engine.begin() as conn:
            registration = self._registration
            units = await registration.scope.person_units(person) if registration else ()
            if self._registration is not None:
                values["recorded_at"] = await conn.scalar(sa.select(sa.func.clock_timestamp()))
            for index, unit in enumerate(units or (None,)):
                copy = dict(values)
                if id is not None and index:
                    copy["id"] = str(uuid5(NAMESPACE_URL, f"nora-social-poll:{id}:{unit}"))
                await self._record_at(conn, SOCIAL_POLL, copy, unit, person)

    async def _record_at(
        self, conn: AsyncConnection, table: sa.Table, values: dict[str, Any],
        unit: str | None, person: str | None,
    ) -> None:
        # A unit that is off is told only what a person took back: a post or its place.
        if table is SOCIAL_ITEM_STATE and not (
                values["source_state"] in HIDING_STATES or values.get("place", "") is None
                or self._is_on(unit)):
            return
        if (reg := self._registration) is not None:
            now = values.get("recorded_at")
            if now is None:
                now = (await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
            values = {
                **values, "recorded_at": now,
                **await reg.planes(
                    conn, table, unit=unit, occurred_at=now, identities=(person,),
                    key=(values["id"],) if "id" in values else None,
                    platform=values["network"],
                ),
            }
        await conn.execute(sa.insert(table).values(values))

    def _units_on(self) -> frozenset[str] | None:
        """None for a store that places nothing in a unit."""
        return None if self._registration is None else self._registration.scope.units_on()

    def _is_on(self, unit: str | None) -> bool:
        """Whether a stored copy may be worked on: one of no unit always is."""
        on = self._units_on()
        return unit is None or on is None or unit in on

    async def _append_item_state(
        self, conn: AsyncConnection, network: str, item_id: str, values: dict[str, Any],
    ) -> None:
        rows: Sequence[tuple[str | None, str | None]]
        if self._registration is None:
            rows = [(None, None)]
        else:
            item = SOCIAL_ITEM.c
            rows = (await conn.execute(
                sa.select(item.unit, item.person).where(
                    item.network == network, item.item_id == item_id,
                ),
            )).tuples().all() or [(None, None)]
        for unit, person in rows:
            await self._record_at(
                conn, SOCIAL_ITEM_STATE, {"network": network, "item_id": item_id, **values},
                unit, person,
            )

    async def record_state(
        self, *, network: str, item_id: str, state: ItemState, reason: str | None = None,
    ) -> None:
        """Append that an item is gone or hidden, and take back what it named."""
        async with self._engine.begin() as conn:
            await tell_media(conn, media_lost, *_the_item(network, item_id))
            c = SOCIAL_ITEM.c
            posts = (await conn.execute(sa.select(c.unit, c.graph_id).where(
                c.network == network, c.item_id == item_id, c.graph_id.is_not(None),
            ).order_by(c.unit))).all()
            for unit, _ in posts:
                await lock_claim_unit(conn, unit)
            await self._append_item_state(
                conn, network, item_id, {"source_state": state, "reason": reason},
            )
            for unit, post in posts:
                await unlink_withdrawn(conn, unit, (post,))

    async def record_place(self, *, network: str, item_id: str, place: str | None) -> None:
        """Append the new place and refresh the projection together so searches lose stale tags.
        None records removal.
        """
        async with self._engine.begin() as conn:
            await self._append_item_state(
                conn, network, item_id, {"source_state": PLACE_STATE, "place": place},
            )

    async def record_perception(
        self, *, network: str, item_id: str, person: str, units: tuple[str, ...],
        origin: Origin, outcome: PerceptionOutcome, calls: int, at: datetime,
        reason: str | None = None, faces: str | None = None,
    ) -> None:
        """Append an attempt and raise the visible copies at the first that read any of it."""
        p = SOCIAL_PERCEPTION.c
        read = has_read(outcome, reason)
        async with self._engine.begin() as conn:
            first_read = False
            if read:
                # Concurrent completions must agree which recorded attempt was first.
                key = sa.cast(sa.func.jsonb_build_array("social perception", network, item_id),
                              sa.Text)
                await conn.execute(sa.select(sa.func.pg_advisory_xact_lock(
                    sa.func.hashtextextended(key, 0),
                )))
                first_read = not await conn.scalar(sa.select(sa.exists().where(
                    p.network == network, p.item_id == item_id, read_something(),
                )))
            landed = (await conn.execute(sa.insert(SOCIAL_PERCEPTION).values(
                network=network, item_id=item_id, person=person, units=list(units),
                origin=origin, outcome=outcome, calls=calls, at=at, reason=reason, faces=faces,
            ).returning(p.recorded_at))).scalar_one()
            if read:
                await tell_media(conn, media_changed, *_the_item(network, item_id))
            if first_read:
                await self._raise_reading(conn, network, item_id, landed)

    async def _raise_reading(
        self, conn: AsyncConnection, network: str, item_id: str, landed: datetime,
        *, unit: str | None = None,
    ) -> int:
        """Raise the item again under its own kind's rule. Return the copies raised."""
        emission = self._registration.emission if self._registration else DEFAULT_EMISSION_POLICY
        i, r = SOCIAL_ITEM.c, REGISTRY.c
        clock_now = sql_clock(conn, None)
        placements = sa.select(i.unit, i.graph_id, i.person, i.source_kind).join_from(
            SOCIAL_ITEM, REGISTRY, sa.and_(r.unit == i.unit, r.id == i.graph_id),
        ).where(
            i.network == network, i.item_id == item_id, i.state == "live", r.state == "live",
            r.kind == "item", r.table_name == SOCIAL_ITEM.name, graph_visible(SOCIAL_ITEM),
            ~social_item_hidden(i.network, i.item_id, at=clock_now),
            i.person.not_in(sorted(self._opted_out)),
        ).order_by(i.unit)
        if unit is not None:
            placements = placements.where(i.unit == unit)
        raised = 0
        for unit, graph_id, person, kind in await conn.execute(placements):
            if not self._is_on(unit) or not emission.stimulates(SOCIAL_ITEM.name, network, kind):
                continue
            await SqlGraphStimuli.append_in(conn, GraphStimulus(
                unit, "new_item", graph_id, landed, SOCIAL_ITEM.name, identity=person,
                occurrence="media_reading", platform=network, event_kind=kind,
            ))
            raised += 1
        return raised

    async def record_counts(
        self, *, network: str, items: Sequence[SocialItem], read_id: str | None,
    ) -> int:
        """Append changed known counts for recorded items only. An empty observation cannot
        establish a change.
        """
        carried = {i.item_id: i.counts for i in items if i.counts.known}
        if not carried:
            return 0
        i = SOCIAL_ITEM
        async with self._engine.begin() as conn:
            observed = (await conn.execute(
                sa.select(i.c.item_id, i.c.unit, i.c.person)
                .where(i.c.network == network, i.c.item_id.in_(sorted(carried))),
            )).all()
            written: set[str] = set()
            on = self._registration.scope.units_on() if self._registration else None
            for unit in {r.unit for r in observed if on is None or r.unit in on}:
                members = {r.item_id: r.person for r in observed if r.unit == unit}
                latest = await latest_counts(conn, [(network, key) for key in members], unit=unit)
                for item, counts in sorted(carried.items()):
                    if item not in members or not counts_changed(
                        counts, latest.get((network, item)),
                    ):
                        continue
                    await self._record_at(conn, SOCIAL_ITEM_COUNT, {
                        "network": network, "item_id": item, "likes": counts.likes,
                        "comments": counts.comments, "reposts": counts.reposts,
                        "likes_hidden": counts.likes_hidden is True, "read_id": read_id,
                    }, unit, members[item])
                    written.add(item)
        return len(written)


_ALL_COUNT_UNITS = object()


async def latest_counts(
    conn: Any, items: Sequence[tuple[str, str]],
    *, unit: object = _ALL_COUNT_UNITS,
) -> dict[tuple[str, str], RecordedCounts]:
    """Each of `items` (`(network, item_id)`) that has a `social_item_count`
    row → its latest unrevoked observation. The caller supplies items it may
    show or write for."""
    if not items:
        return {}
    c = SOCIAL_ITEM_COUNT
    scope = [] if unit is _ALL_COUNT_UNITS else [c.c.unit.is_not_distinct_from(unit)]
    rows = (await conn.execute(
        sa.select(
            c.c.network, c.c.item_id, c.c.likes, c.c.comments, c.c.reposts,
            c.c.likes_hidden, c.c.recorded_at,
        )
        .where(sa.tuple_(c.c.network, c.c.item_id).in_(sorted(set(items))),
               graph_visible(c), *scope)
        .distinct(c.c.network, c.c.item_id)
        .order_by(c.c.network, c.c.item_id, c.c.recorded_at.desc(), c.c.id.desc()),
    )).all()
    return {
        (r.network, r.item_id): RecordedCounts(
            likes=r.likes, comments=r.comments, reposts=r.reposts,
            likes_hidden=r.likes_hidden, read_at=r.recorded_at,
        )
        for r in rows
    }
