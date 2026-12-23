"""Route declaration for `graph` `offers`: a unit's open offers, and one by its id."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any, Literal, cast

from pydantic import BaseModel

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadRequest,
)
from nora.memory.adapters.api import ClaimListParams, _map_page_read, _viewer_id
from nora.memory.app.api_reads import ActivePerson
from nora.memory.app.offers import OfferReads, ShownOffer
from nora.web.v1 import CollectionRoute, PersonRef, RoomRef


class OfferListParams(ClaimListParams):
    """Typed query parameters for `GET /v1/graph/offers`: the unit, as for claims."""


class OfferOption(BaseModel):
    """One option and who picked it. `label` is null where Nora may not say it."""

    id: str
    label: str | None
    picked_by: list[PersonRef]


class OfferItem(BaseModel):
    """A fixed set of options Nora put to `people` about one matter. Those of them who may speak
    in `room` pick one until it closes, and may change it until then: `mine` is the caller's."""

    id: str
    #: The intention that waits for the answer, by the id a thread and its `next` give it.
    intention: str
    question: str | None
    options: list[OfferOption]
    people: list[PersonRef]
    room: RoomRef
    #: An `invitation` asks who comes: its options are `going`, `maybe` and `no`.
    kind: Literal["choice", "invitation"]
    state: Literal["open", "closed", "replaced"]
    #: The offer that took its place, when it is `replaced`.
    replaced_by: str | None = None
    #: When it closes if not everyone has picked before; null when only that closes it.
    until: datetime | None = None
    #: Whether the caller may `pick` now, or change their pick.
    can_pick: bool
    mine: str | None = None


def _refs(people: tuple[ActivePerson, ...]) -> list[PersonRef]:
    return [PersonRef(id=person.id, name=person.name) for person in people]


def offer_item(shown: ShownOffer) -> OfferItem:
    return OfferItem(
        id=shown.id, intention=shown.intention, question=shown.question,
        people=_refs(shown.people), mine=shown.mine,
        options=[OfferOption(id=option.id, label=option.label, picked_by=_refs(option.picked_by))
                 for option in shown.options],
        room=RoomRef(id=shown.room[0], name=shown.room[1]),
        kind=cast("Any", shown.kind), state=shown.state, replaced_by=shown.replaced_by,
        until=shown.until, can_pick=shown.can_pick)


def offers_route(reads: OfferReads) -> CollectionRoute[OfferItem]:
    """Declare the `graph` `offers` collection for a signed-in person."""
    async def _list(request: ReadRequest) -> Read[Page[OfferItem]]:
        if not isinstance(request.params, OfferListParams):
            raise TypeError("list_offers requires OfferListParams")
        return _map_page_read(await reads.list_offers(
            _viewer_id(request), unit=request.params.unit,
            limit=request.limit or DEFAULT_PAGE_LIMIT), offer_item)

    async def _get(request: ReadRequest) -> Read[OfferItem]:
        if request.item_id is None:
            raise TypeError("get_offer requires an item id")
        result = await reads.get_offer(_viewer_id(request), offer_id=request.item_id)
        payload = offer_item(result.payload) if result.payload is not None else None
        return cast("Read[OfferItem]", replace(cast("Any", result), payload=payload))

    return CollectionRoute(
        contract=ContractName.GRAPH, collection="offers", stable_name="offers",
        item_type=OfferItem, callers=frozenset({CallerKind.PERSON}), list_handler=_list,
        item_handler=_get, query_type=OfferListParams,
        description="A unit's open offers, for whoever may see the matter each is about. One that "
                    "has closed stays readable by its id.")
