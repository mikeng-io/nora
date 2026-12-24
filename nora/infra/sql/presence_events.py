"""Record presence events as items and cite them from the episodes they bound."""

from __future__ import annotations

from collections import defaultdict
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
from nora.domain.mobility import CHUNK_GAP_MS
from nora.domain.presence_events import (
    MemberState,
    PresenceEvent,
    coverage_healthy,
    is_news,
    proof_interval,
)
from nora.domain.rollup import lineage_json, presence_lineage
from nora.domain.source_coverage import CoverageReference, concluded
from nora.infra.sql.cognitive_graph_schema import EDGE, PRESENCE_EVENT, REGISTRY
from nora.infra.sql.engine import sql_clock
from nora.infra.sql.fix_admission import admitted_fix
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.graph_stimuli import SqlGraphStimuli, queue_replay_input
from nora.infra.sql.item_registration import SqlItemRegistration
from nora.infra.sql.presence_event_schema import PRESENCE_MEMBER_STATE
from nora.infra.sql.schema import PRESENCE_FIXES, ROLLUP_COLOCATION, SOURCE_HEALTH
from nora.infra.sql.source_coverage import coverage_rows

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
) -> CoverageReference:
    f = PRESENCE_FIXES.c
    now = sql_clock(conn, None)
    # The fold's own admission and read: fixes of this person, from every circle.
    person = (
        f.person_id == event.person_id, admitted_fix(), graph_visible(PRESENCE_FIXES),
        *((f.ts <= observed_ms, f.recorded_at <= observed_ms) if now is not None else ()),
    )
    previous = await conn.scalar(sa.select(sa.func.max(f.ts)).where(*person, f.ts < event.at_ts))
    following = await conn.scalar(sa.select(sa.func.min(f.ts)).where(*person, f.ts > event.at_ts))
    low, high = proof_interval(
        event.kind, event.at_ts, previous_fix=previous, next_fix=following,
    )
    # An unclocked fold may still carry the initial, non-calendar watermark, so what it
    # could read is bounded by the read itself.
    recorded_ms = observed_ms if now is not None else await _known_by(
        conn, event, low - gap_ms, min(high + gap_ms, observed_ms))
    return await prove_presence(conn, CoverageReference(
        "presence_event", (("presence", event.circle_id),), low, high,
        observed_ms=observed_ms, recorded_ms=recorded_ms, max_gap_ms=gap_ms,
    ), person_id=event.person_id)


async def _known_by(conn: AsyncConnection, event: PresenceEvent, start: int, end: int) -> int:
    """This read's watermark. A writer's clock may run ahead of the database's."""
    h, m = SOURCE_HEALTH.c, PRESENCE_MEMBER_STATE.c
    newest = sa.func.greatest(
        sa.func.clock_timestamp(),
        sa.select(sa.func.max(h.recorded_at)).where(
            h.source == "presence", h.scope == event.circle_id, h.at_ms.between(start, end),
        ).scalar_subquery(),
        sa.select(sa.func.max(m.recorded_at)).where(
            m.circle_id == event.circle_id, m.person_id == event.person_id, m.at_ms <= end,
        ).scalar_subquery(),
    )
    return int((await conn.execute(sa.select(sa.cast(
        sa.func.ceil(sa.extract("epoch", newest) * 1000), sa.BigInteger,
    )))).scalar_one())


