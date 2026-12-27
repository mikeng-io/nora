"""The record of what each call of a model took: written by the running Nora, read for whoever may
manage settings, and deleted by its age. A read tells what belongs to no unit as one sum a month
and never as a day's or a pass, because it is what happened in private rooms."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, get_args

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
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
PassOccasion = Literal["called", "proactive", "wake", "review"]
PassKind = Literal["answer", "reflection", "own"]
#: What woke her, for each kind of pass.
_OCCASIONS: Mapping[PassKind, tuple[PassOccasion, ...]] = {
    "answer": ("called",), "reflection": ("wake", "review"), "own": ("proactive",)}
#: When a pass began, and its id.
PassPlace = tuple[datetime, str]
PassEnd = Literal["done", "silent", "failed", "running", "unknown"]

#: How many passes are looked at first for those of one end, and for one page at most: a
#: page that finds few says where to go on.
_FIRST_LOOK, _MOST_LOOKED = 200, 5000
#: No pass lasts longer, so that one is known to have begun before a time by its calls after it.
_LONGEST_PASS = timedelta(days=1)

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
    occasion: str | None = None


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
    """What the records say of one pass."""

    id: str
    unit: str
    began: datetime
    seconds: float
    occasion: PassOccasion | None
    kind: PassKind | None
    outcome: PassEnd
    trace_id: str | None = None
    models: tuple[PassModel, ...] = ()
    trigger_rule: str | None = None
    tools: tuple[str, ...] = ()
    deliveries: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Did:
    """Passes by what she did in them, and the median time of the answers among them. `rest` are
    those that still run, or whose end or occasion no record tells."""

    answered: int = 0
    reflected: int = 0
    own: int = 0
    silent: int = 0
    failed: int = 0
    rest: int = 0
    middle_seconds: float | None = None


@dataclass(frozen=True, slots=True)
class Counted:
    """The passes from one time on, and of those from a later time on the hours and the units."""

    #: When the first call of any unit still held was made.
    since: datetime | None
    days: dict[date, Did]
    hours: dict[int, Did]
    units: dict[str, Did]
    now: Did
    before: Did


class SqlUsage:
    """Every method raises when it cannot do what it says."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def add_calls(self, rows: Sequence[CallRow]) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(sa.insert(MODEL_CALL), [
                {**asdict(row.call), "unit_key": row.unit, "pass_id": row.pass_id,
                 "occasion": row.occasion,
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
        self, *, limit: int, before: PassPlace | None = None, unit: str | None = None,
        kind: PassKind | None = None, outcome: PassEnd | None = None,
        since: datetime | None = None, until: datetime | None = None,
    ) -> tuple[list[PassFacts], PassPlace | None]:
        """The passes of the units that asked a model, the latest begun first, and where to go on,
        None at the end. Those of one time are told by their id: a row's own number counts the
        calls of private rooms too."""
        look, looked, found = limit + 1 if outcome is None else _FIRST_LOOK, 0, []
        async with self._engine.connect() as conn:
            while True:
                places = await self._places(conn, look, before, unit, kind, since, until)
                facts = await self._facts_of(conn, [id_ for _, id_ in places])
                found += [one for one in facts if outcome in (None, one.outcome)]
                ended, looked = len(places) < look, looked + len(places)
                if ended or len(found) > limit or looked >= _MOST_LOOKED:
                    break
                before, look = places[-1], min(look * 5, _MOST_LOOKED - looked)
            following: PassPlace | None
            if len(found) > limit:
                found = found[:limit]
                following = found[-1].began, found[-1].id
            else:
                following = None if ended else places[-1]
            told = {one.id: one for one in found}
            if told:
                for tell in (self._models, self._outputs, self._deliveries, self._rules):
                    await tell(conn, told)
        return list(told.values()), following

    @staticmethod
    async def _places(
        conn: Any, limit: int, before: PassPlace | None, unit: str | None,
        kind: PassKind | None, since: datetime | None, until: datetime | None,
    ) -> list[PassPlace]:
        earlier = MODEL_CALL.alias("earlier").c
        rows = (await conn.execute(sa.select(_C.at, _C.pass_id).where(
            _C.pass_id.is_not(None),
            _C.unit_key.is_not(None) if unit is None else _C.unit_key == unit,
            ~sa.exists().where(earlier.pass_id == _C.pass_id, sa.tuple_(
                earlier.at, earlier.id) < sa.tuple_(_C.at, _C.id)),
            *(() if before is None else (sa.tuple_(_C.at, _C.pass_id) < before,)),
            *(() if kind is None else (_C.occasion.in_(_OCCASIONS[kind]),)),
            *(() if since is None else (_C.at >= since,)),
            *(() if until is None else (_C.at < until,)),
        ).order_by(_C.at.desc(), _C.pass_id.desc()).limit(limit))).all()
        return [(row.at, row.pass_id) for row in rows]

    @staticmethod
    async def _facts_of(conn: Any, ids: list[str]) -> list[PassFacts]:
        if not ids:
            return []
        rows = (await conn.execute(sa.select(_facts(_C.pass_id == sa.any_(
            sa.cast(ids, pg.ARRAY(sa.Text))))))).all()
        by_id = {row.pass_id: PassFacts(
            row.pass_id, row.unit, row.began, float(row.seconds), row.occasion, row.kind,
            row.outcome) for row in rows}
        return [by_id[id_] for id_ in ids if id_ in by_id]

    async def pass_counts(self, *, since: datetime, asked: datetime, timezone: str) -> Counted:
        """Count the passes begun from `since` on, and apart those begun from `asked` on."""
        one = _facts(_C.at >= since - _LONGEST_PASS).c
        local = sa.func.timezone(timezone, one.began)
        begun = sa.select(
            (one.began >= asked).label("now"), sa.cast(local, sa.Date).label("day"),
            sa.cast(sa.extract("hour", local), sa.Integer).label("hour"), one.unit,
            sa.case(
                (one.outcome == "failed", "failed"),
                (sa.and_(one.outcome == "silent", one.kind.in_(("answer", "own"))), "silent"),
                (one.outcome == "done", sa.case(
                    (one.kind == "answer", "answered"), (one.kind == "reflection", "reflected"),
                    (one.kind == "own", "own"))),
                else_=None).label("did"), one.seconds,
        ).where(one.began >= since).cte("begun").c
        names = ("answered", "reflected", "own", "silent", "failed")
        counts = sa.select(
            begun.now, begun.day, begun.hour, begun.unit,
            sa.func.grouping(begun.day, begun.hour, begun.unit).label("by"),
            *(sa.func.count().filter(begun.did == name).label(name) for name in names),
            sa.func.count().filter(begun.did.is_(None)).label("rest"),
            sa.func.percentile_cont(0.5).within_group(begun.seconds).filter(
                begun.did == "answered").label("middle_seconds"),
        ).group_by(sa.func.grouping_sets(
            sa.tuple_(begun.now, begun.day), sa.tuple_(begun.now, begun.hour),
            sa.tuple_(begun.now, begun.unit), sa.tuple_(begun.now)))
        first = sa.select(sa.func.min(_C.at)).where(_C.unit_key.is_not(None))
        async with self._engine.connect() as conn:
            rows = (await conn.execute(counts)).all()
            began = await conn.scalar(first)
        told: dict[int, dict[Any, Did]] = {by: {} for by in (0b011, 0b101, 0b110, 0b111)}
        for row in rows:
            did = Did(*(getattr(row, field.name) for field in fields(Did)))
            if row.by == 0b111:
                told[row.by][row.now] = did
            elif row.now or row.by == 0b011:
                told[row.by][row.day if row.by == 0b011 else
                             row.hour if row.by == 0b101 else row.unit] = did
        return Counted(began, told[0b011], told[0b101], told[0b110],
                       told[0b111].get(True, Did()), told[0b111].get(False, Did()))

    @staticmethod
    async def _models(conn: Any, found: dict[str, PassFacts]) -> None:
        rows = (await conn.execute(sa.select(MODEL_CALL).where(
            _C.pass_id.in_(found)).order_by(_C.at, _C.id))).all()
        for id_, one in found.items():
            calls = [row for row in rows if row.pass_id == id_]
            found[id_] = replace(
                one, trace_id=next((row.trace_id for row in calls if row.trace_id), None),
                models=tuple(PassModel(
                    model, served, len(some), _told(row.input_tokens for row in some),
                    _told(row.output_tokens for row in some),
                ) for model, served in dict.fromkeys((row.model, row.served_model) for row in calls)
                    if (some := [row for row in calls
                                 if (row.model, row.served_model) == (model, served)])))

    @staticmethod
    async def _outputs(conn: Any, found: dict[str, PassFacts]) -> None:
        # A call's record is one JSON text whose first field is the tool's name; the arguments
        # and the result after it stay in the database.
        tool = sa.func.substring(_OUT.content[0].astext, r'^\{"tool": "([^"]+)"')
        for row in (await conn.execute(sa.select(
            _OUT["pass"].label("pass_id"), tool.label("tool"),
        ).where(sa.tuple_(_OUT.unit, _OUT["pass"]).in_(_keys(found)), _OUT.state == "live",
                _OUT.output_kind == "tool_call", graph_visible(NORA_PASS_OUTPUT)).order_by(
            _OUT.asserted_at, _OUT.id))).all():
            if row.tool is not None:
                one = found[row.pass_id]
                found[row.pass_id] = replace(one, tools=(*one.tools, row.tool))

    @staticmethod
    async def _deliveries(conn: Any, found: dict[str, PassFacts]) -> None:
        for row in (await conn.execute(sa.select(
            _ACT["pass"].label("pass_id"), _verdict().label("verdict"),
        ).where(sa.tuple_(_ACT.unit, _ACT["pass"]).in_(_keys(found)),
                _ACT.act_kind == "delivery", _ACT.state == "live",
                graph_visible(NORA_ACT)))).all():
            one = found[row.pass_id]
            found[row.pass_id] = replace(one, deliveries=(*one.deliveries, row.verdict))

    @staticmethod
    async def _rules(conn: Any, found: dict[str, PassFacts]) -> None:
        for row in (await conn.execute(sa.select(
            _CLAIM.pass_id, sa.func.max(_CLAIM.trigger_rule).label("rule"),
        ).where(_CLAIM.pass_id.in_(found)).group_by(_CLAIM.pass_id))).all():
            found[row.pass_id] = replace(found[row.pass_id], trigger_rule=row.rule)


