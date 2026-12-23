"""Rebuild a lesson or learned skill head's tally from the verdicts on its dependencies."""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.graph_stimuli import GraphStimulus
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    EDGE,
    GRAPH_DEED,
    INTENTION,
    INTENTION_VERDICT,
    LESSON_TALLY,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.cognitive_graph_store import RowData, SqlCognitiveGraph, visible_to_reads
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.memory.adapters.skill_reads import (
    RECOUNT,
    deed_revoked,
    loaded_answers,
    loads_a_skill,
)
from nora.memory.domain.deeds import parse_tool_call
from nora.memory.domain.skill_admission import LEARNED_PARTS, SKILL_PART, skill_content


def resting_verdict_paths(unit: str, claim_id: str | None = None) -> sa.Subquery:
    rest, serve = EDGE.alias("lesson_rest"), EDGE.alias("maintain_child")
    lesson, parent = CLAIM.c, INTENTION.c
    by_claim = (lesson.id == claim_id,) if claim_id is not None else ()
    direct = sa.select(
        rest.c.dst_id.label("claim_id"), rest.c.src_id.label("intention_id"),
        rest.c.id.label("rest_id"), sa.literal(None, type_=sa.Text).label("serve_id"),
    ).select_from(rest.join(CLAIM, sa.and_(
        lesson.unit == rest.c.unit, lesson.id == rest.c.dst_id,
    ))).where(
        rest.c.unit == unit, rest.c.type == "rests_on", rest.c.state == "live",
        lesson.part.in_(LEARNED_PARTS), visible_to_reads(rest), *by_claim,
    )
    rested = direct.cte("resting_on_lesson")
    indirect = sa.select(
        rested.c.claim_id, serve.c.src_id, rested.c.rest_id, serve.c.id,
    ).select_from(rested.join(
        INTENTION, sa.and_(parent.id == rested.c.intention_id, parent.unit == unit),
    ).join(serve, sa.and_(serve.c.unit == unit, serve.c.dst_id == parent.id))).where(
        parent.form == "maintain", serve.c.type == "serves", serve.c.state == "live",
        visible_to_reads(serve), visible_to_reads(INTENTION),
    )
    return direct.union_all(indirect).subquery()


async def rebuild_lessons_for_verdict(
    conn: AsyncConnection, graph: SqlCognitiveGraph,
    *, unit: str, intention_id: str, at: datetime,
) -> None:
    resting = resting_verdict_paths(unit)
    claims = tuple(await conn.scalars(sa.select(resting.c.claim_id).where(
        resting.c.intention_id == intention_id,
    ).distinct().order_by(resting.c.claim_id)))
    for claim_id in claims:
        await rebuild_lesson_tally(conn, graph, unit=unit, claim_id=claim_id, at=at)


def skills_to_recount(unit: str | None, now: datetime) -> sa.Select[str, str]:
    """Live learned skills with a pass since they were written and within the recount window that
    loaded a skill or served an intention, the only passes whose standing time can still change."""
    skill, d, o = CLAIM.c, GRAPH_DEED.c, NORA_PASS_OUTPUT.c
    loads = sa.exists().where(
        o.unit == d.unit, o.graph_id == sa.any_(d["items"]), o.output_kind == "tool_call",
        loads_a_skill(),
    )
    recent = sa.exists().where(
        d.unit == skill.unit, d.state == "live", sa.or_(d.intention_id.is_not(None), loads),
        sa.func.coalesce(d.occurred_at, d.asserted_at)
        >= sa.func.greatest(skill.asserted_at, now - RECOUNT),
    )
    return sa.select(skill.unit, skill.id).where(
        skill.part == SKILL_PART, skill.state == "live", visible_to_reads(CLAIM), recent,
        *((skill.unit == unit,) if unit is not None else ()),
    ).order_by(skill.unit, skill.id)


async def rebuild_skill_tallies(
    conn: AsyncConnection, graph: SqlCognitiveGraph, *, unit: str | None, at: datetime,
) -> None:
    """Re-tally the skills whose recent passes may have changed: an answer becomes support only once
    a day passes with no reply, which no row records, so the tick looks again while one may."""
    rows = (await conn.execute(skills_to_recount(unit, _clock(conn) or at))).all()
    for skill_unit, claim_id in rows:
        await rebuild_lesson_tally(conn, graph, unit=skill_unit, claim_id=claim_id, at=at)


async def rebuild_lesson_tally(
    conn: AsyncConnection, graph: SqlCognitiveGraph,
    *, unit: str, claim_id: str, at: datetime,
) -> None:
    c, v = CLAIM.c, INTENTION_VERDICT.c
    lesson = (await conn.execute(sa.select(CLAIM).where(
        c.unit == unit, c.id == claim_id, c.part.in_(LEARNED_PARTS), visible_to_reads(CLAIM),
    ).with_for_update())).mappings().one_or_none()
    if lesson is None:
        return
    resting = resting_verdict_paths(unit, claim_id)
    paths = (await conn.execute(sa.select(INTENTION_VERDICT, resting.c.rest_id,
                                          resting.c.serve_id).join(
        resting, resting.c.intention_id == v.intention_id,
    ).where(
        v.unit == unit,
        v.ending.in_(("achieved", "leaked")), visible_to_reads(INTENTION_VERDICT),
    ).order_by(v.ended_at, v.intention_id))).mappings().all()
    verdicts = tuple({path["intention_id"]: path for path in paths}.values())
    edge_ids = {path[key] for path in paths for key in ("rest_id", "serve_id") if path[key]}
    edges = (await conn.execute(sa.select(EDGE).where(
        EDGE.c.unit == unit, EDGE.c.id.in_(edge_ids), visible_to_reads(EDGE),
    ).order_by(EDGE.c.id))).mappings().all() if edge_ids else ()
    down: set[str] = set()
    loads = (0, 0)
    if lesson["part"] == SKILL_PART:
        down = await _source_down(conn, unit, lesson, resting)
        loads = await loaded_answers(conn, unit, lesson, resting, _clock(conn) or at)
    await _write(conn, graph, lesson, verdicts, edges, at, down, loads)


