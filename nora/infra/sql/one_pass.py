"""What the records tell of one pass, thing by thing: its calls, the names of its tools, whether
each thing it sent arrived, what it did besides, and how much it wrote down. No word, person or
room is in it, and none of an argument or a result."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.ext.asyncio import AsyncConnection

from nora.domain.lineage import split_room
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
    REGISTRY,
)
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema_usage import MODEL_CALL

_C, _OUT, _ACT = MODEL_CALL.c, NORA_PASS_OUTPUT.c, NORA_ACT.c

Verdict = Literal["done", "failed", "uncertain"]
Deed = Literal["document", "social", "vote", "music", "voice", "computer", "helper", "outside_tool"]
#: What an act that sends nothing is, by what carried it out. One that is not here is a step of
#: something else, such as a sign that she types; a test names each.
DID: Mapping[str, Deed] = MappingProxyType({
    "document.write": "document", "social.action": "social", "platform.vote": "vote",
    "music.queue": "music", "music.group": "music", "bridge.music": "music",
    "voice.control": "voice",
    "computer.dispatch": "computer", "computer.run": "computer",
    "computer.workspace": "computer", "browser.connect": "computer",
    "browser.mutation": "computer", "subagent.launch": "helper", "mcp.invoke": "outside_tool"})


@dataclass(frozen=True, slots=True)
class CallMade:
    at: datetime
    job: str
    model: str
    served: str | None
    duration_ms: int
    outcome: str
    input_tokens: int | None
    cached_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True, slots=True)
class ActDone:
    """`platform` only where it went to the room the pass was in: that it went elsewhere could
    tell of somebody's private room. `did` is None for what was sent."""

    at: datetime
    verdict: Verdict
    platform: str | None = None
    did: Deed | None = None


@dataclass(frozen=True, slots=True)
class PassSteps:
    calls: tuple[CallMade, ...]
    uses: tuple[tuple[datetime, str], ...]
    acts: tuple[ActDone, ...]
    claims: int
    intentions: int


def verdict_of() -> sa.ColumnElement[str]:
    """How an act ended, by the last that is known of it."""
    outcome = NORA_ACT_OUTCOME.c
    latest = sa.select(outcome.verdict).where(outcome.act_id == _ACT.id).order_by(
        outcome.id.desc()).limit(1).correlate(NORA_ACT).scalar_subquery()
    return sa.func.coalesce(latest, "uncertain")


def tool_of() -> sa.ColumnElement[str | None]:
    """A call's record is one JSON text whose first field is the tool's name; the arguments and the
    result after it stay in the database."""
    return sa.func.substring(_OUT.content[0].astext, r'^\{"tool": "([^"]+)"')


async def pass_steps(conn: AsyncConnection, unit: str, id_: str) -> PassSteps:
    """Each in the order of time, of a pass that is known to be this unit's."""
    calls = (await conn.execute(sa.select(
        _C.at, _C.job, _C.model, _C.served_model, _C.duration_ms, _C.outcome, _C.input_tokens,
        _C.cached_tokens, _C.output_tokens,
    ).where(_C.pass_id == id_, _C.unit_key == unit).order_by(_C.at, _C.id))).all()
    uses = (await conn.execute(sa.select(_OUT.asserted_at, tool_of().label("tool")).where(
        _OUT.unit == unit, _OUT["pass"] == id_, _OUT.output_kind == "tool_call",
        _OUT.state == "live", graph_visible(NORA_PASS_OUTPUT),
    ).order_by(_OUT.asserted_at, _OUT.id))).all()
    acts = (await conn.execute(sa.select(
        _ACT.asserted_at, _ACT.act_kind, _ACT.executor, verdict_of().label("verdict"),
        sa.case((_ACT.destination == _ACT.origin_room, _ACT.destination)).label("here"),
    ).where(_ACT.unit == unit, _ACT["pass"] == id_, _ACT.state == "live",
            graph_visible(NORA_ACT)).order_by(_ACT.asserted_at, _ACT.id))).all()
    kept = (await conn.execute(sa.select(
        _kept(CLAIM, unit, id_).label("claims"), _kept(INTENTION, unit, id_).label("intentions"),
    ))).one()
    return PassSteps(
        tuple(CallMade(*row) for row in calls),
        tuple((row.asserted_at, row.tool) for row in uses if row.tool is not None),
        tuple(_done(row) for row in acts if row.act_kind == "delivery" or row.executor in DID),
        kept.claims, kept.intentions)


async def woke_by(conn: AsyncConnection, id_: str) -> dict[str, int]:
    """How many of which kind of stimulus a pass took on."""
    claim = GRAPH_STIMULUS_CLAIM.c
    return dict((await conn.execute(sa.select(claim.kind, sa.func.count()).where(
        claim.pass_id == id_).group_by(claim.kind))).all())


async def looked_at(conn: AsyncConnection, unit: str, ids: frozenset[str]) -> dict[str, int]:
    """How many of which kind of thing are among what a pass was shown."""
    known = REGISTRY.c
    return dict((await conn.execute(sa.select(known.kind, sa.func.count()).where(
        known.unit == unit, known.id == sa.any_(sa.cast(sorted(ids), pg.ARRAY(sa.Text))),
    ).group_by(known.kind))).all())


async def came_of(conn: AsyncConnection, unit: str, id_: str) -> dict[str, int]:
    """How much a pass wrote down, and how much it sent that did not fail."""
    row = (await conn.execute(sa.select(
        _kept(CLAIM, unit, id_).label("claim"), _kept(INTENTION, unit, id_).label("intention"),
        sa.select(sa.func.count()).select_from(NORA_ACT).where(
            _ACT.unit == unit, _ACT["pass"] == id_, _ACT.act_kind == "delivery",
            _ACT.state == "live", verdict_of() != "failed", graph_visible(NORA_ACT),
        ).scalar_subquery().label("message"),
    ))).one()
    return dict(row._mapping)


def _kept(table: sa.Table, unit: str, id_: str) -> sa.ScalarSelect[int]:
    """How many it wrote. One that was forgotten since is not counted."""
    return sa.select(sa.func.count()).select_from(table).where(
        table.c.unit == unit, table.c["pass"] == id_, table.c.state != "tombstoned",
        graph_visible(table)).scalar_subquery()


def _done(row: Any) -> ActDone:
    if row.act_kind != "delivery":
        return ActDone(row.asserted_at, row.verdict, did=DID[row.executor])
    return ActDone(row.asserted_at, row.verdict,
                   platform=None if row.here is None else split_room(row.here)[0])
