"""Route declaration of `presence` `activity`: what people do online, for a signed-in person."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from nora.domain.activity import MAX_WINDOW, Availability
from nora.domain.api import (
    CallerKind,
    ContractName,
    InvalidQueryError,
    Page,
    Read,
    ReadRequest,
)
from nora.people.app.activity_reads import ActivityReads, PersonActivity, ShownActivity
from nora.web.v1 import CollectionRoute, PersonRef

_ActivityKind = Literal["playing", "listening", "streaming", "voice", "custom", "milestone"]
_Id = Annotated[str, Field(min_length=1, max_length=128)]


class ActivityParams(BaseModel):
    """`since` and `until` ask for the past, at most 7 days of it; with neither it is now."""

    unit: _Id
    person: _Id | None = None
    kind: _ActivityKind | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None

    def window(self, now: datetime) -> tuple[datetime, datetime] | None:
        if self.since is None and self.until is None:
            return None
        if self.since is None or self.until is None or not (
                self.since < self.until and self.until - self.since <= MAX_WINDOW
                and self.since < now):
            raise InvalidQueryError("a window of the past that ends after it starts in 7 days")
        return self.since, min(self.until, now)


class ActivityEntry(BaseModel):
    """One thing somebody does or did online. Of now only `kind` and `title` are told."""

    model_config = ConfigDict(extra="forbid")

    kind: _ActivityKind = Field(description=(
        "`custom` is a status in their own words, told of now alone; `milestone`, such as an "
        "achievement, of the past alone."))
    title: str | None = Field(description="Null where it holds what is not shown.")
    since: datetime | None = None
    until: datetime | None = Field(None, description=(
        "Null for a milestone and for what had not ended. Without `end_confirmed` it ended by "
        "then, and perhaps before."))
    last_confirmed_at: datetime | None = Field(None, description=(
        "When it was last seen going on: nothing is known of after that."))
    end_confirmed: bool | None = None
    coverage: Literal["covered", "partial", "unavailable"] | None = Field(None, description=(
        "Whether its source was watched all the while. Null for a milestone."))


class ActivityItem(BaseModel):
    """What one source tells of one person: of now with how available they are, of the past with
    what they did there, oldest first."""

    model_config = ConfigDict(extra="forbid")

    person: PersonRef
    platform: str = Field(description="Where it was seen, such as `discord` or `steam`.")
    availability: Availability | None = Field(None, description=(
        "Of now alone. `unknown` is never offline, and being in a voice room says nothing of it."))
    observed_at: datetime | None = Field(None, description="Of now alone: when it was seen.")
    activities: list[ActivityEntry]


_DESCRIPTION = (
    "What the people of one `unit` do online, now or in a window of at most 7 days of the past. "
    "`person` keeps one person and `kind` one kind of activity. It is told to whoever is in the "
    "unit, as far as each person lets it be seen; somebody outside it and nobody at all answer the "
    "same, as nothing found. Who hides it, who has no account linked and whom nobody could ask "
    "are not told apart: each is left out, and `complete` is false. That is counted for each "
    "platform: somebody told of from one and not from another leaves it false too. An item without "
    "`activities` is of somebody who was watched there and did nothing. Where nothing could be "
    "told of anybody asked about it is `unavailable`, which never means that they did nothing.")


def _entry(shown: ShownActivity) -> ActivityEntry:
    return ActivityEntry.model_validate(vars(shown))


def _item(shown: PersonActivity) -> ActivityItem:
    return ActivityItem.model_validate({
        "person": PersonRef(id=shown.person_id, name=shown.name), "platform": shown.source,
        "availability": shown.availability, "observed_at": shown.observed_at,
        "activities": [_entry(one) for one in shown.activities]})


def activity_route(reads: ActivityReads) -> CollectionRoute[ActivityItem]:
    """Declare the unpaged `presence` `activity` list, for people alone."""

    async def _list(request: ReadRequest) -> Read[Page[ActivityItem]]:
        params = request.params
        if not isinstance(params, ActivityParams):
            raise TypeError("activity is read with ActivityParams")
        viewer = request.caller.require_person_id("activity route")
        window = params.window(reads.clock())
        if window is None:
            found = await reads.list_now(
                viewer, unit=params.unit, person=params.person, kind=params.kind)
        else:
            found = await reads.list_past(
                viewer, unit=params.unit, person=params.person, kind=params.kind,
                since=window[0], until=window[1])
        return found.map(lambda page: page.map(_item))

    return CollectionRoute(
        contract=ContractName.PRESENCE, collection="activity", stable_name="activity",
        summary="List what the people of a unit do online, now or in a window of the past.",
        item_type=ActivityItem, callers=frozenset({CallerKind.PERSON}), list_handler=_list,
        query_type=ActivityParams, paged=False, description=_DESCRIPTION)
