"""Record presence events as items and cite them from the episodes they bound."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_registration import (
    InputScope,
    aggregate_graph_id,
    identities_column,
    inherited_scope,
)
from nora.domain.graph_stimuli import EmissionPolicy, GraphStimulus
from nora.domain.lineage import Lineage
from nora.domain.presence_events import (
    MemberState,
    PresenceEvent,
    coverage_healthy,
    proof_interval,
)
from nora.domain.rollup import HealthRow, lineage_json, presence_lineage
from nora.infra.sql.cognitive_graph_schema import EDGE, PRESENCE_EVENT, REGISTRY
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.fix_admission import admitted_fix
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.graph_stimuli import SqlGraphStimuli, queue_replay_input
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.schema import PRESENCE_FIXES, ROLLUP_COLOCATION, SOURCE_HEALTH

E = PRESENCE_EVENT.c
_EPISODE_EVENTS = {
    "presence_stays": ("stay_began", "stay_ended"),
    "presence_trips": ("trip_began", "trip_ended"),
}
_EDGE_PLANES = (
    "origin_room", "exposure", "lineage", "occurred_at", "asserted_at",
)


def presence_scope(subject: str) -> dict[str, Any]:
    """The scope a computed stay or trip of `subject` carries (`AggregateWrites`)."""
    scope = inherited_scope(
        (InputScope("location", Lineage()),),
        build_lineage=Lineage.from_json(lineage_json(presence_lineage(subject))),
        minimum="location",
    )
    return {
        "exposure": scope.exposure,
        "lineage": scope.lineage.to_json(),
    }


async def _proof(
    conn: AsyncConnection, event: PresenceEvent, *, observed_ms: int, gap_ms: int,
) -> tuple[tuple[int, int], bool]:
    f, h, m = PRESENCE_FIXES.c, SOURCE_HEALTH.c, PRESENCE_MEMBER_STATE.c
    clocked = sql_clock(conn, None) is not None
    # The fold's own admission and read: fixes of this person, from every circle.
    person = (
        f.person_id == event.person_id, admitted_fix(), graph_visible(PRESENCE_FIXES),
        *((f.ts <= observed_ms, f.recorded_at <= observed_ms) if clocked else ()),
    )
    previous = await conn.scalar(sa.select(sa.func.max(f.ts)).where(*person, f.ts < event.at_ts))
    following = await conn.scalar(sa.select(sa.func.min(f.ts)).where(*person, f.ts > event.at_ts))
    low, high = proof_interval(
        event.kind, event.at_ts, previous_fix=previous, next_fix=following,
    )
    # An unclocked fold may still carry the initial, non-calendar watermark.
    observed_at = datetime.fromtimestamp(observed_ms / 1000, UTC) if clocked else None
    polls = [
        HealthRow("presence", row.scope, "poll", row.outcome, row.at_ms)
        for row in await conn.execute(sa.select(h.scope, h.outcome, h.at_ms).where(
            h.source == "presence", h.event == "poll", h.scope == event.circle_id,
            h.at_ms.between(low - gap_ms, min(high + gap_ms, observed_ms)),
            *((h.recorded_at <= observed_at,) if clocked else ()),
            graph_visible(SOURCE_HEALTH),
        ).distinct())
    ]
    member = sa.select(m.state, m.at_ms).where(
        m.circle_id == event.circle_id, m.person_id == event.person_id,
        *((m.at_ms <= observed_ms, m.recorded_at <= observed_at) if clocked else ()),
    )
    entering = member.where(m.at_ms <= low).order_by(m.at_ms.desc(), m.id.desc()).limit(1)
    states = [
        MemberState(row.state, row.at_ms)
        for query in (entering, member.where(m.at_ms > low, m.at_ms <= high))
        for row in await conn.execute(query)
    ]
    healthy = coverage_healthy(
        polls, states, circle=event.circle_id, interval=(low, high),
        observed_ms=observed_ms, gap_ms=gap_ms,
    )
    return (low, high), healthy


async def raise_presence_stimulus(
    conn: AsyncConnection, *, unit: str, graph_id: str, at: datetime,
    subject_id: str, kind: str, emission: EmissionPolicy,
) -> bool:
    """Raise the presence-change stimulus for one proved presence event the policy admits."""
    if not emission.stimulates(PRESENCE_EVENT.name, event_kind=kind):
        return False
    await SqlGraphStimuli.append_in(conn, GraphStimulus(
        unit, "presence_change", graph_id, at, PRESENCE_EVENT.name,
        identity=subject_id, cues=(kind,), event_kind=kind,
    ))
    return True


async def record_presence_events(
    conn: AsyncConnection, registration: SqlItemRegistration,
    events: Sequence[PresenceEvent], *, observed_ms: int, gap_ms: int, stimulate: bool,
    eligible_ms: int | None = None,
) -> None:
    """Record each event once per observing unit of its person. A healthy event raises a
    presence change when `stimulate` (live) and is a replay input either way; an
    unproved one raises nothing."""
    units = {s: await registration.scope.person_units(s) for s in {e.subject_id for e in events}}
    for event in events:
        if not units[event.subject_id]:
            continue
        (low, high), healthy = await _proof(conn, event, observed_ms=observed_ms, gap_ms=gap_ms)
        at = datetime.fromtimestamp(event.at_ts / 1000, UTC)
        stim_at = at if eligible_ms is None else datetime.fromtimestamp(eligible_ms / 1000, UTC)
        for unit in units[event.subject_id]:
            exists = await conn.scalar(sa.select(E.graph_id).where(
                E.unit == unit, E.subject_id == event.subject_id, E.event == event.kind,
                E.episode_ts == event.episode_ts,
            ))
            if exists is not None:
                continue
            planes = await registration.planes(
                conn, PRESENCE_EVENT, unit=unit, occurred_at=at,
                identities=(event.subject_id,),
                key=(event.subject_id, event.kind, event.episode_ts), stimulate=False,
            )
            planes.update(presence_scope(event.subject_id))
            await conn.execute(sa.insert(PRESENCE_EVENT).values(
                **planes, subject_id=event.subject_id, person_id=event.person_id,
                circle_id=event.circle_id, event=event.kind, episode_ts=event.episode_ts,
                at_ts=event.at_ts, source_healthy=healthy, proof_from_ts=low, proof_to_ts=high,
            ))
            graph_id = planes["graph_id"]
            if not healthy:
                continue
            if stimulate:
                await raise_presence_stimulus(
                    conn, unit=unit, graph_id=graph_id, at=stim_at,
                    subject_id=event.subject_id, kind=event.kind,
                    emission=registration.emission,
                )
            elif registration.emission.stimulates(PRESENCE_EVENT.name, event_kind=event.kind):
                await queue_replay_input(conn, GraphStimulus(
                    unit, "presence_change", graph_id, stim_at, PRESENCE_EVENT.name,
                ))


async def cite_episode_events(
    conn: AsyncConnection, table: sa.Table, *, build: int, subject: str,
    starts: Iterable[int],
) -> None:
    """Each registered copy of `subject`'s stays or trips starting at `starts`
    cites the presence events that bound it."""
    starts = sorted(set(starts))
    if not starts:
        return
    t = table.c
    episodes = (await conn.execute(sa.select(table).where(
        t.build_id == build, t.subject_id == subject, t.started_ts.in_(starts),
        t.state == "live", t.graph_id.is_not(None), graph_visible(table),
    ))).mappings().all()
    events = (await conn.execute(sa.select(E.unit, E.graph_id, E.episode_ts).where(
        E.subject_id == subject, E.event.in_(_EPISODE_EVENTS[table.name]),
        E.episode_ts.in_(starts), E.graph_id.is_not(None), graph_visible(PRESENCE_EVENT),
    ))).all()
    await write_citations(conn, [
        (episode, event.graph_id) for episode in episodes for event in events
        if event.unit == episode["unit"] and event.episode_ts == episode["started_ts"]
    ], table=table, writer="SqlMobilityStore")


async def cite_colocation_events(conn: AsyncConnection, *, build: int, unit: str) -> None:
    """Each live co-location of `unit` not yet citing anything cites the
    arrivals of its members' stays that overlap it, the open one included."""
    c = ROLLUP_COLOCATION.c
    cited = sa.exists().where(EDGE.c.unit == c.unit, EDGE.c.src_id == c.graph_id,
                              EDGE.c.type == "cites", graph_visible(EDGE))
    rows = (await conn.execute(sa.select(ROLLUP_COLOCATION).where(
        c.build_id == build, c.unit == unit, c.state == "live", c.graph_id.is_not(None), ~cited,
        graph_visible(ROLLUP_COLOCATION),
    ))).mappings().all()
    ended = PRESENCE_EVENT.alias("ended")
    pairs: list[tuple[Mapping[Any, Any], str]] = []
    for row in rows:
        left_before = sa.exists().where(
            ended.c.unit == E.unit, ended.c.subject_id == E.subject_id,
            ended.c.event == "stay_ended", ended.c.episode_ts == E.episode_ts,
            ended.c.at_ts < row["valid_from_ms"], graph_visible(ended),
        )
        arrivals = await conn.scalars(sa.select(E.graph_id).where(
            E.unit == unit, E.subject_id.in_(list(row["persons"])), E.event == "stay_began",
            E.episode_ts <= row["valid_to_ms"], E.graph_id.is_not(None), ~left_before,
            graph_visible(PRESENCE_EVENT),
        ))
        pairs.extend((row, graph_id) for graph_id in arrivals)
    await write_citations(conn, pairs, table=ROLLUP_COLOCATION, writer="SqlRollupStore")


async def write_citations(
    conn: AsyncConnection, pairs: Sequence[tuple[Mapping[Any, Any], str]], *,
    table: sa.Table, writer: str,
) -> None:
    """A computed `cites` edge from each registered row to an item, once."""
    people = identities_column(table.name)
    edges = [
        {
            **{key: source[key] for key in _EDGE_PLANES},
            "identities": source[people],
            "id": aggregate_graph_id("presence_cites", (source["graph_id"], target), None),
            "unit": source["unit"], "kind": "edge", "basis": "computed", "state": "live",
            "type": "cites", "src_id": source["graph_id"], "dst_id": target, "writer": writer,
        }
        for source, target in pairs
    ]
    if not edges:
        return
    await conn.execute(insert(REGISTRY).values([
        {"id": edge["id"], "unit": edge["unit"], "kind": "edge", "table_name": "edge"}
        for edge in edges
    ]).on_conflict_do_nothing())
    await conn.execute(insert(EDGE).values(edges).on_conflict_do_nothing())
