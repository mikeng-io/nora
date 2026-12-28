"""The record of what each call of a model took: written by the running Nora, read for whoever may
manage settings, and deleted by its age. A read tells what belongs to no unit as one sum a month
and never as a day's or a pass, because it is what happened in private rooms."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, get_args

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from nora.domain.graph_stimuli import WakeKind
from nora.domain.model_names import same_model
from nora.domain.usage import CallError, ModelCall
from nora.infra.list_prices import Price
from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    GRAPH_STIMULUS_CLAIM,
    INTENTION,
    NORA_ACT,
    NORA_PASS_OUTPUT,
)
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.one_pass import PassSteps, kept, pass_steps, tool_of, verdict_of
from nora.infra.sql.prices import ANSWERED, price_columns, price_of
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
PassReason = Literal[CallError, "not_delivered", "refused"]
#: The failures a pass notes where it was not let do what it meant to, or a provider would not.
_REFUSED = ("veto", "refused", "refused_commit", "content_filtered", "guardrail_intervened")

#: How many passes are looked at for a page of those of one end: one that finds few says where to
#: go on.
_MOST_LOOKED = 5000
#: No pass lasts longer, so that one is known to have begun before a time by its calls after it.
_LONGEST_PASS = timedelta(days=1)

_C, _P = MODEL_CALL.c, MODEL_PRICE.c
_OUT, _ACT, _CLAIM = NORA_PASS_OUTPUT.c, NORA_ACT.c, GRAPH_STIMULUS_CLAIM.c
_MILLION = 1_000_000


@dataclass(frozen=True, slots=True)
class CallRow:
    """A measured call and whose it is. Without a unit nothing leads to its pass or trace."""

    call: ModelCall
    unit: str | None
    pass_id: str | None
    occasion: str | None = None
    woken_by: Mapping[WakeKind, int] | None = None


@dataclass(frozen=True, slots=True, order=True)
class Cost:
    """In one currency, at the makers' list prices or at those the operator set."""

    currency: str
    listed: bool
    amount: Decimal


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
    claims: int = 0
    intentions: int = 0
    reason: PassReason | None = None
    woken_by: Mapping[WakeKind, int] | None = None
    taken_up_again: PassPlace | None = None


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
                {name: value for name, value in asdict(row.call).items() if name != "span_id"} | {
                    "unit_key": row.unit, "pass_id": row.pass_id, "occasion": row.occasion,
                    "woken_by": row.woken_by,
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
            held = {row.model: price_of(row) for row in (await conn.execute(latest)).all()}
            new = [price_columns(price) for price in prices if held.get(price.model) != price]
            if new:
                await conn.execute(pg_insert(MODEL_PRICE).values(
                    source="listed", valid_from=sa.func.now(), **{
                        name: sa.bindparam(name) for name in new[0]}), new)
        return len(new)

    async def used(
        self, by: UsageBy, *, since: datetime, until: datetime, timezone: str,
        unit: str | None = None,
    ) -> list[tuple[str, Used]]:
        """What the units' calls took between the two times, by one thing they have in common."""
        key: sa.ColumnElement[Any] = {
            "day": sa.cast(sa.cast(sa.func.timezone(timezone, _C.at), sa.Date), sa.Text),
            "unit": _C.unit_key, "job": _C.job, "model": ANSWERED}[by]
        found: dict[str, Used] = {}
        for value, used in await self._sums(
            key, _C.at >= since, _C.at < until,
            _C.unit_key.is_not(None) if unit is None else _C.unit_key == unit,
        ):
            found[value] = both(found.get(value, Used()), used)
        return sorted(found.items())

    async def used_outside_units(self, *, since: datetime, until: datetime) -> Used | None:
        """One sum of what belongs to no unit, over a time that the caller chose to tell of."""
        total: Used | None = None
        for _, used in await self._sums(
            sa.literal(""), _C.unit_key.is_(None), _C.at >= since, _C.at < until,
        ):
            total = used if total is None else both(total, used)
        return total

    async def _sums(
        self, key: sa.ColumnElement[Any], *which: sa.ColumnElement[bool],
    ) -> list[tuple[str, Used]]:
        within = sa.and_(*which)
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
            sa.select(ANSWERED).select_from(MODEL_CALL).where(within).distinct())).scalars().all()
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
        ).select_from(MODEL_CALL.outerjoin(named, named.c.name == ANSWERED).outerjoin(
            price, sa.true())).where(within).group_by("key", price.c.currency, price.c.source)

    async def unit_passes(
        self, *, limit: int, before: PassPlace | None = None, unit: str | None = None,
        units: Collection[str] | None = None,
        kind: PassKind | None = None, outcome: PassEnd | None = None,
        since: datetime | None = None, until: datetime | None = None,
    ) -> tuple[list[PassFacts], PassPlace | None]:
        """The passes of `units` that asked a model, the latest begun first, and where to go on,
        None at the end. Those of one time are told by their id: a row's own number counts the
        calls of private rooms too."""
        look = limit + 1 if outcome is None else _MOST_LOOKED
        places = _places(look, before, unit, units, kind, since, until)
        facts = _facts(_C.pass_id == places.c.pass_id, of=places).lateral("facts")
        page = sa.select(facts, places.c.position).select_from(places.join(facts, sa.true()))
        if outcome is not None:
            # The last one looked at comes along whatever its end: the next page goes on there.
            page = page.where(sa.or_(facts.c.outcome == outcome, places.c.position == look))
        # By the order the places come in, not by their number, so that it stops once it has enough.
        page = page.order_by(places.c.at.desc(), places.c.pass_id.desc()).limit(limit + 1)
        async with self._engine.connect() as conn:
            rows = (await conn.execute(_whole(page.subquery("page")))).all()
        found = [_read(row) for row in rows[:limit] if outcome in (None, row.outcome)]
        if len(rows) > limit:
            return found, (rows[limit - 1].began, rows[limit - 1].pass_id)
        if rows and rows[-1].position == look:
            return found, (rows[-1].began, rows[-1].pass_id)
        return found, None

    async def unit_pass(self, id_: str) -> tuple[PassFacts, PassSteps, Used] | None:
        """One of a unit's passes with each thing it did and what its calls took. None where there
        is none, and a call of a private room names no pass at all."""
        async with self._engine.connect() as conn:
            row = (await conn.execute(_whole(
                _facts(_C.pass_id == id_).subquery("page")))).one_or_none()
            if row is None:
                return None
            found = _read(row)
            steps = await pass_steps(conn, found.unit, id_)
        used = Used()
        for _, some in await self._sums(
            sa.literal(""), _C.pass_id == id_, _C.unit_key == found.unit,
        ):
            used = both(used, some)
        return found, steps, used

    async def pass_counts(self, *, since: datetime, asked: datetime, timezone: str) -> Counted:
        """Count the passes begun from `since` on, and apart those begun from `asked` on."""
        one = _facts(_C.at >= since - _LONGEST_PASS).cte("facts").prefix_with(
            "MATERIALIZED").c  # else each mention of an end looks it up again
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


