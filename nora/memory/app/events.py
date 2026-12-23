"""Settle the event of an admitted intention: what a revision keeps, who asked for it, and which
saved place a name is (docs/design/agenda/README.md «An event»)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import replace
from typing import Protocol

from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.admission import Admitted, Refusal, fields
from nora.memory.domain.admission_proposals import CreateIntention, IdentityAuthor, RowFacts
from nora.memory.domain.events import Event, EventPlace

#: Location's answer to which saved place each name is, in a unit and among circles with every id
#: of their people.
PlaceNames = Callable[
    [str, Mapping[str, Collection[str]], Collection[str]],
    Awaitable[Mapping[str, tuple[str, str]]]]


class SavedPlaceNames(Protocol):
    async def named(
        self, unit: str, room: str | None, names: tuple[str, ...],
    ) -> Mapping[str, tuple[str, str]]:
        """The circle, empty for one a person saved for the unit, and id of the one saved place each
        name is, among those `room` may be told of. A name of none or of several is left out, and
        so is one that cannot be told and where somebody lives."""
        ...


class IntentionEvents:
    """What admission does with an intention's event. Without `places` nothing may set one, and
    a revision still keeps what its base holds."""

    def __init__(
        self, identity: AdmissionIdentity, places: SavedPlaceNames | None = None,
        *, timezone: str,
    ) -> None:
        self._identity = identity
        self._places = places
        self._timezone = timezone

    @property
    def writable(self) -> bool:
        return self._places is not None

    async def settle(
        self, choice: Admitted, rows: Mapping[str, RowFacts], identities: Mapping[str, str | None],
    ) -> Admitted | Refusal:
        """The admitted intention with its event, or why the event cannot stand."""
        data = fields(choice.proposal)
        if not isinstance(data, CreateIntention):
            return choice
        held = choice.base.event if choice.base is not None else None
        serves = any(link.type == "serves" for link in data.links)
        if data.event is None:
            if held is None:
                return choice
            return (Refusal("illegal_endpoints", "event") if serves and self.writable
                    else _carrying(choice, held))
        if self._places is None:
            return Refusal("invalid_field", "event")
        said = data.event.event
        if (said and said.as_said()) != (held and held.as_said()) and not data.citations:
            return Refusal("missing_evidence", "event")
        if said is None:
            return choice
        if serves:
            return Refusal("illegal_endpoints", "event")
        asked_by = held.created_by if held is not None else None
        if said.created_by is not None:
            named = identities.get(said.created_by)
            if named is None:
                return Refusal("unresolved_identity", "event.created_by")
            if asked_by not in (None, named):
                return Refusal("illegal_transition", "event.created_by")
            if asked_by is None and not await self._wrote_one(named, data.citations, rows):
                return Refusal("invalid_field", "event.created_by")
            asked_by = named
        event = replace(said, created_by=asked_by,
                        zone=self._timezone if said.day is not None else None)
        settled = _carrying(choice, await self._placed(event, choice.row, self._places))
        return replace(settled, deliveries=tuple([
            _carrying(extra, await self._placed(event, extra.row, self._places))
            for extra in choice.deliveries]))

    async def _wrote_one(
        self, person: str, citations: tuple[str, ...], rows: Mapping[str, RowFacts],
    ) -> bool:
        for key in citations:
            author = rows[key].author if key in rows else None
            if isinstance(author, IdentityAuthor) and (
                await self._identity.identity(author.id) == person
            ):
                return True
        return False

    @staticmethod
    async def _placed(event: Event, row: RowFacts, places: SavedPlaceNames) -> Event:
        names = tuple(place.name for place in event.places)
        found = await places.named(row.unit, row.origin_room, names) if names else {}
        return replace(event, places=tuple([
            EventPlace(place.name, circle or None, key or None) for place in event.places
            for circle, key in (found.get(place.name, ("", "")),)]))


def _carrying(choice: Admitted, event: Event) -> Admitted:
    """The intention with its event, concerning who asked for it as well."""
    people = choice.row.identities
    if event.created_by is not None and event.created_by not in people:
        people = (*people, event.created_by)
    return replace(choice, row=replace(choice.row, event=event, identities=people))