async def skill_tally_within(
    conn: AsyncConnection, unit: str, skill: RowData, now: datetime,
    admits: Callable[[sa.RowMapping], bool],
) -> tuple[int, int]:
    """A skill's support and contradiction from the verdicts and deeds `admits` alone, for a
    reader who may not be told of the rest; the stored tally counts them all, unmarked."""
    v = INTENTION_VERDICT.c
    resting = resting_verdict_paths(unit, skill["id"])
    rows = (await conn.execute(sa.select(
        v.intention_id, v.ending, v.origin_room, v.lineage, v.exposure,
    ).where(
        v.unit == unit, v.ending.in_(("achieved", "leaked")), visible_to_reads(INTENTION_VERDICT),
        v.intention_id.in_(sa.select(resting.c.intention_id)),
    ))).mappings().all()
    endings = {row["intention_id"]: row["ending"] for row in rows if admits(row)}
    down = await _source_down(conn, unit, skill, resting, admits)
    return _counts(endings, down, await loaded_answers(conn, unit, skill, resting, now, admits))


def _counts(
    endings: Mapping[str, str], down: set[str], loads: tuple[int, int],
) -> tuple[int, int]:
    """Support and contradiction from each resting intention's ending, the intentions that met an
    unavailable tool, and the passes that only loaded the skill."""
    support = sum(ending == "achieved" and id_ not in down for id_, ending in endings.items())
    return support + loads[0], len(endings) - support + loads[1] + len(down - endings.keys())


async def _source_down(
    conn: AsyncConnection, unit: str, skill: RowData, resting: sa.Subquery,
    admits: Callable[[sa.RowMapping], bool] = lambda deed: True,
) -> set[str]:
    """Intentions resting on the skill whose deeds found one of its tools unavailable."""
    content = skill_content(skill["content"])
    if content is None:
        return set()
    d, o = GRAPH_DEED.c, NORA_PASS_OUTPUT.c
    rows = (await conn.execute(sa.select(
        d.intention_id, o.content, d.origin_room, d.lineage, d.exposure,
    ).select_from(GRAPH_DEED.join(
        NORA_PASS_OUTPUT, sa.and_(o.unit == d.unit, o.graph_id == sa.any_(d["items"])),
    )).where(
        d.unit == unit, d.state == "live", o.output_kind == "tool_call", o.state == "live",
        d.intention_id.in_(sa.select(resting.c.intention_id)), visible_to_reads(GRAPH_DEED),
        visible_to_reads(NORA_PASS_OUTPUT), ~deed_revoked(),
    ))).mappings()
    down: set[str] = set()
    for row in rows:
        call = parse_tool_call(row["content"])
        if (call and call.get("tool") in content.tools and call.get("status") == "unavailable"
                and admits(row)):
            down.add(row["intention_id"])
    return down


def _clock(conn: AsyncConnection) -> datetime | None:
    sync = conn.sync_connection
    clock = sync.get_execution_options().get("semantic_clock") if sync is not None else None
    return clock() if clock is not None else None


async def _write(
    conn: AsyncConnection, graph: SqlCognitiveGraph, lesson: RowData,
    verdicts: Sequence[sa.RowMapping], edges: Sequence[sa.RowMapping], at: datetime,
    down: set[str], loads: tuple[int, int],
) -> None:
    unit, claim_id = lesson["unit"], lesson["id"]
    support, contradiction = _counts(
        {row["intention_id"]: row["ending"] for row in verdicts}, down, loads)
    row = LESSON_TALLY.c
    prior = (await conn.execute(sa.select(row.support, row.contradiction, row.asserted_at).where(
        row.unit == unit, row.claim_id == claim_id, visible_to_reads(LESSON_TALLY),
    ))).one_or_none()
    if prior is not None and (prior.support, prior.contradiction) == (support, contradiction):
        return
    asserted_at = _clock(conn) or (
        await conn.execute(sa.select(sa.func.clock_timestamp()))).scalar_one()
    if prior is not None:
        asserted_at = max(asserted_at, prior.asserted_at + timedelta(microseconds=1))
    evidence_at = verdicts[-1]["ended_at"] if verdicts else lesson["asserted_at"]
    planes = await graph.aggregate_planes(
        conn, LESSON_TALLY, unit=unit, key=(claim_id,), occurred_at=evidence_at,
        asserted_at=asserted_at, identities=lesson["identities"], room=lesson["origin_room"],
        inputs=(lesson, *verdicts, *edges), minimum="internal",
    )
    values = {**planes, "support": support, "contradiction": contradiction}
    stmt = insert(LESSON_TALLY).values(**values, claim_id=claim_id)
    await conn.execute(stmt.on_conflict_do_update(
        constraint="pk_lesson_tally", set_=values,
    ))
    if (
        lesson["state"] == "live" and contradiction > support
        and planes["exposure"] != "operator"
    ):
        await SqlGraphStimuli.append_in(conn, GraphStimulus(
            unit, "dependency", claim_id, at, "lesson_tally", room=lesson["origin_room"],
            occurrence=f"{support}:{contradiction}",
        ))