async def cut_off(conn: AsyncConnection, pass_ids: Collection[str]) -> None:
    """Note of these passes that the end of their process cut them off, on the last call each made:
    a call that was under way then is in no record where the process was killed. Why that call
    failed stays where it is known, and so does that the time of its turn was up."""
    if pass_ids:
        last = sa.select(_C.id).distinct(_C.pass_id).where(
            _C.pass_id.in_(pass_ids), _C.job != "helping",
        ).order_by(_C.pass_id, _C.at.desc(), _C.id.desc())
        await conn.execute(sa.update(MODEL_CALL).where(
            _C.id.in_(last), _C.outcome != "timeout",
            sa.func.coalesce(_C.error_type, "error") == "error",
        ).values(error_type="restarted"))


async def taken_up(conn: AsyncConnection, pass_ids: Collection[str], by: str) -> None:
    """Note that the pass `by` takes up what these left undone, where none did before it. One of
    them that never got to ask a model is in no list, so what it had taken up is now with `by`."""
    if pass_ids:
        listed = MODEL_CALL.alias("listed").c
        await conn.execute(sa.update(MODEL_CALL).where(sa.or_(
            sa.and_(_C.pass_id.in_(pass_ids), _C.taken_up_by.is_(None)), sa.and_(
                _C.taken_up_by.in_(pass_ids),
                ~sa.exists().where(listed.pass_id == _C.taken_up_by)),
        )).values(taken_up_by=by))


