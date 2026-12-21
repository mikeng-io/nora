"""Read current watches and write their outcomes in the same transaction."""

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import WATCH_TRIGGERED, GraphStimulus
from nora.infra.sql.cognitive_graph_schema import (
    EDGE,
    ENTITY,
    INTENTION,
    WATCH_READ,
    WATCH_RESULT,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.source_health import SqlSourceHealthLog
from nora.memory.app.watches import Scalar, WatchAttempt, WatchChange, WatchKey
from nora.memory.domain.admission_proposals import SourceReference


async def raise_watch_changed(
    conn: AsyncConnection, *, unit: str, graph_id: str, at: datetime, room: str | None,
    triggered: bool = False,
) -> None:
    """Raise the watched-source-changed stimulus for one watch result; it only rides along when
    the watching intention has a condition delivery trigger."""
    await SqlGraphStimuli.append_in(
        conn,
        GraphStimulus(
            unit, "watched_source_changed", graph_id, at, WATCH_RESULT.name, room=room,
            event_kind=WATCH_TRIGGERED if triggered else None,
        ),
    )


class SqlWatchResults:
    def __init__(self, engine: AsyncEngine, registration: SqlItemRegistration) -> None:
        self._engine = engine
        self._registration = registration
        self._health = SqlSourceHealthLog(engine, registration=registration)

    @asynccontextmanager
    async def next(
        self, kind: str, after: WatchKey | None, unit: str | None = None,
    ) -> AsyncIterator[WatchAttempt | None]:
        e, i, target = EDGE.c, INTENTION.c, ENTITY.c
        order = (e.unit, e.id)
        triggered = sa.func.coalesce(i.trigger["kind"].astext == "condition", False)
        stmt = (
            sa.select(
                EDGE, target.source_ref_kind, target.source_ref_value,
                triggered.label("triggered"),
            )
            .select_from(
                INTENTION.join(EDGE, (e.src_id == i.id) & (e.unit == i.unit)).join(
                    ENTITY, (target.id == e.dst_id) & (target.unit == e.unit)
                )
            )
            .where(
                *((e.unit == unit,) if unit is not None else ()),
                e.type == "watches",
                e.state == "live",
                # Achieve and maintain alike: a watch reads while its intention is open.
                i.state == "open",
                target.state == "admitted",
                target.source_ref_kind == kind,
                visible_to_reads(INTENTION), visible_to_reads(EDGE), visible_to_reads(ENTITY),
            )
            .order_by(*order)
            .limit(1)
            .with_for_update(of=(INTENTION, EDGE), skip_locked=True)
        )
        async with self._engine.begin() as conn:
            row = None
            if after is not None:
                row = (
                    (
                        await conn.execute(
                            stmt.where(sa.tuple_(*order) > sa.tuple_(*after)),
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            if row is None:
                row = (await conn.execute(stmt)).mappings().one_or_none()
            yield _Attempt(conn, self._registration, self._health, row) if row is not None else None


class _Attempt:
    def __init__(
        self,
        conn: AsyncConnection,
        registration: SqlItemRegistration,
        health: SqlSourceHealthLog,
        row: sa.RowMapping,
    ) -> None:
        self._conn = conn
        self._registration = registration
        self._health = health
        self._row = row

    @property
    def key(self) -> WatchKey:
        return self._row["unit"], self._row["id"]

    @property
    def reference(self) -> SourceReference:
        return SourceReference(self._row["source_ref_kind"], self._row["source_ref_value"])

    async def seen(self) -> Mapping[str, str] | None:
        unit, edge = self.key
        read = WATCH_READ.c
        rows = await self._conn.execute(
            sa.select(read.record_key, read.content_hash)
            .where(read.unit == unit, read.watch_edge == edge)
        )
        return dict(rows.tuples().all()) or None

    async def failed(self, at: datetime) -> None:
        await self._poll(at, "error")

    async def _poll(self, at: datetime, outcome: str) -> None:
        # Every read's outcome, scoped to the watched entity: a trigger on it is unknown until a
        # read succeeded, and again whenever the newest one failed.
        await self._health.record_in(
            self._conn,
            source=f"watch.{self.reference.kind}",
            scope=self._row["dst_id"],
            event="poll",
            outcome=outcome,
            at_ms=int(at.timestamp() * 1000),
            units=(self._row["unit"],),
        )

    async def record(
        self, state: Mapping[str, str], changes: Sequence[WatchChange], at: datetime,
        records: Mapping[str, Mapping[str, Scalar]],
    ) -> None:
        unit, edge = self.key
        row = self._row
        read = WATCH_READ.c
        keys = [change.key for change in changes if change.key is not None]
        prior: dict[str, Any] = dict((await self._conn.execute(
            sa.select(read.record_key, read.record).where(
                read.unit == unit, read.watch_edge == edge, read.record_key.in_(keys),
            )
        )).tuples().all()) if keys else {}
        # A key that drops out of the latest read keeps its digest, so its return is no news.
        upsert = insert(WATCH_READ).values([
            {"unit": unit, "watch_edge": edge, "record_key": key, "content_hash": digest,
             "record": records.get(key)}
            for key, digest in state.items()
        ])
        await self._conn.execute(upsert.on_conflict_do_update(
            index_elements=("unit", "watch_edge", "record_key"),
            set_={"content_hash": upsert.excluded.content_hash, "record": upsert.excluded.record},
        ))
        await self._poll(at, "ok")
        for change in changes:
            planes = await self._registration.planes(
                self._conn,
                WATCH_RESULT,
                unit=unit,
                occurred_at=at,
                own=True,
            )
            planes.update({name: row[name] for name in ("origin_room", "identities", "lineage")})
            planes["exposure"] = "operator" if row["exposure"] == "operator" else "internal"
            await self._conn.execute(
                sa.insert(WATCH_RESULT).values(
                    **planes,
                    watch_edge=edge,
                    content_hash=change.digest,
                    record_key=change.key,
                    record=change.record,
                    prior=prior.get(change.key) if change.key is not None else None,
                )
            )
            await raise_watch_changed(
                self._conn, unit=unit, graph_id=planes["graph_id"], at=at,
                room=row["origin_room"], triggered=row["triggered"],
            )
