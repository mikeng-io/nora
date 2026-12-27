"""Route declarations for `management` `usage` and `passes`: what Nora did and what it took, for
whoever may manage settings (docs/design/web/control-panel.md). Neither tells a word, a person or a
room, and of private rooms only one sum for a whole month."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from nora.app.status_api import ByManagement
from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    InvalidCursorError,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.managed import OutcomeStatus
from nora.infra.sql.usage import KEPT, PassFacts, SqlUsage, UsageBy, Used
from nora.people import Reach
from nora.web.v1 import CollectionRoute

log = logging.getLogger("nora.app.usage_api")

_Unit = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
_Month = Annotated[str, StringConstraints(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")]
Occasion = Literal["called", "proactive", "wake", "review"]
PassEnd = Literal["done", "silent", "failed", "running", "unknown"]
Arrival = Literal["arrived", "partly", "not_arrived", "uncertain"]

#: The action that opens both reads.
MANAGE_SETTINGS = "manage_settings"

#: How long after a month its sum of private rooms is told, and how long before its first call is
#: deleted no more. A call is written when it ends and dated when it began, so the sum of a month
#: just over could still grow, and one being deleted shrinks: both would tell when.
_MARGIN = timedelta(days=1)


def manages_settings(reach: Reach) -> bool:
    """Whether they may manage the settings of this instance, which are held at the top alone."""
    return any(item.kind == "instance" and action.value == MANAGE_SETTINGS
               for item in reach.resources for action in item.actions)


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
    month: str
    grouping: UsageBy
    value: str | None = Field(
        description="The day, unit, job or model it is about, a model by the name of the one "
        "that answered where that is known. Null for the one sum of what "
        "belongs to no unit: private rooms, and work that serves no single unit.")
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
    """One month, told by one thing its calls have in common."""

    model_config = ConfigDict(extra="forbid")

    month: _Month
    grouping: UsageBy = "model"
    unit: _Unit | None = None


class PassModelItem(BaseModel):
    """What one model took in a pass."""

    name: str = Field(description="As it was asked for.")
    served_model: str | None = Field(
        description="The model that answered. Null where the provider did not say.")
    calls: int
    input_tokens: int | None = Field(description="Null where a provider did not tell.")
    output_tokens: int | None = Field(description="Null where a provider did not tell.")


class PassItem(BaseModel):
    """One pass of a unit that asked a model."""

    id: str
    began_at: datetime = Field(description="When it first asked a model.")
    seconds: float = Field(description="Until its last answer, leaving out its helpers.")
    unit: str
    unit_name: str
    occasion: Occasion | None = Field(
        description="What woke her. Null where the record does not say.")
    rule: str | None = Field(description="The rule that woke a `wake`, where there was one.")
    outcome: PassEnd
    models: list[PassModelItem]
    tools: list[str] = Field(description="The names of the tools it used, each once.")
    sent: Arrival | None = Field(description="Whether what it sent arrived. Null: it sent nothing.")
    trace_id: str | None = Field(description="Its trace, where one was made.")


class PassesQuery(BaseModel):
    """Those of one unit, or of all."""

    model_config = ConfigDict(extra="forbid")

    unit: _Unit | None = None


def _now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class UsageReads:
    """The record and what it takes to tell of it. Days and months are of `timezone`."""

    record: SqlUsage
    timezone: str
    unit_name: Callable[[str], str]
    clock: Callable[[], datetime] = _now_utc

    async def month(self, asked: UsageQuery) -> Page[UsageItem]:
        zone, first = ZoneInfo(self.timezone), date.fromisoformat(f"{asked.month}-01")
        since, until = (
            datetime(day.year, day.month, 1, tzinfo=zone)
            for day in (first, first + timedelta(days=31)))
        by = asked.grouping
        items = [
            _usage(asked, value, used, self.unit_name(value) if by == "unit" else None)
            for value, used in await self.record.used(
                by, since=since, until=until, timezone=self.timezone, unit=asked.unit)]
        if asked.unit is not None:
            return Page(items=tuple(items), order="value")
        now = self.clock()
        settled = until + _MARGIN <= now <= since + KEPT - _MARGIN
        if settled and (rest := await self.record.used_outside_units(since=since, until=until)):
            items.append(_usage(asked, None, rest, None))
        return Page(items=tuple(items), order="value", complete=settled)

    async def passes(
        self, unit: str | None, cursor: str | None, limit: int,
    ) -> Page[PassItem]:
        found = await self.record.unit_passes(
            limit=limit + 1, before=_before(cursor, unit), unit=unit)
        more, found = len(found) > limit, found[:limit]
        return Page(
            items=tuple(self._pass(one) for one in found), order="began_at desc",
            next_cursor=encode_cursor({
                "v": 1, "u": unit, "at": found[-1].began.astimezone(UTC).isoformat(),
                "p": found[-1].id}) if more else None)

    def _pass(self, one: PassFacts) -> PassItem:
        return PassItem(
            id=one.id, began_at=one.began,
            seconds=(one.ended - one.began).total_seconds(),
            unit=one.unit, unit_name=self.unit_name(one.unit), occasion=_occasion(one),
            rule=one.trigger_rule, outcome=_end(one),
            models=[PassModelItem(name=m.model, served_model=m.served, calls=m.calls,
                                  input_tokens=m.input_tokens,
                                  output_tokens=m.output_tokens) for m in one.models],
            tools=list(dict.fromkeys(one.tools)), sent=_sent(one.deliveries),
            trace_id=one.trace_id)


def _usage(asked: UsageQuery, value: str | None, used: Used, name: str | None) -> UsageItem:
    return UsageItem(
        id=f"{asked.month}/" + ("no-unit" if value is None else f"{asked.grouping}/{value}"),
        month=asked.month, grouping=asked.grouping, value=value, name=name,
        calls=used.calls, failed_calls=used.failed,
        input_tokens=used.input_tokens, cached_tokens=used.cached_tokens,
        output_tokens=used.output_tokens, calls_without_tokens=used.without_tokens,
        calls_without_price=used.without_price,
        calls_without_served_model=used.without_served,
        costs=[Cost(currency=cost.currency, list_price=cost.listed,
                    amount=format(cost.amount.normalize(), "f")) for cost in used.costs])


def _occasion(one: PassFacts) -> Occasion | None:
    known: dict[str | None, Occasion] = {
        "called": "called", "proactive": "proactive", "wake": "wake", "review": "review"}
    by_job: dict[str, Occasion] = {"remembering": "wake", "reviewing": "review"}
    return known.get(one.occasion) or by_job.get(one.job)


def _end(one: PassFacts) -> PassEnd:
    """How it ended by what was recorded of it, and unknown where nothing was."""
    if "failure" in one.outputs or one.claim_states & {"released", "parked"}:
        return "failed"
    if "claimed" in one.claim_states:
        return "running"
    if one.last_outcome != "ok":
        return "failed"
    if one.deliveries or "closed" in one.claim_states or one.job == "reviewing":
        return "done"
    return "silent" if "silence" in one.outputs else "unknown"


def _sent(verdicts: tuple[str, ...]) -> Arrival | None:
    if not verdicts:
        return None
    if "uncertain" in verdicts:
        return "uncertain"
    if "done" not in verdicts:
        return "not_arrived"
    return "partly" if "failed" in verdicts else "arrived"


def _before(cursor: str | None, unit: str | None) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    data = decode_cursor(cursor)
    at, last = data.get("at"), data.get("p")
    if (set(data) != {"v", "u", "at", "p"} or data["v"] != 1 or data["u"] != unit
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
) -> tuple[CollectionRoute[Any], ...]:
    """Declare `management` `usage` and `passes`. `by_management` says who may manage settings;
    anybody else is answered as if there were none."""

    async def _told(request: ReadRequest, source: str, page: Callable[[], Any]) -> Read[Any]:
        observed_at, scope = reads.clock(), Scope(kind=ScopeKind.SELF)

        async def _read(theirs: bool) -> Any:
            return await page() if theirs else None

        def answer(outcome: ReadOutcome, payload: Any = None) -> Read[Any]:
            return Read(outcome=outcome, payload=payload, observed_at=observed_at, source=source,
                        scope=scope)

        try:
            outcome, found = await by_management(request.caller, _read)
        except InvalidCursorError:
            raise
        except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
            log.error("%s read unavailable: %s", source, type(exc).__name__)
            return answer(ReadOutcome.UNAVAILABLE)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return answer(ReadOutcome.UNAVAILABLE)
        if found is None:
            return answer(ReadOutcome.NOTHING_FOUND)
        return answer(ReadOutcome.OK, found)

    async def _usage_page(request: ReadRequest) -> Read[Page[UsageItem]]:
        return await _told(request, "management.usage", lambda: reads.month(request.params))

    async def _passes_page(request: ReadRequest) -> Read[Page[PassItem]]:
        return await _told(request, "management.passes", lambda: reads.passes(
            request.params.unit, request.cursor, request.limit or DEFAULT_PAGE_LIMIT))

    return (
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="usage", stable_name="usage",
            summary="Tell what Nora's calls of models took in one month.",
            item_type=UsageItem, callers=frozenset({CallerKind.PERSON}),
            list_handler=_usage_page, query_type=UsageQuery, item_name="part of the usage",
            description="What the calls of models took in one `month`, by day, unit, job or "
            "model, with their cost at the price of that time; for whoever may manage settings, "
            "and nothing found for anybody else. What belongs to no unit, private rooms among "
            "it, is one sum without a day, told from a day after the month is over until its "
            "first calls are deleted; before and after that the answer is not complete.",
        ),
        CollectionRoute(
            contract=ContractName.MANAGEMENT, collection="passes", stable_name="passes",
            summary="List the passes in which Nora asked a model.",
            item_type=PassItem, callers=frozenset({CallerKind.PERSON}),
            list_handler=_passes_page, query_type=PassesQuery, paged=True, item_name="pass",
            description="The passes in which Nora asked a model, the latest first: when, what "
            "woke her, in which unit, how it ended, which models and tools, and whether what she "
            "sent arrived. Never what was said or by whom, and none of a private room. For "
            "whoever may manage settings, and nothing found for anybody else.",
        ),
    )
