"""Read what admission checks a learned skill against: its unit's skills and its cited deeds."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    GRAPH_DEED,
    INTENTION,
    INTENTION_VERDICT,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.cognitive_graph_store import visible_to_reads
from nora.infra.sql.schema import MESSAGES, TAG_TRACE
from nora.memory.domain.deeds import parse_tool_call
from nora.memory.domain.skill_admission import (
    SKILL_PART,
    SKILLS_TOOL,
    DeedCall,
    DeedRecord,
    SkillInventory,
    call_addresses,
    is_ok,
    skill_content,
)

#: How long an answer must stand without a member replying to it before it counts as having worked.
STANDING = timedelta(days=1)
#: How far back the tick re-counts a skill's tally from: past a standing day, plus a day for a
#: tick that came late. An older load is still counted whenever a newer one triggers a recount.
RECOUNT = 2 * STANDING

Standing = Literal["none", "replied", "young", "stood"]
#: Whether a stored row may count for whoever asks; Nora herself counts every one.
Admits = Callable[[sa.RowMapping], bool]


@dataclass(frozen=True, slots=True)
class Answer:
    """How a pass's answer to a request stands, and the person whose message asked."""

    standing: Standing
    requester: str | None = None


async def answer_standings(
    conn: AsyncConnection, unit: str, asks: Mapping[str, tuple[str, str | None]], now: datetime,
    admits: Admits = lambda message: True,
) -> dict[str, Answer]:
    """For each key's (pass, request item): `none` (no person's message or no answer `admits`),
    `replied` (someone quoted such an answer within a day; code cannot tell thanks from a
    correction), `young` (a day has not passed since the last one) or `stood`."""
    m, t = MESSAGES.c, TAG_TRACE.c
    items = {item for _, item in asks.values() if item is not None}
    requesters: dict[str, str] = dict((await conn.execute(sa.select(m.graph_id, m.person_id).where(
        m.unit == unit, m.graph_id.in_(items), m.is_nora == 0, m.person_id.is_not(None),
        visible_to_reads(MESSAGES),
    ))).tuples().all()) if items else {}
    passes = {pass_id for pass_id, item in asks.values() if item in requesters}
    sent: dict[str, list[int]] = defaultdict(list)
    for tag, ids in (await conn.execute(sa.select(t.tag_id, t.sent_message_ids).where(
        t.unit == unit, t.tag_id.in_(passes),
    ))).tuples() if passes else ():
        sent[tag].extend(ids)
    ids = {i for each in sent.values() for i in each}
    said = {row.id: row for row in (await conn.execute(sa.select(
        m.id, m.platform, m.conversation_id, m.ts,
        m.origin_room, m.lineage, m.exposure, m.conversation_type,
    ).where(m.unit == unit, m.id.in_(ids), m.is_nora == 1, visible_to_reads(MESSAGES)))).all()
        if admits(row._mapping)} if ids else {}
    now_ms, window = int(now.timestamp() * 1000), int(STANDING.total_seconds() * 1000)
    quoted: set[tuple[str, str, int]] = set()
    if said:
        keys = {(a.platform, a.conversation_id, a.ts) for a in said.values()}
        low, high = min(a.ts for a in said.values()), max(a.ts for a in said.values()) + window
        for platform, conversation, quoted_ts, ts in await conn.execute(sa.select(
            m.platform, m.conversation_id, m.quoted_ts, m.ts,
        ).where(
            m.unit == unit, m.is_nora == 0, visible_to_reads(MESSAGES),
            m.conversation_id.in_({key[1] for key in keys}), m.ts >= low,
            m.ts <= min(high, now_ms), sa.tuple_(m.platform, m.conversation_id, m.quoted_ts).in_(
                sorted(keys)),
        )):
            if quoted_ts <= ts <= quoted_ts + window:
                quoted.add((platform, conversation, quoted_ts))
    out: dict[str, Answer] = {}
    for key, (pass_id, item) in asks.items():
        answers = [said[i] for i in sent.get(pass_id, ()) if i in said]
        requester = requesters.get(item) if item is not None else None
        if requester is None or not answers:
            out[key] = Answer("none")
        elif any((a.platform, a.conversation_id, a.ts) in quoted for a in answers):
            out[key] = Answer("replied", requester)
        else:
            stood = now_ms >= max(a.ts for a in answers) + window
            out[key] = Answer("stood" if stood else "young", requester)
    return out


