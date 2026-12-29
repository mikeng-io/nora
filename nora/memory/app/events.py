"""Settle the event of an admitted intention: what a revision keeps, who asked for it, and which
saved place a name is (docs/design/agenda/README.md «An event»)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import replace
from typing import Protocol

from nora.memory.app.admission_identity import AdmissionIdentity
from nora.memory.domain.admission import Admitted, Refusal, fields
from nora.memory.domain.admission_proposals import (
    CreateClaim,
    CreateIntention,
    IdentityAuthor,
    Revise,
    RowFacts,
)
from nora.memory.domain.events import Event, EventPlace

#: Location's answer to which saved place each name is, in a unit and among circles with every id
#: of their people.
PlaceNames = Callable[
    [str, Mapping[str, Collection[str]], Collection[str]],
    Awaitable[Mapping[str, tuple[str, str]]]]


class SavedPlaceNames(Protocol):
    async def named(
        self, unit: str, room: str | None, names: tuple[str, ...],
    ) -> Mapping[str, tuple[str, str]] | None:
        """The circle, empty for one a person saved for the unit, and id of the one saved place each
        name is, as `room` may be told. Both empty: a saved place not to be told, as a home. A name
        of none is left out. None when they cannot be read."""
        ...


class IntentionEvents:
    """What admission does with an intention's event and with the places of a plan. Without `places`
    nothing may set an event, and a revision still keeps what its base holds."""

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
        if isinstance(data, CreateClaim) and data.places and self._places is not None:
            claim = replace(data, places=await self._linked(data.places, choice.row, self._places))
            return replace(choice, proposal=replace(choice.proposal, replacement=claim)
                           if isinstance(choice.proposal, Revise) else claim)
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

    async def _placed(self, event: Event, row: RowFacts, places: SavedPlaceNames) -> Event:
        return replace(event, places=await self._linked(event.places, row, places))

    @staticmethod
    async def _linked(
        said: tuple[EventPlace, ...], row: RowFacts, places: SavedPlaceNames,
    ) -> tuple[EventPlace, ...]:
        names = tuple(place.name for place in said)
        found = await places.named(row.unit, row.origin_room, names) if names else {}
        if found is None:  # the names stand alone, and one of them may be a home: ask no map
            found, said = {}, tuple([
                place if place.looked_up else replace(place, town=None) for place in said])
        return tuple([
            EventPlace(place.name, entities=place.entities) if found.get(place.name) == ("", "")
            else replace(place, circle_id=circle or None, place_id=key or None)
            for place in said for circle, key in (found.get(place.name, ("", "")),)])


def _carrying(choice: Admitted, event: Event) -> Admitted:
    """The intention with its event, concerning who asked for it as well."""
    people = choice.row.identities
    if event.created_by is not None and event.created_by not in people:
        people = (*people, event.created_by)
    return replace(choice, row=replace(choice.row, event=event, identities=people))