def _places(
    limit: int, before: PassPlace | None, unit: str | None, units: Collection[str] | None,
    kind: PassKind | None, since: datetime | None, until: datetime | None,
) -> sa.Subquery:
    """The first call of each pass, the latest first, with its number in that order."""
    earlier = MODEL_CALL.alias("earlier").c
    order = (_C.at.desc(), _C.pass_id.desc())
    return sa.select(
        _C.at, _C.pass_id, sa.func.row_number().over(order_by=order).label("position"),
    ).where(
        _C.pass_id.is_not(None),
        _C.unit_key.is_not(None) if unit is None else _C.unit_key == unit,
        sa.true() if units is None else _C.unit_key.in_(units),
        ~sa.exists().where(earlier.pass_id == _C.pass_id, sa.tuple_(
            earlier.at, earlier.id) < sa.tuple_(_C.at, _C.id)),
        *(() if before is None else (sa.tuple_(_C.at, _C.pass_id) < before,)),
        *(() if kind is None else (_C.occasion.in_(_OCCASIONS[kind]),)),
        *(() if since is None else (_C.at >= since,)),
        *(() if until is None else (_C.at < until,)),
    ).order_by(*order).limit(limit).subquery("places")


def _facts(
    which: sa.ColumnElement[bool], of: sa.FromClause | None = None,
) -> sa.Select[Any]:
    """How each pass among these calls went. Nothing else says how one ended."""
    # A helper works on after the pass that sent it has ended.
    own = _C.job != "helping"
    ends = _C.at + _C.duration_ms * sa.text("interval '1 millisecond'")
    latest = (own.desc(), _C.at.desc(), _C.id.desc())

    def of_last(column: sa.ColumnElement[Any]) -> sa.ColumnElement[Any]:
        return sa.func.array_agg(pg.aggregate_order_by(column, *latest))[1]

    grouped = sa.select(
        _C.pass_id, sa.func.min(_C.unit_key).label("unit"), sa.func.min(_C.at).label("began"),
        sa.func.coalesce(sa.func.max(ends).filter(own), sa.func.max(ends)).label("ended"),
        sa.func.min(_C.occasion).filter(
            _C.occasion.in_(get_args(PassOccasion))).label("occasion"),
        of_last(sa.or_(_C.outcome != "ok", _C.error_type.is_not(None))).label("broke"),
        of_last(_C.error_type).label("error_type"),
        sa.func.max(_C.taken_up_by).label("taken_up_by"),
    ).where(_C.pass_id.is_not(None), _C.unit_key.is_not(None), which,
            ).group_by(_C.pass_id).correlate(of).subquery()
    calls = grouped.c

    # One row at a time by the pass, and none once the end is known: whether a row may be seen
    # costs more than all else here.
    def left(kind: str) -> sa.ScalarSelect[bool]:
        return sa.select(sa.true()).where(
            _OUT.unit == calls.unit, _OUT["pass"] == calls.pass_id, _OUT.output_kind == kind,
            _OUT.state == "live", graph_visible(NORA_PASS_OUTPUT)).limit(1).scalar_subquery()

    # False where nothing it sent arrived, for sure; NULL where it sent nothing.
    sends = sa.select(sa.func.bool_or(verdict_of() != "failed").label("arrived")).where(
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
        calls.pass_id, calls.unit, calls.began, calls.occasion, calls.error_type,
        calls.taken_up_by, arrived,
        sa.extract("epoch", calls.ended - calls.began).label("seconds"),
        sa.case(*((calls.occasion.in_(occasions), kind)
                  for kind, occasions in _OCCASIONS.items())).label("kind"),
        sa.case(
            (claims.undone, "failed"), (left("failure"), "failed"), (claims.claimed, "running"),
            (sa.or_(calls.broke, ~arrived), "failed"),
            (sa.or_(claims.closed, calls.occasion == "review", arrived), "done"),
            # Its claims are another's now, so nothing but this says that it did not end them.
            (calls.taken_up_by.is_not(None), "failed"),
            (left("silence"), "silent"), else_="unknown").label("outcome"),
    ).select_from(grouped.join(settled, sa.true()).join(sends, sa.true()))