async def skill_inventory(
    conn: AsyncConnection, unit: str, semantic_at: datetime | None,
) -> SkillInventory:
    """The unit's live learned skills by name and tools; when the operator retired one, which no
    skill is relearned from older evidence; and when a pass retired one, by its name."""
    c = CLAIM.c
    at = semantic_at or sa.func.now()
    operator = sa.and_(c.writer == "operator", c.occasion == "operator").label("operator")
    rows = (await conn.execute(sa.select(
        c.id, c.state, c.content, c.asserted_at, operator,
    ).where(
        c.unit == unit, c.part == SKILL_PART, sa.or_(
            sa.and_(c.state == "live", sa.or_(c.valid_to.is_(None), c.valid_to > at),
                    ~sa.func.nora_graph_revoked(c.unit, c.id)),
            c.state == "retired",
        ),
    ))).all()
    live, named = [], []
    for row in rows:
        name = row.content.get("name") if isinstance(row.content, dict) else None
        if row.state == "live" and name is not None:
            tools = row.content.get("tools")
            live.append((row.id, str(name),
                         tuple(str(t) for t in tools) if isinstance(tools, list) else ()))
        elif row.state == "retired" and not row.operator and name is not None:
            named.append((str(name), row.asserted_at))
    return SkillInventory(
        tuple(live), tuple(row.asserted_at for row in rows
                           if row.state == "retired" and row.operator), tuple(named),
    )


def loads_a_skill() -> sa.ColumnElement[bool]:
    """A tool call output of the skills tool; a call's JSON always opens with its tool."""
    call = NORA_PASS_OUTPUT.c.content.op("->>", return_type=sa.Text)(sa.literal_column("0"))
    return call.like('{"tool": "' + SKILLS_TOOL + '",%')


def deed_revoked() -> sa.ColumnElement[bool]:
    """A forgotten request, intention or item withdraws the whole deed."""
    d = GRAPH_DEED.c
    return sa.func.nora_deed_revoked(
        d.unit, d.started_by, d.intention_id, sa.func.to_jsonb(d["items"]),
    )


async def skill_deeds(
    conn: AsyncConnection, unit: str, ids: tuple[str, ...], now: datetime,
) -> Mapping[str, DeedRecord]:
    """Each cited deed that is still readable: its pass, whether it got the result and for what,
    and the tool calls it folds. A deed missing here is not one admission can count."""
    if not ids:
        return {}
    d, v = GRAPH_DEED.c, INTENTION_VERDICT.c
    achieved = sa.select(v.intention_id).where(
        v.unit == d.unit, v.ending == "achieved", visible_to_reads(INTENTION_VERDICT),
        sa.or_(v.intention_id == d.intention_id, v.witness_id == sa.any_(d["items"])),
    ).order_by(v.intention_id).limit(1).scalar_subquery()
    deeds = (await conn.execute(sa.select(
        d.graph_id, d.pass_id, d["items"], d.incomplete, d.outcome, d.started_by,
        sa.func.coalesce(d.occurred_at, d.asserted_at).label("at"), achieved.label("achieved"),
    ).where(
        d.unit == unit, d.graph_id.in_(ids), d.state == "live", d.outcome == "answered",
        visible_to_reads(GRAPH_DEED), ~deed_revoked(),
    ))).all()
    items = {item for row in deeds for item in row.items}
    calls: dict[str, DeedCall] = {}
    if items:
        o = NORA_PASS_OUTPUT.c
        for key, content in await conn.execute(sa.select(o.graph_id, o.content).where(
            o.unit == unit, o.graph_id.in_(items), o.output_kind == "tool_call",
            o.state == "live", visible_to_reads(NORA_PASS_OUTPUT),
        )):
            call = parse_tool_call(content)
            if call is None:
                continue
            tool = str(call.get("tool") or "")
            urls, hosts = call_addresses(tool, call.get("arguments"))
            calls[key] = DeedCall(tool, is_ok(call.get("status")), urls, hosts)
    standings = await answer_standings(conn, unit, {
        row.graph_id: (row.pass_id, row.started_by) for row in deeds if not row.incomplete
    }, now)
    records: dict[str, DeedRecord] = {}
    for row in deeds:
        answer = standings.get(row.graph_id, Answer("none"))
        answered = answer.standing == "stood"
        achieved_for = row.achieved if not row.incomplete else None
        records[row.graph_id] = DeedRecord(
            row.graph_id, row.pass_id, answered or achieved_for is not None,
            row.started_by if answered else achieved_for, row.started_by,
            tuple(calls[item] for item in row.items if item in calls),
            requester=answer.requester if answered else None, achieved_for=achieved_for,
        )
    return records