async def prove_presence(
    conn: AsyncConnection, reference: CoverageReference, *, person_id: str,
) -> CoverageReference:
    """Test a boundary's interval: the circle polled and the person was locatable. The
    proof is the collector's own, made before the event is placed in any unit."""
    if reference.to_ms - reference.from_ms > CHUNK_GAP_MS:
        return concluded(reference, (), covered=False)
    m = PRESENCE_MEMBER_STATE.c
    (_, circle), = reference.sources
    rows = await coverage_rows(conn, reference, unit=None)
    member = sa.select(m.state, m.at_ms).where(
        m.circle_id == circle, m.person_id == person_id, m.at_ms <= reference.observed_ms,
        m.recorded_at <= datetime.fromtimestamp(reference.recorded_ms / 1000, UTC),
    )
    entering = member.where(m.at_ms <= reference.from_ms).order_by(
        m.at_ms.desc(), m.id.desc()).limit(1)
    inside = member.where(m.at_ms > reference.from_ms, m.at_ms <= reference.to_ms)
    held = [*await conn.execute(entering), *await conn.execute(inside)]
    states = [MemberState(row.state, row.at_ms) for row in held]
    return concluded(reference, rows, covered=coverage_healthy(
        rows, states, circle=circle, interval=(reference.from_ms, reference.to_ms),
        observed_ms=reference.observed_ms, gap_ms=reference.max_gap_ms,
    ))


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
    presence change when `stimulate` (live) and it is news, and is a replay input when
    not; an unproved one raises nothing."""
    units = {s: await registration.scope.person_units(s) for s in {e.subject_id for e in events}}
    for event in events:
        recorded = set(await conn.scalars(sa.select(E.unit).where(
            E.unit.in_(units[event.subject_id]), E.subject_id == event.subject_id,
            E.event == event.kind, E.episode_ts == event.episode_ts,
        )))
        missing = [unit for unit in units[event.subject_id] if unit not in recorded]
        if not missing:
            continue
        proof = await _proof(conn, event, observed_ms=observed_ms, gap_ms=gap_ms)
        healthy = proof.state == "covered"
        at = datetime.fromtimestamp(event.at_ts / 1000, UTC)
        stim_at = at if eligible_ms is None else datetime.fromtimestamp(eligible_ms / 1000, UTC)
        for unit in missing:
            planes = await registration.planes(
                conn, PRESENCE_EVENT, unit=unit, occurred_at=at,
                identities=(event.subject_id,),
                key=(event.subject_id, event.kind, event.episode_ts), stimulate=False,
            )
            planes.update(presence_scope(event.subject_id))
            await conn.execute(sa.insert(PRESENCE_EVENT).values(
                **planes, subject_id=event.subject_id, person_id=event.person_id,
                circle_id=event.circle_id, event=event.kind, episode_ts=event.episode_ts,
                at_ts=event.at_ts, source_healthy=healthy, proof_from_ts=proof.from_ms,
                proof_to_ts=proof.to_ms, coverage=proof.to_json(),
            ))
            graph_id = planes["graph_id"]
            if not healthy:
                continue
            if stimulate and is_news(event, observed_ms=observed_ms):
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
    # One array, not a parameter for each episode: Postgres takes 32,767 in a statement.
    wanted = sa.any_(sa.literal(starts, sa.ARRAY(sa.BigInteger)))
    episodes = (await conn.execute(sa.select(table).where(
        t.build_id == build, t.subject_id == subject, t.started_ts == wanted,
        t.state == "live", t.graph_id.is_not(None), graph_visible(table),
    ))).mappings().all()
    events = (await conn.execute(sa.select(E.unit, E.graph_id, E.episode_ts).where(
        E.subject_id == subject, E.event.in_(_EPISODE_EVENTS[table.name]),
        E.episode_ts == wanted, E.graph_id.is_not(None), graph_visible(PRESENCE_EVENT),
    ))).all()
    bounds: defaultdict[tuple[str, int], list[str]] = defaultdict(list)
    for event in events:
        bounds[event.unit, event.episode_ts].append(event.graph_id)
    await write_citations(conn, [
        (episode, graph_id) for episode in episodes
        for graph_id in bounds.get((episode["unit"], episode["started_ts"]), ())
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
    # Rows go as separate parameter sets: a rebuild cites more than one statement can bind.
    await conn.execute(insert(REGISTRY).on_conflict_do_nothing(), [
        {"id": edge["id"], "unit": edge["unit"], "kind": "edge", "table_name": "edge"}
        for edge in edges
    ])
    await conn.execute(insert(EDGE).on_conflict_do_nothing(), edges)
