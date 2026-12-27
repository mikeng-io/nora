"""The record of what each call of a model took: written by the running Nora, read for whoever may
manage settings, and deleted by its age. A read tells what belongs to no unit as one sum a month
and never as a day's or a pass, because it is what happened in private rooms."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.model_names import same_model
from nora.domain.usage import ModelCall
from nora.infra.list_prices import Price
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
#: What a call is told and priced by: the model that answered, else the one asked for.
_ANSWERED = sa.func.coalesce(_C.served_model, _C.model)


@dataclass(frozen=True, slots=True)
class CallRow:
    """A measured call and whose it is. Without a unit nothing leads to its pass or trace."""

    call: ModelCall
    unit: str | None
    pass_id: str | None


@dataclass(frozen=True, slots=True, order=True)
class Cost:
    """In one currency, at the makers' list prices or at those the operator set."""

    currency: str
    listed: bool
    amount: Decimal


@dataclass(frozen=True, slots=True)
class HeldPrice:
    price: Price
    source: str
    valid_from: datetime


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
    without_served: int = 0
    costs: tuple[Cost, ...] = ()


@dataclass(frozen=True, slots=True)
class PassModel:
    model: str
    served: str | None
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

    async def add_listed(self, prices: Iterable[Price]) -> int:
        """Hold from now on each list price that is not the one last held; how many were not."""
        latest = sa.select(MODEL_PRICE).distinct(_P.model).where(
            _P.source == "listed").order_by(_P.model, _P.valid_from.desc())
        async with self._engine.begin() as conn:
            held = {row.model: _price(row) for row in (await conn.execute(latest)).all()}
            new = [_columns(price) for price in prices if held.get(price.model) != price]
            if new:
                await conn.execute(pg_insert(MODEL_PRICE).values(
                    source="listed", valid_from=sa.func.now(), **{
                        name: sa.bindparam(name) for name in new[0]}), new)
        return len(new)

    async def set_price(self, price: Price, *, valid_from: datetime) -> None:
        """Say what a model costs from `valid_from` until its next price, whatever is listed."""
        columns = _columns(price)
        async with self._engine.begin() as conn:
            await conn.execute(pg_insert(MODEL_PRICE).values(
                source="set", valid_from=valid_from, **columns,
            ).on_conflict_do_update(
                index_elements=[_P.model, _P.source, _P.valid_from], set_=columns))

    async def unset_price(self, model: str) -> int:
        """Take back every price that was set for a model; how many there were."""
        async with self._engine.begin() as conn:
            gone = await conn.execute(sa.delete(MODEL_PRICE).where(
                _P.model == model, _P.source == "set"))
        return gone.rowcount

    async def prices(self) -> list[HeldPrice]:
        async with self._engine.connect() as conn:
            rows = (await conn.execute(sa.select(MODEL_PRICE).order_by(
                _P.model, _P.source, _P.valid_from))).all()
        return [HeldPrice(_price(row), row.source, row.valid_from) for row in rows]

    async def meets_a_call(self, model: str) -> bool:
        """Whether any recorded call goes by a name that a price of `model` is for."""
        async with self._engine.connect() as conn:
            names = (await conn.execute(sa.select(_ANSWERED).distinct())).scalars().all()
        return any(same_model(name, {model}) for name in names)

    async def used(
        self, by: UsageBy, *, since: datetime, until: datetime, timezone: str,
        unit: str | None = None,
    ) -> list[tuple[str, Used]]:
        """What the units' calls took between the two times, by one thing they have in common."""
        key: sa.ColumnElement[Any] = {
            "day": sa.cast(sa.cast(sa.func.timezone(timezone, _C.at), sa.Date), sa.Text),
            "unit": _C.unit_key, "job": _C.job, "model": _ANSWERED}[by]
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
        within = sa.and_(which, _C.at >= since, _C.at < until)
        async with self._engine.connect() as conn:
            named = await self._price_names(conn, within)
            rows = (await conn.execute(self._priced(key, within, named))).all()
        return [(row.key, Used(
            row.calls, row.failed, int(row.input_tokens), int(row.cached_tokens),
            int(row.output_tokens), row.without_tokens, row.without_price, row.without_served,
            () if row.cost is None else (Cost(row.currency, row.source == "listed", row.cost),),
        )) for row in rows]

    @staticmethod
    async def _price_names(conn: Any, within: sa.ColumnElement[bool]) -> sa.FromClause:
        """For each name among the calls, the names it is priced under."""
        held = (await conn.execute(sa.select(_P.model, _P.source).distinct())).all()
        by_source = {source: {row.model for row in held if row.source == source}
                     for source in ("set", "listed")}
        names = (await conn.execute(
            sa.select(_ANSWERED).select_from(MODEL_CALL).where(within).distinct())).scalars().all()
        return sa.values(
            sa.column("name", sa.Text), sa.column("set", sa.Text), sa.column("listed", sa.Text),
            name="named",
        ).data([(name, *(same_model(name, by_source[source]) for source in ("set", "listed")))
                for name in names] or [(None, None, None)])

    @staticmethod
    def _priced(
        key: sa.ColumnElement[Any], within: sa.ColumnElement[bool], named: sa.FromClause,
    ) -> sa.Select[Any]:
        begun = _P.valid_from <= _C.at
        price = sa.select(MODEL_PRICE).where(sa.or_(
            sa.and_(_P.source == "set", _P.model == named.c.set, begun),
            sa.and_(_P.source == "listed", _P.model == named.c.listed),
        )).order_by(
            # What was set wins from its time on. Before every list price the first one holds.
            begun.desc(), sa.and_(begun, _P.source == "set").desc(),
            sa.case((begun, _P.valid_from)).desc(), _P.valid_from,
        ).limit(1).lateral("price")
        cached = sa.func.coalesce(_C.cached_tokens, 0)
        cost = ((_C.input_tokens - cached) * price.c.input_per_million
                + cached * price.c.cached_per_million
                + _C.output_tokens * price.c.output_per_million) / _MILLION
        told = sa.and_(_C.input_tokens.is_not(None), _C.output_tokens.is_not(None))
        return sa.select(
            key.label("key"), price.c.currency, price.c.source, sa.func.count().label("calls"),
            sa.func.count().filter(_C.outcome != "ok").label("failed"),
            *(sa.func.coalesce(sa.func.sum(column), 0).label(column.name)
              for column in (_C.input_tokens, _C.cached_tokens, _C.output_tokens)),
            sa.func.count().filter(~told).label("without_tokens"),
            sa.func.count().filter(price.c.model.is_(None)).label("without_price"),
            sa.func.count().filter(_C.served_model.is_(None)).label("without_served"),
            sa.func.sum(cost).label("cost"),
        ).select_from(MODEL_CALL.outerjoin(named, named.c.name == _ANSWERED).outerjoin(
            price, sa.true())).where(within).group_by("key", price.c.currency, price.c.source)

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
                    model, served, len(some), _told(row.input_tokens for row in some),
                    _told(row.output_tokens for row in some),
                ) for model, served in dict.fromkeys((row.model, row.served_model) for row in calls)
                    if (some := [row for row in calls
                                 if (row.model, row.served_model) == (model, served)])))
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
        "without_tokens", "without_price", "without_served")}
    costs: dict[tuple[str, bool], Decimal] = {}
    for cost in (*one.costs, *other.costs):
        at = cost.currency, cost.listed
        costs[at] = costs.get(at, Decimal(0)) + cost.amount
    return Used(**added, costs=tuple(sorted(Cost(*at, amount) for at, amount in costs.items())))


def _columns(price: Price) -> dict[str, Any]:
    return {"model": price.model, "currency": price.currency, "input_per_million": price.input,
            "cached_per_million": price.cached, "output_per_million": price.output}


def _price(row: Any) -> Price:
    return Price(row.model, row.currency, row.input_per_million, row.cached_per_million,
                 row.output_per_million)


def _keys(found: dict[str, PassFacts]) -> list[tuple[str, str]]:
    return [(one.unit, one.id) for one in found.values()]


def _told(counts: Any) -> int | None:
    """The sum, or None where one of them is not known: a part would read as the whole."""
    known = list(counts)
    return None if None in known else sum(known)