async def loaded_answers(
    conn: AsyncConnection, unit: str, skill: sa.RowMapping, resting: sa.Subquery,
    now: datetime, admits: Admits = lambda row: True,
) -> tuple[int, int]:
    """Support (an answer that stood a day) and contradiction (one of its tools unavailable) in the
    deeds and answers `admits`, from passes that loaded the skill since it was written. A reply
    counts for neither, and a pass whose decision rests on the skill is graded by its verdict."""
    content = skill_content(skill["content"])
    if content is None:
        return 0, 0
    d, o, i = GRAPH_DEED.c, NORA_PASS_OUTPUT.c, INTENTION.c
    rested = sa.select(resting.c.intention_id)
    rested_passes = sa.select(i["pass"]).where(
        i.unit == unit, i.id.in_(rested), i["pass"].is_not(None), visible_to_reads(INTENTION),
    )
    rows = await conn.execute(sa.select(
        d.graph_id, d.pass_id, d.started_by, d.outcome, d.incomplete, d["items"], o.content,
        d.origin_room, d.lineage, d.exposure,
    ).select_from(GRAPH_DEED.join(
        NORA_PASS_OUTPUT, sa.and_(o.unit == d.unit, o.graph_id == sa.any_(d["items"])),
    )).where(
        d.unit == unit, d.state == "live",
        sa.func.coalesce(d.occurred_at, d.asserted_at) >= skill["asserted_at"],
        o.output_kind == "tool_call", o.state == "live", loads_a_skill(),
        visible_to_reads(GRAPH_DEED), visible_to_reads(NORA_PASS_OUTPUT),
        ~deed_revoked(), sa.or_(d.intention_id.is_(None), d.intention_id.not_in(rested)),
        d.pass_id.not_in(rested_passes),
    ).order_by(d.graph_id))
    loaded: dict[str, sa.Row] = {}
    for row in rows:
        call = parse_tool_call(row.content)
        arguments = call.get("arguments") if call else None
        if (call and call.get("tool") == SKILLS_TOOL and is_ok(call.get("status"))
                and isinstance(arguments, dict) and arguments.get("skill_name") == content.name
                and admits(row._mapping)):
            loaded[row.graph_id] = row
    items = {item for row in loaded.values() for item in row.items}
    down_items = {key for key, raw in (await conn.execute(sa.select(o.graph_id, o.content).where(
        o.unit == unit, o.graph_id.in_(items), o.output_kind == "tool_call", o.state == "live",
        visible_to_reads(NORA_PASS_OUTPUT),
    ))).tuples() if (call := parse_tool_call(raw)) and call.get("tool") in content.tools
        and call.get("status") == "unavailable"} if items else set()
    down = {key for key, row in loaded.items() if down_items.intersection(row.items)}
    standings = await answer_standings(conn, unit, {
        key: (row.pass_id, row.started_by) for key, row in loaded.items()
        if key not in down and row.outcome == "answered" and not row.incomplete
    }, now, admits)
    return sum(a.standing == "stood" for a in standings.values()), len(down)