def _verdict() -> sa.ColumnElement[str]:
    """How a delivery ended, by the last that is known of it."""
    outcome = NORA_ACT_OUTCOME.c
    latest = sa.select(outcome.verdict).where(outcome.act_id == _ACT.id).order_by(
        outcome.id.desc()).limit(1).correlate(NORA_ACT).scalar_subquery()
    return sa.func.coalesce(latest, "uncertain")


def _facts(which: sa.ColumnElement[bool]) -> sa.CTE:
    """How each pass among these calls went. Nothing else says how one ended."""
    # A helper works on after the pass that sent it has ended.
    own, broke = _C.job != "helping", _C.outcome != "ok"
    ends = _C.at + _C.duration_ms * sa.text("interval '1 millisecond'")
    last = sa.func.max(_C.at)
    grouped = sa.select(
        _C.pass_id, sa.func.min(_C.unit_key).label("unit"), sa.func.min(_C.at).label("began"),
        sa.func.coalesce(sa.func.max(ends).filter(own), sa.func.max(ends)).label("ended"),
        sa.func.min(_C.occasion).filter(
            _C.occasion.in_(get_args(PassOccasion))).label("occasion"),
        sa.case(
            (sa.func.bool_or(own), last.filter(own, broke) == last.filter(own)),
            else_=last.filter(broke) == last).label("broke"),
    ).where(_C.pass_id.is_not(None), _C.unit_key.is_not(None), which,
            ).group_by(_C.pass_id).subquery()
    calls = grouped.c

    # One row at a time by the pass, and none once the end is known: whether a row may be seen
    # costs more than all else here.
    def left(kind: str) -> sa.ScalarSelect[bool]:
        return sa.select(sa.true()).where(
            _OUT.unit == calls.unit, _OUT["pass"] == calls.pass_id, _OUT.output_kind == kind,
            _OUT.state == "live", graph_visible(NORA_PASS_OUTPUT)).limit(1).scalar_subquery()

    # False where nothing it sent arrived, for sure; NULL where it sent nothing.
    sends = sa.select(sa.func.bool_or(_verdict() != "failed").label("arrived")).where(
        _ACT.unit == calls.unit, _ACT["pass"] == calls.pass_id, _ACT.act_kind == "delivery",
        _ACT.state == "live", graph_visible(NORA_ACT)).lateral("sends")
    arrived = sends.c.arrived
    settled = sa.select(*(
        sa.func.bool_or(_CLAIM.state.in_(states)).label(name) for name, states in (
            ("undone", ("released", "parked")), ("claimed", ("claimed",)),
            ("closed", ("closed",)))),
    ).where(_CLAIM.pass_id == calls.pass_id).lateral("claims")
    claims = settled.c
    return sa.select(
        calls.pass_id, calls.unit, calls.began, calls.occasion,
        sa.extract("epoch", calls.ended - calls.began).label("seconds"),
        sa.case(*((calls.occasion.in_(occasions), kind)
                  for kind, occasions in _OCCASIONS.items())).label("kind"),
        sa.case(
            (claims.undone, "failed"), (left("failure"), "failed"), (claims.claimed, "running"),
            (sa.or_(calls.broke, ~arrived), "failed"),
            (sa.or_(claims.closed, calls.occasion == "review", arrived), "done"),
            (left("silence"), "silent"), else_="unknown").label("outcome"),
    ).select_from(grouped.join(settled, sa.true()).join(sends, sa.true())).cte("facts").prefix_with(
        "MATERIALIZED")  # else each mention of an end looks it up again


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
