"""One operational receipt per observation, with settled changes in the same transaction."""

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.activity import (
    MAX_GAP_MS,
    MILESTONES_PER_HOUR,
    ActivityObservation,
    Event,
    Session,
    fold,
)
from nora.domain.activity_emission import disposition
from nora.domain.lineage import PLAY, ROW, Lineage, LineageEntry
from nora.domain.source_coverage import CoverageReference, judge
from nora.infra.sql.activity_schema import COPLAY, EVENT, HEAD, MILESTONES, SESSION
from nora.infra.sql.cognitive_graph_schema import EDGE, INTENTION
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph, pointer_id, visible_to_reads
from nora.infra.sql.item_registration import ItemPointers, SqlItemRegistration, raise_item_stimulus
from nora.infra.sql.presence_events import write_citations
from nora.infra.sql.source_coverage import coverage_rows, epoch_millis
from nora.infra.sql.source_health import SqlSourceHealthLog


def digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def instant(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, UTC)


def reference(
    source: str,
    account_key: str,
    start: int,
    end: int,
    now: datetime,
) -> CoverageReference:
    return CoverageReference(
        "activity",
        (("activity." + source, account_key),),
        start,
        end,
        epoch_millis(now),
        epoch_millis(now),
        MAX_GAP_MS,
    )


async def _promote(
    conn: AsyncConnection,
    unit: str,
    person: str,
    key: str,
    at: datetime,
    kind: str,
) -> bool:
    s = SESSION.c
    same = (s.unit == unit, s.activity_key == key, s.state == "live", visible_to_reads(SESSION))
    seen = sa.exists().where(*same, s.person_id == person, s.valid_from >= at - timedelta(days=30))
    together = sa.exists().where(*same, s.person_id != person, s.valid_to.is_(None))
    e, i = EDGE.c, INTENTION.c
    targets = (
        pointer_id(unit, "identity", person),
        pointer_id(unit, "source", json.dumps(("activity", key))),
    )
    watched = sa.exists().where(
        e.unit == unit,
        e.type.in_(("watches", "about")),
        e.state == "live",
        e.dst_id.in_(targets),
        i.unit == unit,
        i.id == e.src_id,
        i.state == "open",
        visible_to_reads(INTENTION),
        visible_to_reads(EDGE),
    )
    known, shared, bound = (await conn.execute(sa.select(seen, together, watched))).one()
    return (
        disposition(
            "session_began",
            novel=kind == "playing" and not known,
            together=shared and kind in ("playing", "voice"),
            watched=bound,
        )
        == "ordinary"
    )