def _whole(page: sa.Subquery) -> sa.Select[Any]:
    """These passes with all else that a list tells of each, in the one read."""
    one, first = page.c, (_C.at, _C.id)
    calls = sa.select(
        sa.func.json_agg(pg.aggregate_order_by(sa.func.json_build_array(
            _C.model, _C.served_model, _C.input_tokens, _C.output_tokens), *first)).label("models"),
        sa.func.array_agg(pg.aggregate_order_by(_C.trace_id, *first)).filter(
            _C.trace_id.is_not(None))[1].label("trace_id"),
        sa.func.array_agg(_C.woken_by).filter(_C.woken_by.is_not(None))[1].label("woken_by"),
    ).where(_C.pass_id == one.pass_id).lateral("calls")
    left = sa.select(
        sa.func.array_agg(pg.aggregate_order_by(tool_of(), _OUT.asserted_at, _OUT.id)).filter(
            _OUT.output_kind == "tool_call").label("tools"),
        sa.func.bool_or(_OUT.content[0].astext.in_(_REFUSED)).filter(
            _OUT.output_kind == "failure").label("refused"),
    ).where(_OUT.unit == one.unit, _OUT["pass"] == one.pass_id, _OUT.state == "live",
            _OUT.output_kind.in_(("tool_call", "failure")), graph_visible(NORA_PASS_OUTPUT),
            ).lateral("left_behind")
    sends = sa.select(sa.func.array_agg(verdict_of())).where(
        _ACT.unit == one.unit, _ACT["pass"] == one.pass_id, _ACT.act_kind == "delivery",
        _ACT.state == "live", graph_visible(NORA_ACT)).scalar_subquery()
    rule = sa.select(sa.func.max(_CLAIM.trigger_rule)).where(
        _CLAIM.pass_id == one.pass_id).scalar_subquery()
    later = MODEL_CALL.alias("later").c
    again = sa.select(sa.func.min(later.at)).where(
        later.pass_id == one.taken_up_by, later.unit_key == one.unit).scalar_subquery()
    return sa.select(
        page, calls, left, sends.label("deliveries"), rule.label("rule"), again.label("again"),
        kept(CLAIM, one.unit, one.pass_id).label("claims"),
        kept(INTENTION, one.unit, one.pass_id).label("intentions"),
    ).select_from(page.join(calls, sa.true()).join(left, sa.true())).order_by(
        one.began.desc(), one.pass_id.desc())


def _read(row: Any) -> PassFacts:
    models: dict[tuple[str, str | None], list[tuple[int | None, int | None]]] = {}
    for model, served, used, made in row.models:
        models.setdefault((model, served), []).append((used, made))
    failed = row.outcome == "failed"
    return PassFacts(
        row.pass_id, row.unit, row.began, float(row.seconds), row.occasion, row.kind, row.outcome,
        trace_id=row.trace_id, models=tuple(
            PassModel(*name, len(some), _told(used for used, _ in some),
                      _told(made for _, made in some)) for name, some in models.items()),
        trigger_rule=row.rule, tools=tuple(tool for tool in row.tools or () if tool),
        deliveries=tuple(row.deliveries or ()), claims=row.claims, intentions=row.intentions,
        reason=_reason(row) if failed else None, woken_by=row.woken_by,
        taken_up_again=(row.again, row.taken_up_by) if failed and row.again else None)


def _reason(row: Any) -> PassReason:
    """What is known of why it failed. `error` says that it did and nothing more."""
    if row.error_type not in (None, "error"):
        known: CallError = row.error_type
        return known
    return "refused" if row.refused else "not_delivered" if row.arrived is False else "error"


def both(one: Used, other: Used) -> Used:
    added = {name: getattr(one, name) + getattr(other, name) for name in (
        "calls", "failed", "input_tokens", "cached_tokens", "output_tokens",
        "without_tokens", "without_price", "without_served")}
    costs: dict[tuple[str, bool], Decimal] = {}
    for cost in (*one.costs, *other.costs):
        at = cost.currency, cost.listed
        costs[at] = costs.get(at, Decimal(0)) + cost.amount
    return Used(**added, costs=tuple(sorted(Cost(*at, amount) for at, amount in costs.items())))


def _told(counts: Any) -> int | None:
    """The sum, or None where one of them is not known: a part would read as the whole."""
    known = list(counts)
    return None if None in known else sum(known)
