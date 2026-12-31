"""Route declarations for `management` `usage`, `passes` and `pass-counts`: what Nora did and what
it took, for whoever may manage settings (docs/design/web/control-panel.md). None tells a word, a
person or a room, and of private rooms only one sum for a whole month."""

from __future__ import annotations

import functools
import logging
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from nora import memory
from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.model import NativeTool, ToolGroup
from nora.app.operator_caller import PEOPLE_ALONE
from nora.app.status_api import ByManagement, managed_read
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    InvalidCursorError,
    Page,
    Read,
    ReadRequest,
    decode_cursor,
    encode_cursor,
)
from nora.domain.graph_stimuli import WakeKind
from nora.domain.values import now_utc
from nora.infra.sql.one_pass import Deed, ToolError, ToolUse, Verdict
from nora.infra.sql.prices import plain
from nora.infra.sql.usage import (
    KEPT,
    Did,
    PassEnd,
    PassFacts,
    PassKind,
    PassOccasion,
    PassPlace,
    PassReason,
    SqlUsage,
    UsageBy,
    Used,
    both,
)
from nora.web.v1 import CollectionRoute

log = logging.getLogger("nora.app.usage_api")

_Unit = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
_Day = Annotated[date, Field(ge=date(2000, 1, 1), lt=date(2100, 1, 1))]
_Month = Annotated[str, StringConstraints(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")]
Arrival = Literal["arrived", "partly", "not_arrived", "uncertain"]


def _number(given: object) -> object:
    """A query is text."""
    return int(given) if isinstance(given, str) and given.isdecimal() else given


#: How many days, today the last of them.
_Days = Annotated[Literal[14, 30], BeforeValidator(_number)]

#: How long after a month its sum of private rooms is told, and how long before its first call is
#: deleted no more. A call is written when it ends and dated when it began, so the sum of a month
#: just over could still grow, and one being deleted shrinks: both would tell when.
_MARGIN = timedelta(days=1)


class Cost(BaseModel):
    """What the priced calls cost, in one currency and from one kind of price."""

    currency: str = Field(description="Its three-letter code.")
    amount: str = Field(description="A decimal number, not rounded.")
    list_price: bool = Field(
        description="Whether it is reckoned at the makers' public list prices, and not at what "
        "was set for this instance. The first list price of a model is also taken for calls before "
        "it. What was really paid can be less, by a plan, or more: a long context and what is "
        "written to a cache can cost more than this price.")


class UsageItem(BaseModel):
    """What the calls of one day, unit, job or model took. Tokens are the sum of what the
    providers told."""

    id: str
    month: str | None = Field(description="The month asked for. Null where days were.")
    days: int | None = Field(description="How many days were asked for. Null where a month was.")
    grouping: UsageBy
    value: str | None = Field(
        description="The day, unit, job or model it is about, a model by the name of the one "
        "that answered where that is known. Null for the one sum of what "
        "belongs to no unit now: private rooms, work that serves no single unit, and a unit "
        "that is off.")
    name: str | None = Field(description="What people are shown a unit as. Null for all else.")
    calls: int
    failed_calls: int
    input_tokens: int = Field(description="Those read from a cache included.")
    cached_tokens: int
    output_tokens: int
    calls_without_tokens: int = Field(
        description="Calls whose tokens are not known. With any, the sums are not whole.")
    calls_without_served_model: int = Field(
        description="Calls of which only the model asked for is known, and not which answered.")
    calls_without_price: int = Field(
        description="Calls of a model that had no price then. With any, or with any calls "
        "without tokens, the cost is not whole.")
    costs: list[Cost] = Field(description="Empty where nothing is priced, which is not free.")


class UsageQuery(BaseModel):
    """One month or the last days, one of the two, told by one thing the calls have in common."""

    model_config = ConfigDict(extra="forbid")

    month: _Month | None = None
    days: _Days | None = None
    grouping: UsageBy = "model"
    unit: _Unit | None = None

    @model_validator(mode="after")
    def _one_time(self) -> UsageQuery:
        if (self.month is None) == (self.days is None):
            raise ValueError("name a month or a number of days")
        return self


class PassModelItem(BaseModel):
    """What one model took in a pass."""

    name: str = Field(description="As it was asked for.")
    served_model: str | None = Field(
        description="The model that answered. Null where the provider did not say.")
    calls: int
    input_tokens: int | None = Field(description="Null where a provider did not tell.")
    output_tokens: int | None = Field(description="Null where a provider did not tell.")


class WakeCount(BaseModel):
    kind: WakeKind
    count: int


class LookCount(BaseModel):
    kind: ToolGroup
    count: int = Field(description="How many times she looked, not how much she found.")


class PassKept(BaseModel):
    """How much it wrote down that is still held, and nothing of what."""

    claims: int = Field(description="What she took to be so.")
    intentions: int = Field(description="What she means to do.")


class LaterPass(BaseModel):
    id: str
    began_at: datetime


class PassItem(BaseModel):
    """One pass of a unit that asked a model."""

    id: str
    began_at: datetime = Field(description="When it first asked a model.")
    seconds: float = Field(description="Until its last answer, leaving out its helpers.")
    unit: str
    unit_name: str
    occasion: PassOccasion | None = Field(
        description="What woke her. Null where the record does not say.")
    kind: PassKind | None = Field(
        description="An `answer` where she was called, a `reflection` for a wake or a review, "
        "`own` where she began by herself. Null where the record does not say.")
    rule: str | None = Field(description="The rule that woke a `wake`, where there was one.")
    outcome: PassEnd = Field(
        description="`failed` also where nothing it sent arrived. Where that is uncertain it is "
        "`done`, and `sent` says so.")
    reason: PassReason | None = Field(
        description="Why it failed, and null where it did not. `restarted`: the process it ran in "
        "ended. `provider_error`, `provider_timeout`, `rate_limited`: its last call of a model "
        "failed so. `refused`: she was not let do what it was for. `not_delivered`: nothing it "
        "sent arrived. `error`: that it failed is known and nothing more.")
    took_up: list[WakeCount] | None = Field(
        description="What new things it took up, the most first. Null where that is not known.")
    looks: list[LookCount] = Field(
        description="What she looked things up in, the most first.")
    kept: PassKept
    taken_up_again: LaterPass | None = Field(
        description="The next pass that took up what this one left undone, where it failed and "
        "one is known.")
    models: list[PassModelItem]
    tools: list[str] = Field(description="The names of the tools it used, each once.")
    sent: Arrival | None = Field(description="Whether what it sent arrived. Null: it sent nothing.")
    trace_id: str | None = Field(description="Its trace, where one was made.")


class PassCallItem(BaseModel):
    """One call of a model."""

    at: datetime
    job: str = Field(description="What it was for, as `usage` tells it.")
    model: str = Field(description="As it was asked for.")
    served_model: str | None = Field(
        description="The model that answered. Null where the provider did not say.")
    seconds: float
    outcome: Literal["ok", "failed", "timeout"]
    input_tokens: int | None = Field(description="Null where the provider did not tell.")
    cached_tokens: int | None = Field(description="Those of the input read from a cache.")
    output_tokens: int | None = Field(description="Null where the provider did not tell.")


class ResultSize(BaseModel):
    unit: Literal["things", "bytes"]
    amount: int


class PassToolItem(BaseModel):
    """One use of a tool. What was asked of it and what it gave are not told."""

    at: datetime
    tool: str = Field(description="Its name.")
    kind: ToolGroup | None = Field(
        description="Null for a tool that is not hers, or no longer, as is what it does.")
    does: Literal["looks", "changes"] | None
    state: Verdict
    seconds: float | None = Field(description="Null where it was not measured.")
    result_size: ResultSize | None = Field(
        description="How much it gave. Null where it was not measured.")
    error: ToolError | None = Field(description="Null where it did not fail.")


class PassSendingItem(BaseModel):
    """One thing it sent. What, and to whom, is not told."""

    at: datetime
    platform: str | None = Field(
        description="Where it went to the room she was in. Null for any other place.")
    verdict: Literal["arrived", "not_arrived", "uncertain"]


class PassActItem(BaseModel):
    """One thing it did besides sending."""

    at: datetime
    act: Deed = Field(description="`outside_tool` is one of a server that is not Nora's own.")
    state: Literal["done", "failed", "uncertain"]


class PassDetail(PassItem):
    """All that the record may tell of one pass: each thing in the order of time."""

    calls: list[PassCallItem]
    uses: list[PassToolItem]
    sendings: list[PassSendingItem]
    acts: list[PassActItem]
    costs: list[Cost] = Field(description="Empty where nothing is priced, which is not free.")
    calls_without_tokens: int = Field(
        description="With any, the cost is not whole.")
    calls_without_price: int = Field(description="With any, the cost is not whole.")


class PassesQuery(BaseModel):
    """Those of all, or of one unit, one kind, one outcome or one day of Nora's."""

    model_config = ConfigDict(extra="forbid")

    unit: _Unit | None = None
    kind: PassKind | None = None
    outcome: PassEnd | None = None
    date: _Day | None = None


class PassNumbers(BaseModel):
    """How many passes, by what she did in them."""

    answered: int = Field(description="She was called, and it is done.")
    reflected: int = Field(description="A wake or a review, done.")
    own: int = Field(description="She began by herself, and it is done.")
    silent: int = Field(description="She was called or began by herself, and chose to say nothing.")
    failed: int = Field(
        description="Any that failed, those among them of which nothing sent arrived.")


class DayNumbers(PassNumbers):
    date: str
    middle_seconds: float | None = Field(
        description="The median time of the day's answers. Null where there was none.")


class HourNumbers(PassNumbers):
    hour: int = Field(ge=0, le=23)


class UnitNumbers(PassNumbers):
    unit: str
    unit_name: str


class PassCount(BaseModel):
    """What she did in the last days, today among them, in units alone."""

    id: str
    days: list[DayNumbers] = Field(
        description="Twice as many as asked for, to compare, the oldest first and today last. One "
        "before the record began is left out.")
    hours: list[HourNumbers] = Field(description="Each hour of the clock over the days asked for.")
    units: list[UnitNumbers] = Field(
        description="Each unit in which she did anything in the days asked for, the most first.")
    middle_seconds: float | None = Field(
        description="The median time of all answers of the days asked for.")
    middle_seconds_before: float | None = Field(
        description="The same of as many days before them.")
    uncounted: int = Field(
        description="Passes of the days asked for that still run, or of which the record does not "
        "tell the end or what woke her. They are in no other number.")
    uncounted_before: int = Field(description="The same of as many days before them.")


class PassCountsQuery(BaseModel):
    """How many days to count."""

    model_config = ConfigDict(extra="forbid")

    days: _Days = 14


@dataclass(frozen=True)
class UsageReads:
    """The record and what it takes to tell of it. Days and months are of `timezone`."""

    record: SqlUsage
    timezone: str
    unit_name: Callable[[str], str]
    #: One that is off is not told of by itself; what it used stays in every sum. None: all are on.
    units_on: Callable[[], Collection[str] | None] = lambda: None
    clock: Callable[[], datetime] = now_utc

    def _shown(self, unit: str) -> bool:
        on = self.units_on()
        return on is None or unit in on

    async def usage(self, asked: UsageQuery) -> Page[UsageItem]:
        by = asked.grouping
        if asked.days is not None:
            # Each day is told with as many before them, to compare; all else of the days alone.
            since = self._midnight(self._first(asked.days * (2 if by == "day" else 1)))
            until = self._midnight(self._today() + timedelta(days=1))
        else:
            first = date.fromisoformat(f"{asked.month}-01")
            since, until = (self._midnight(day.replace(day=1))
                            for day in (first, first + timedelta(days=31)))
        if asked.unit is not None and not self._shown(asked.unit):
            return Page(items=(), order="value")
        told = await self.record.used(
            by, since=since, until=until, timezone=self.timezone, unit=asked.unit)
        off = [used for value, used in told if by == "unit" and not self._shown(value)]
        items = [_usage(asked, value, used, self.unit_name(value) if by == "unit" else None)
                 for value, used in told if by != "unit" or self._shown(value)]
        settled = asked.unit is not None
        if asked.unit is None and asked.days is None:
            now = self.clock()
            settled = until + _MARGIN <= now <= since + KEPT - _MARGIN
            if settled and (rest := await self.record.used_outside_units(since=since, until=until)):
                off.append(rest)
        # Units that are off are one sum. Work of no unit joins it only for a settled month, and is
        # otherwise left out, whether there is any.
        if off:
            items.append(_usage(asked, None, functools.reduce(both, off), None))
        return Page(items=tuple(items), order="value", complete=settled)

    async def passes(
        self, asked: PassesQuery, cursor: str | None, limit: int,
    ) -> Page[PassItem]:
        since = None if asked.date is None else self._midnight(asked.date)
        until = None if asked.date is None else self._midnight(asked.date + timedelta(days=1))
        found, following = await self.record.unit_passes(
            limit=limit, before=_before(cursor, asked), kind=asked.kind,
            unit=asked.unit, units=self.units_on(),
            outcome=asked.outcome, since=since, until=until)
        return Page(
            items=tuple(self._pass(one) for one in found), order="began_at desc",
            next_cursor=None if following is None else encode_cursor({
                **_narrowed(asked), "at": following[0].astimezone(UTC).isoformat(),
                "p": following[1]}))

    async def one(self, id_: str) -> PassDetail | None:
        # What no database holds, it would refuse to look for.
        if len(id_) > 128 or not id_.isprintable():
            return None
        found = await self.record.unit_pass(id_)
        if found is None or not self._shown(found[0].unit):
            return None
        facts, steps, used = found
        sent = {"done": "arrived", "failed": "not_arrived", "uncertain": "uncertain"}
        return PassDetail.model_validate({
            **self._pass(facts).model_dump(),
            "calls": [{
                "at": call.at, "job": call.job, "model": call.model, "served_model": call.served,
                "seconds": call.duration_ms / 1000, "outcome": call.outcome,
                "input_tokens": call.input_tokens, "cached_tokens": call.cached_tokens,
                "output_tokens": call.output_tokens} for call in steps.calls],
            "uses": [_use(use) for use in steps.uses],
            "sendings": [{"at": act.at, "platform": act.platform, "verdict": sent[act.verdict]}
                         for act in steps.acts if act.did is None],
            "acts": [{"at": act.at, "act": act.did, "state": act.verdict}
                     for act in steps.acts if act.did is not None],
            "costs": _costs(used), "calls_without_tokens": used.without_tokens,
            "calls_without_price": used.without_price})

    async def counts(self, days: int) -> Page[PassCount]:
        today, asked, first = self._today(), self._first(days), self._first(2 * days)
        told = await self.record.pass_counts(
            since=self._midnight(first), asked=self._midnight(asked), timezone=self.timezone)
        if told.since is None:
            first = today + timedelta(days=1)
        else:
            first = max(first, told.since.astimezone(ZoneInfo(self.timezone)).date())
        shown = [first + timedelta(days=n) for n in range((today - first).days + 1)]
        units = sorted(((sum(_numbers(did).values()), unit) for unit, did in told.units.items()),
                       key=lambda one: (-one[0], one[1]))
        return Page(order="id", items=(PassCount(
            id=str(days),
            days=[DayNumbers(date=day.isoformat(), middle_seconds=did.middle_seconds,
                             **_numbers(did))
                  for day in shown for did in (told.days.get(day, Did()),)],
            hours=[HourNumbers(hour=hour, **_numbers(told.hours.get(hour, Did())))
                   for hour in range(24)],
            units=[UnitNumbers(unit=unit, unit_name=self.unit_name(unit),
                               **_numbers(told.units[unit])) for number, unit in units
                   if number and self._shown(unit)],
            middle_seconds=told.now.middle_seconds,
            middle_seconds_before=told.before.middle_seconds, uncounted=told.now.rest,
            uncounted_before=told.before.rest),))

    def _today(self) -> date:
        return self.clock().astimezone(ZoneInfo(self.timezone)).date()

    def _first(self, days: int) -> date:
        """The first of so many days, of which today is the last."""
        return self._today() - timedelta(days=days - 1)

    def _midnight(self, day: date) -> datetime:
        return datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(self.timezone))

    def _pass(self, one: PassFacts) -> PassItem:
        looked = Counter(tool.group for name in one.tools
                         if (tool := declared_tool(name)) is not None and tool.looks_up)
        return PassItem(
            reason=one.reason, looks=[
                LookCount(kind=kind, count=count) for kind, count in looked.most_common()],
            took_up=None if one.woken_by is None else [
                WakeCount(kind=kind, count=count)
                for kind, count in Counter(one.woken_by).most_common()],
            kept=PassKept(claims=one.claims, intentions=one.intentions),
            taken_up_again=None if one.taken_up_again is None else LaterPass(
                began_at=one.taken_up_again[0], id=one.taken_up_again[1]),
            id=one.id, began_at=one.began,
            seconds=one.seconds, unit=one.unit, unit_name=self.unit_name(one.unit),
            occasion=one.occasion, kind=one.kind, rule=one.trigger_rule, outcome=one.outcome,
            models=[PassModelItem(name=m.model, served_model=m.served, calls=m.calls,
                                  input_tokens=m.input_tokens,
                                  output_tokens=m.output_tokens) for m in one.models],
            tools=list(dict.fromkeys(one.tools)), sent=_sent(one.deliveries),
            trace_id=one.trace_id)


def _usage(asked: UsageQuery, value: str | None, used: Used, name: str | None) -> UsageItem:
    of = "no-unit" if value is None else f"{asked.grouping}/{value}"
    return UsageItem(
        id=f"{asked.month or asked.days}/{of}", month=asked.month, days=asked.days,
        grouping=asked.grouping, value=value, name=name,
        calls=used.calls, failed_calls=used.failed,
        input_tokens=used.input_tokens, cached_tokens=used.cached_tokens,
        output_tokens=used.output_tokens, calls_without_tokens=used.without_tokens,
        calls_without_price=used.without_price,
        calls_without_served_model=used.without_served,
        costs=_costs(used))


def declared_tool(name: str) -> NativeTool | None:
    """What is declared of a tool of hers, a wake's included. None for any other."""
    return NATIVE_TOOLS.get(name) or memory.wire.WAKE_VERB_NAMES.get(name)


def _use(use: ToolUse) -> dict[str, Any]:
    tool = declared_tool(use.tool)
    size = {"unit": "things", "amount": 0} if use.found_nothing else (
        None if use.size is None else {"unit": "bytes", "amount": use.size})
    return {"at": use.at, "tool": use.tool, "kind": tool.group if tool else None,
            "does": tool.does if tool else None, "state": use.state, "seconds": use.seconds,
            "result_size": size, "error": use.error}


def _costs(used: Used) -> list[Cost]:
    return [Cost(currency=cost.currency, list_price=cost.listed, amount=plain(cost.amount))
            for cost in used.costs]


def _numbers(did: Did) -> dict[str, int]:
    return {name: getattr(did, name) for name in PassNumbers.model_fields}


def _narrowed(asked: PassesQuery) -> dict[str, Any]:
    """What a cursor is good for: the same question alone."""
    return {"v": 1, "u": asked.unit, "k": asked.kind, "o": asked.outcome,
            "d": None if asked.date is None else asked.date.isoformat()}


def _sent(verdicts: tuple[str, ...]) -> Arrival | None:
    if not verdicts:
        return None
    if "uncertain" in verdicts:
        return "uncertain"
    if "done" not in verdicts:
        return "not_arrived"
    return "partly" if "failed" in verdicts else "arrived"


def _before(cursor: str | None, asked: PassesQuery) -> PassPlace | None:
    if cursor is None:
        return None
    data = decode_cursor(cursor)
    at, last = data.get("at"), data.get("p")
    if (data != {**_narrowed(asked), "at": at, "p": last}
            or not isinstance(at, str) or not isinstance(last, str) or "\0" in last):
        raise InvalidCursorError("invalid passes cursor")
    try:
        when = datetime.fromisoformat(at)
    except ValueError as exc:
        raise InvalidCursorError("invalid passes cursor") from exc
    if when.utcoffset() != timedelta(0):
        raise InvalidCursorError("invalid passes cursor")
    return when, last


def usage_routes(
    reads: UsageReads, *, by_management: ByManagement,
    callers: frozenset[CallerKind] = PEOPLE_ALONE,
) -> tuple[CollectionRoute[Any], ...]:
    """Declare the three. `by_management` says who may manage settings;
    anybody else is answered as if there were none."""

    async def _told(request: ReadRequest, source: str, page: Callable[[], Any]) -> Read[Any]:
        return await managed_read(request, source, page, by_management=by_management,
                                  clock=reads.clock, log=log)

    async def _usage_page(request: ReadRequest) -> Read[Page[UsageItem]]:
        return await _told(request, "management.usage", lambda: reads.usage(request.params))

    async def _passes_page(request: ReadRequest) -> Read[Page[PassItem]]:
        return await _told(request, "management.passes", lambda: reads.passes(
            request.params, request.cursor, request.limit or DEFAULT_PAGE_LIMIT))

    async def _one_pass(request: ReadRequest) -> Read[PassDetail]:
        return await _told(request, "management.passes",
                           lambda: reads.one(request.item_id or ""))

    async def _counts_page(request: ReadRequest) -> Read[Page[PassCount]]:
        return await _told(request, "management.pass_counts",
                           lambda: reads.counts(request.params.days))

    return (
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="pass-counts", stable_name="pass_counts",
            summary="Count what Nora did in the last days.",
            item_type=PassCount, callers=callers,
            list_handler=_counts_page, query_type=PassCountsQuery, item_name="count of passes",
            description="One item: how many passes there were on each day, at each hour and in "
            "each unit, by what she did in them, and how long an answer took, for the last `days`. "
            "Days and hours are of her own time zone. None of a private room is in any number. For "
            "whoever may manage settings, and nothing found for anybody else.",
        ),
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="usage", stable_name="usage",
            summary="Tell what Nora's calls of models took in one month or the last days.",
            item_type=UsageItem, callers=callers,
            list_handler=_usage_page, query_type=UsageQuery, item_name="part of the usage",
            description="What the calls of models took in one `month` or the last `days`, one of "
            "the two, by day, unit, job or model, with their cost at the price of that time; for "
            "whoever may manage settings, and nothing found for anybody else. What belongs to "
            "no unit, private rooms among it, is one sum without a day, told from a day after the "
            "month is over until its first calls are deleted; before and after that the "
            "answer is not complete. "
            "By `days` it is never told, so that answer is never complete: today is the last of "
            "them, and the days themselves are told with as many before them, to compare.",
        ),
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="passes", stable_name="passes",
            summary="List the passes in which Nora asked a model.",
            item_type=PassItem, callers=callers,
            list_handler=_passes_page, query_type=PassesQuery, paged=True, item_name="pass",
            item_handler=_one_pass, detail_type=PassDetail,
            description="The passes in which Nora asked a model, the latest first: when, what "
            "woke her, in which unit, how it ended, which models and tools, and whether what she "
            "sent arrived. Never what was said or by whom, and none of a private room. Of one "
            "kind, outcome or day a page may hold few or none and still name the next. One "
            "is told with each thing it did, and one of a private room as if it was not there. For "
            "whoever may manage settings, and nothing found for anybody else.",
        ),
    )