class SqlActivityStore:
    def __init__(self, engine: AsyncEngine, registration: SqlItemRegistration):
        self.engine = engine
        self.registration = registration
        self._graph = SqlCognitiveGraph(engine)
        self._health = SqlSourceHealthLog(engine, registration=registration)

    async def record(self, observation: ActivityObservation) -> None:
        o = observation
        scope = self.registration.scope
        person = await scope.person_id(o.source, o.account_id)
        if not person or not (units := sorted(await scope.person_units(person))):
            return
        account = digest(o.source, o.account_id, person)
        async with self.engine.begin() as conn:
            # Serialize admission across all of one person's sources, including first insert.
            await conn.execute(
                sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtext("activity:" + person)))
            )
            now = self.registration.semantic_now() or datetime.now(UTC)
            stamp = epoch_millis(o.observed_at)
            await self._health.record_in(
                conn,
                source="activity." + o.source,
                scope=account,
                event="poll",
                outcome="ok" if o.visibility == "observed" else o.visibility,
                at_ms=stamp,
                recorded_at=instant(epoch_millis(now)),
                units=units,
            )
            if o.visibility == "observed" and o.milestones:
                await self._milestones(conn, o, person, units, now)
            h = HEAD.c
            previous = (
                (
                    await conn.execute(
                        sa.select(HEAD).where(
                            h.person_id == person,
                            h.source == o.source,
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            if previous and previous["observed_at"] >= o.observed_at:
                return
            sessions = []
            if previous and previous["account_key"] == account and previous["units"] == units:
                sessions = [Session(**row) for row in previous["sessions"]]
            if o.visibility != "observed" or (
                previous and stamp - epoch_millis(previous["observed_at"]) > MAX_GAP_MS
            ):
                # Unknown time counts towards neither the duration floor nor a confirmed drop.
                sessions = [s for s in sessions if s.settled]
                for session in sessions:
                    session.missing = None
            activities = o.activities if o.visibility == "observed" else ()
            if o.visibility == "observed":
                for event, session in fold(sessions, activities, stamp):
                    key = digest(session.kind, session.key)
                    for unit in units:
                        await self._boundary(
                            conn, unit, person, account, o.source, key, session, event, now
                        )
            values = {
                "account_key": account,
                "units": units,
                "observed_at": o.observed_at,
                "availability": o.availability if o.visibility == "observed" else "unknown",
                "visibility": o.visibility,
                "activities": [asdict(a) for a in activities],
                "sessions": [asdict(s) for s in sessions],
            }
            await conn.execute(
                insert(HEAD)
                .values(person_id=person, source=o.source, **values)
                .on_conflict_do_update(index_elements=[h.person_id, h.source], set_=values)
            )

    async def _milestones(
        self,
        conn: AsyncConnection,
        o: ActivityObservation,
        person: str,
        units: list[str],
        now: datetime,
    ) -> None:
        m = MILESTONES.c
        count = await conn.scalar(
            sa.select(sa.func.count()).where(
                m.person_id == person, m.admitted_at > now - timedelta(hours=1)
            )
        )
        remaining = MILESTONES_PER_HOUR - int(count or 0)
        for item in o.milestones:
            if remaining <= 0:
                break
            if not item.native_event_id.strip() or not item.kind.strip():
                continue
            identity = digest(o.source, o.account_id, item.kind, item.native_event_id)
            admitted = await conn.scalar(
                insert(MILESTONES)
                .values(
                    event_key=identity,
                    person_id=person,
                    admitted_at=now,
                )
                .on_conflict_do_nothing()
                .returning(m.event_key)
            )
            if admitted:
                remaining -= 1
                for unit in units:
                    await self._event(
                        conn,
                        unit,
                        person,
                        o.source,
                        item.kind,
                        item.title,
                        digest(item.kind, item.title.casefold()),
                        "milestone",
                        (identity,),
                        o.observed_at,
                        now,
                    )

    async def _event(
        self,
        conn: AsyncConnection,
        unit: str,
        person: str,
        source: str,
        activity: str,
        title: str,
        key: str,
        event: Event,
        identity: tuple[Any, ...],
        at: datetime,
        now: datetime,
    ) -> str:
        emit = (
            await _promote(conn, unit, person, key, at, activity)
            if event == "session_began"
            else disposition(event) == "ordinary"
        )
        planes = await self.registration.planes(
            conn,
            EVENT,
            unit=unit,
            occurred_at=at,
            asserted_at=now,
            identities=(person,),
            key=(event, *identity),
            stimulate=False,
            source_key=("activity", key),
        )
        lineage = Lineage.of({ROW: (LineageEntry(PLAY, person),)})
        await conn.execute(
            sa.insert(EVENT).values(
                **planes,
                person_id=person,
                source=source,
                activity=activity,
                title=title,
                activity_key=key,
                event=event,
                stimulates=emit,
                lineage=lineage.to_json(),
            )
        )
        graph_id = str(planes["graph_id"])
        if emit:
            await raise_item_stimulus(
                conn, EVENT.name, unit=unit, graph_id=graph_id, at=now, identity=person
            )
        return graph_id

    async def _boundary(
        self,
        conn: AsyncConnection,
        unit: str,
        person: str,
        account: str,
        source: str,
        key: str,
        session: Session,
        event: Event,
        now: datetime,
    ) -> None:
        start = instant(session.start)
        end = instant(session.missing) if session.missing is not None else None
        identity = (account, key, session.start)
        graph_id = await self._event(
            conn,
            unit,
            person,
            source,
            session.kind,
            session.title,
            key,
            event,
            identity,
            end or start,
            now,
        )
        proof = reference(source, account, session.start, session.missing or session.last, now)
        proof = judge(proof, await coverage_rows(conn, proof, unit=unit))
        stmt: sa.Insert | sa.Update
        if end is None:
            planes = await self._graph.aggregate_planes(
                conn,
                SESSION,
                unit=unit,
                key=identity,
                occurred_at=start,
                asserted_at=now,
                identities=(person,),
                revisions=self.registration.revisions(),
                build_lineage=Lineage.of({ROW: (LineageEntry(PLAY, person),)}).to_json(),
            )
            await self.registration.scope.write_about_in(
                conn,
                (
                    ItemPointers(
                        planes["graph_id"],
                        unit,
                        (person,),
                        None,
                        start,
                        now,
                        source_key=json.dumps(("activity", key)),
                    ),
                ),
            )
            planes["valid_from"] = start
            stmt = sa.insert(SESSION).values(
                **planes,
                activity=session.kind,
                title=session.title,
                activity_key=key,
                source=source,
                person_id=person,
                begin_event=graph_id,
                coverage=proof.to_json(),
            )
        else:
            s = SESSION.c
            stmt = (
                sa.update(SESSION)
                .where(
                    s.unit == unit,
                    s.person_id == person,
                    s.source == source,
                    s.activity_key == key,
                    s.valid_from == start,
                    s.state == "live",
                    visible_to_reads(SESSION),
                )
                .values(valid_to=end, end_event=graph_id, coverage=proof.to_json())
            )
        row = (await conn.execute(stmt.returning(SESSION))).mappings().one_or_none()
        if row is None:
            return
        await write_citations(conn, [(row, graph_id)], table=SESSION, writer="SqlActivityStore")
        if end and session.kind in ("playing", "voice") and proof.state == "covered":
            await self._coplay(conn, row, now)

    async def _coplay(self, conn: AsyncConnection, row: sa.RowMapping, now: datetime) -> None:
        s = SESSION.c
        peers = (
            await conn.execute(
                sa.select(SESSION).where(
                    s.unit == row["unit"],
                    s.activity_key == row["activity_key"],
                    s.person_id != row["person_id"],
                    s.valid_from < row["valid_to"],
                    s.valid_to > row["valid_from"],
                    s.state == "live",
                    visible_to_reads(SESSION),
                )
            )
        ).mappings()
        for peer in peers:
            if peer["coverage"]["state"] != "covered":
                continue
            start = max(row["valid_from"], peer["valid_from"])
            end = min(row["valid_to"], peer["valid_to"])
            planes = await self._graph.aggregate_planes(
                conn,
                COPLAY,
                unit=row["unit"],
                key=tuple(sorted((row["graph_id"], peer["graph_id"]))),
                occurred_at=start,
                asserted_at=now,
                interval=(start, end),
                inputs=(row, peer),
                identities=(row["person_id"], peer["person_id"]),
                revisions=self.registration.revisions(),
            )
            await conn.execute(
                sa.insert(COPLAY).values(
                    **planes,
                    title=row["title"],
                    activity=row["activity"],
                    activity_key=row["activity_key"],
                    coverage=[row["coverage"], peer["coverage"]],
                )
            )
            await write_citations(
                conn,
                [
                    (planes, subject[field])
                    for subject in (row, peer)
                    for field in ("begin_event", "end_event")
                ],
                table=COPLAY,
                writer="SqlActivityStore",
            )
