"""The record of what each call of a model took: written by the running Nora, read for whoever may
manage settings, and deleted by its age. A read tells what belongs to no unit as one sum a month
and never as a day's or a pass, because it is what happened in private rooms."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.usage import ModelCall
from nora.infra.sql.cognitive_graph_schema import (
    GRAPH_STIMULUS_CLAIM,
    NORA_ACT,
    NORA_ACT_OUTCOME,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.schema_usage import MODEL_CALL, MODEL_PRICE

#: How long a call is kept: thirteen months, so that a month can be held against last year's.
KEPT = timedelta(days=400)

UsageBy = Literal["day", "unit", "job", "model"]

_C, _P = MODEL_CALL.c, MODEL_PRICE.c
_OUT, _ACT, _CLAIM = NORA_PASS_OUTPUT.c, NORA_ACT.c, GRAPH_STIMULUS_CLAIM.c
_MILLION = 1_000_000


@dataclass(frozen=True, slots=True)
class CallRow:
    """A measured call and whose it is. Without a unit nothing leads to its pass or trace."""

    call: ModelCall
    unit: str | None
    pass_id: str | None


@dataclass(frozen=True, slots=True)
class Used:
    """What some calls took together. Sums are of what was told; the counts say what is missing."""

    calls: int = 0
    failed: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    without_tokens: int = 0
    without_price: int = 0
    costs: tuple[tuple[str, Decimal], ...] = ()


@dataclass(frozen=True, slots=True)
class PassModel:
    model: str
    calls: int
    input_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True, slots=True)
class PassFacts:
    """What the records say of one pass, not yet put into words of the API."""

    id: str
    unit: str
    began: datetime
    ended: datetime
    job: str
    last_outcome: str
    trace_id: str | None
    models: tuple[PassModel, ...] = ()
    occasion: str | None = None
    trigger_rule: str | None = None
    claim_states: frozenset[str] = frozenset()
    outputs: frozenset[str] = frozenset()
    tools: tuple[str, ...] = ()
    deliveries: tuple[str, ...] = ()


class SqlUsage:
    """Every method raises when it cannot do what it says."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def add_calls(self, rows: Sequence[CallRow]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(MODEL_CALL), [
                {**asdict(row.call), "unit_key": row.unit, "pass_id": row.pass_id,
                 "trace_id": row.call.trace_id if row.unit is not None else None}
                for row in rows])

    async def prune_all(self) -> int:
        """Delete the calls older than `KEPT`. A price is kept, being nobody's."""
        async with self._engine.begin() as conn:
            gone = await conn.execute(sa.delete(MODEL_CALL).where(_C.at < sa.func.now() - KEPT))
        return gone.rowcount

    async def set_price(
        self, model: str, *, valid_from: datetime, currency: str, input_per_million: Decimal,
        cached_per_million: Decimal, output_per_million: Decimal,
    ) -> None:
        """Say what a model costs from `valid_from` until its next price."""
        amounts = {"currency": currency, "input_per_million": input_per_million,
                   "cached_per_million": cached_per_million,
                   "output_per_million": output_per_million}
        async with self._engine.begin() as conn:
            await conn.execute(pg_insert(MODEL_PRICE).values(
                model=model, valid_from=valid_from, **amounts,
            ).on_conflict_do_update(index_elements=[_P.model, _P.valid_from], set_=amounts))

    async def used(
        self, by: UsageBy, *, since: datetime, until: datetime, timezone: str,
        unit: str | None = None,
    ) -> list[tuple[str, Used]]:
        """What the units' calls took between the two times, by one thing they have in common."""
        key: sa.ColumnElement[Any] = {
            "day": sa.cast(sa.cast(sa.func.timezone(timezone, _C.at), sa.Date), sa.Text),
            "unit": _C.unit_key, "job": _C.job, "model": _C.model}[by]
        found: dict[str, Used] = {}
        for value, used in await self._sums(
            key, _C.unit_key.is_not(None) if unit is None else _C.unit_key == unit,
            since=since, until=until,
        ):
            found[value] = _both(found.get(value, Used()), used)
        return sorted(found.items())

    async def used_outside_units(self, *, since: datetime, until: datetime) -> Used | None:
        """One sum of what belongs to no unit, over a time that the caller chose to tell of."""
        total: Used | None = None
        for _, used in await self._sums(
            sa.literal(""), _C.unit_key.is_(None), since=since, until=until,
        ):
            total = used if total is None else _both(total, used)
        return total

    async def _sums(
        self, key: sa.ColumnElement[Any], which: sa.ColumnElement[bool], *, since: datetime,
        until: datetime,
    ) -> list[tuple[str, Used]]:
        price = sa.select(MODEL_PRICE).where(
            _P.model == _C.model, _P.valid_from <= _C.at,
        ).order_by(_P.valid_from.desc()).limit(1).lateral("price")
        cached = sa.func.coalesce(_C.cached_tokens, 0)
        cost = ((_C.input_tokens - cached) * price.c.input_per_million
                + cached * price.c.cached_per_million
                + _C.output_tokens * price.c.output_per_million) / _MILLION
        told = sa.and_(_C.input_tokens.is_not(None), _C.output_tokens.is_not(None))
        some = sa.select(
            key.label("key"), price.c.currency, sa.func.count().label("calls"),
            sa.func.count().filter(_C.outcome != "ok").label("failed"),
            *(sa.func.coalesce(sa.func.sum(column), 0).label(column.name)
              for column in (_C.input_tokens, _C.cached_tokens, _C.output_tokens)),
            sa.func.count().filter(~told).label("without_tokens"),
            sa.func.count().filter(price.c.model.is_(None)).label("without_price"),
            sa.func.sum(cost).label("cost"),
        ).select_from(MODEL_CALL.outerjoin(price, sa.true())).where(
            which, _C.at >= since, _C.at < until,
        ).group_by("key", price.c.currency)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(some)).all()
        return [(row.key, Used(
            row.calls, row.failed, int(row.input_tokens), int(row.cached_tokens),
            int(row.output_tokens), row.without_tokens, row.without_price,
            () if row.cost is None else ((row.currency, row.cost),))) for row in rows]

    async def unit_passes(
        self, *, limit: int, before: tuple[datetime, str] | None = None, unit: str | None = None,
    ) -> list[PassFacts]:
        """The passes of the units that asked a model, the latest begun first, and those of one
        time by their id: a row's own number counts the calls of private rooms too."""
        earlier = MODEL_CALL.alias("earlier").c
        first = sa.select(_C.pass_id).where(
            _C.pass_id.is_not(None),
            _C.unit_key.is_not(None) if unit is None else _C.unit_key == unit,
            ~sa.exists().where(earlier.pass_id == _C.pass_id, sa.tuple_(
                earlier.at, earlier.id) < sa.tuple_(_C.at, _C.id)),
            *(() if before is None else (sa.tuple_(_C.at, _C.pass_id) < before,)),
        ).order_by(_C.at.desc(), _C.pass_id.desc()).limit(limit)
        async with self._engine.connect() as conn:
            order = list((await conn.execute(first)).scalars())
            if not order:
                return []
            found = await self._calls(conn, order)
            for told in (self._outputs, self._deliveries, self._claims):
                await told(conn, found)
        return list(found.values())

    @staticmethod
    async def _calls(conn: Any, order: Sequence[str]) -> dict[str, PassFacts]:
        rows = (await conn.execute(sa.select(MODEL_CALL).where(
            _C.pass_id.in_(order)).order_by(_C.at, _C.id))).all()
        found = {}
        for pass_id in order:
            calls = [row for row in rows if row.pass_id == pass_id]
            # A helper works on after the pass that sent it has ended.
            own = [row for row in calls if row.job != "helping"] or calls
            found[pass_id] = PassFacts(
                pass_id, calls[0].unit_key, calls[0].at,
                max(row.at + timedelta(milliseconds=row.duration_ms) for row in own),
                own[0].job, own[-1].outcome,
                next((row.trace_id for row in own if row.trace_id), None),
                tuple(PassModel(
                    model, len(some), _told(row.input_tokens for row in some),
                    _told(row.output_tokens for row in some),
                ) for model in dict.fromkeys(row.model for row in calls)
                    if (some := [row for row in calls if row.model == model])))
        return found

    @staticmethod
    async def _outputs(conn: Any, found: dict[str, PassFacts]) -> None:
        # A call's record is one JSON text whose first field is the tool's name; the arguments
        # and the result after it stay in the database.
        tool = sa.func.substring(_OUT.content[0].astext, r'^\{"tool": "([^"]+)"')
        for row in (await conn.execute(sa.select(
            _OUT["pass"].label("pass_id"), _OUT.occasion, _OUT.output_kind,
            sa.case((_OUT.output_kind == "tool_call", tool)).label("tool"),
        ).where(sa.tuple_(_OUT.unit, _OUT["pass"]).in_(_keys(found)), _OUT.state == "live",
                graph_visible(NORA_PASS_OUTPUT)).order_by(
            _OUT.asserted_at, _OUT.id))).all():
            one = found[row.pass_id]
            tools = one.tools if row.tool is None else (*one.tools, row.tool)
            found[row.pass_id] = replace(
                one, occasion=row.occasion, outputs=one.outputs | {row.output_kind}, tools=tools)

    @staticmethod
    async def _deliveries(conn: Any, found: dict[str, PassFacts]) -> None:
        latest = sa.select(NORA_ACT_OUTCOME.c.verdict).where(
            NORA_ACT_OUTCOME.c.act_id == _ACT.id,
        ).order_by(NORA_ACT_OUTCOME.c.id.desc()).limit(1).scalar_subquery()
        for row in (await conn.execute(sa.select(
            _ACT["pass"].label("pass_id"), _ACT.occasion,
            sa.func.coalesce(latest, "uncertain").label("verdict"),
        ).where(sa.tuple_(_ACT.unit, _ACT["pass"]).in_(_keys(found)),
                _ACT.act_kind == "delivery", _ACT.state == "live",
                graph_visible(NORA_ACT)))).all():
            one = found[row.pass_id]
            found[row.pass_id] = replace(
                one, occasion=row.occasion, deliveries=(*one.deliveries, row.verdict))

    @staticmethod
    async def _claims(conn: Any, found: dict[str, PassFacts]) -> None:
        for row in (await conn.execute(sa.select(
            _CLAIM.pass_id, _CLAIM.state, sa.func.max(_CLAIM.trigger_rule).label("rule"),
        ).where(_CLAIM.pass_id.in_(found)).group_by(_CLAIM.pass_id, _CLAIM.state))).all():
            one = found[row.pass_id]
            found[row.pass_id] = replace(
                one, claim_states=one.claim_states | {row.state},
                trigger_rule=one.trigger_rule or row.rule)


def _both(one: Used, other: Used) -> Used:
    added = {name: getattr(one, name) + getattr(other, name) for name in (
        "calls", "failed", "input_tokens", "cached_tokens", "output_tokens",
        "without_tokens", "without_price")}
    costs = dict(one.costs)
    for currency, amount in other.costs:
        costs[currency] = costs.get(currency, Decimal(0)) + amount
    return Used(**added, costs=tuple(sorted(costs.items())))


def _keys(found: dict[str, PassFacts]) -> list[tuple[str, str]]:
    return [(one.unit, one.id) for one in found.values()]


def _told(counts: Any) -> int | None:
    """The sum, or None where one of them is not known: a part would read as the whole."""
    known = list(counts)
    return None if None in known else sum(known)
