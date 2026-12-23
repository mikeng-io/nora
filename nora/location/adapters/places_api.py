"""Route declarations for saved places on Nora's v1 API: the `presence` `places` collection, and
the `intake` operations by which a person saves, renames and removes one."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, TypeVar, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from nora.domain.api import (
    DEFAULT_PAGE_LIMIT,
    Caller,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationRequest,
    Page,
    Read,
    ReadRequest,
)
from nora.domain.identity import room_handle
from nora.domain.lineage import room_key
from nora.location.app.places import PlaceOperations, PlaceReads
from nora.location.domain.saved_places import (
    NAME_MAX,
    NOTE_MAX,
    RADIUS_MAX_M,
    RADIUS_MIN_M,
    PlaceAsk,
    PlaceKind,
    PlaceOperationKind,
    PlaceOutcome,
    PlaceReason,
    PlaceRecord,
    ShownPlace,
)
from nora.web.v1 import (
    CollectionRoute,
    OperationKindSpec,
    OperationRoute,
    PersonRef,
    RoomRef,
)

T = TypeVar("T")
U = TypeVar("U")

RoomLabel = Callable[[str, str], str]

#: One line of words: no blank ends and no control characters.
_LINE = r"^[^\s\x00-\x1f\x7f-\x9f\u2028\u2029](?:[^\x00-\x1f\x7f-\x9f\u2028\u2029]*" \
        r"[^\s\x00-\x1f\x7f-\x9f\u2028\u2029])?$"
Name = Annotated[str, StringConstraints(min_length=1, max_length=NAME_MAX, pattern=_LINE)]
Note = Annotated[str, StringConstraints(min_length=1, max_length=NOTE_MAX, pattern=_LINE)]
Ref = Annotated[str, StringConstraints(pattern=r"^[a-z]+:[0-9a-f]{12}$")]


class PlaceCoordinate(BaseModel):
    """Where a saved place is: the place's own point, never a person's position."""

    model_config = ConfigDict(extra="forbid", strict=True)

    latitude: Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
    longitude: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]


class PlaceItem(BaseModel):
    """A place kept in the location circle of `room`. `people` are those whose home it is.
    `saved_at` and `note` are null for a place the provider holds, and so is `saved_by`, also when
    the caller no longer shares with who saved it. `revision` is there for its saver alone."""

    id: str
    name: str
    kind: PlaceKind
    people: list[PersonRef]
    room: RoomRef
    coordinate: PlaceCoordinate
    radius_m: float | None = None
    note: str | None = None
    saved_by: PersonRef | None = None
    saved_at: datetime | None = None
    revision: int | None = None


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: PlaceOperationKind


class SavePlaceOperation(_Op):
    """Saves a place into the location circle of `room`, one of the caller's by its id."""

    kind: Literal["save_place"]
    room: Ref
    name: Name
    note: Note | None = None
    coordinate: PlaceCoordinate
    radius_m: Annotated[float, Field(ge=RADIUS_MIN_M, le=RADIUS_MAX_M)] | None = None


class RenamePlaceOperation(_Op):
    """Gives a place the caller saved another name."""

    kind: Literal["rename_place"]
    subject: Ref
    revision: int
    name: Name


class RemovePlaceOperation(_Op):
    """Removes a place the caller saved, for everyone and for Nora."""

    kind: Literal["remove_place"]
    subject: Ref
    revision: int


class PlaceOperationItem(BaseModel):
    """How an operation on a place ended. `subject` is the place, the new one after a save, and
    `revision` the place's own as it stands, when the caller may change it."""

    id: str
    kind: PlaceOperationKind
    subject: str | None = None
    outcome: PlaceOutcome
    reason: PlaceReason | None = None
    revision: int | None = None
    recorded_at: datetime


_KINDS: tuple[tuple[str, type[_Op]], ...] = (
    ("save_place", SavePlaceOperation), ("rename_place", RenamePlaceOperation),
    ("remove_place", RemovePlaceOperation),
)


def _item(shown: ShownPlace, room_label: RoomLabel) -> PlaceItem:
    place, saver = shown.place, shown.saved_by
    return PlaceItem(
        id=place.id, name=place.name, kind=shown.kind,
        people=[PersonRef(id=person, name=name) for person, name in shown.people],
        room=RoomRef(id=room_handle(room_key(*shown.room)), name=room_label(*shown.room) or None),
        coordinate=PlaceCoordinate(latitude=place.lat, longitude=place.lng),
        radius_m=place.radius_m, note=place.note,
        saved_by=None if saver is None else PersonRef(id=saver[0], name=saver[1]),
        saved_at=place.saved_at, revision=shown.revision,
    )


def _operation_item(record: PlaceRecord) -> PlaceOperationItem:
    return PlaceOperationItem(
        id=record.id, kind=record.kind, outcome=record.outcome, reason=record.reason,
        subject=record.subject, revision=record.revision, recorded_at=record.recorded_at)


def _map(answer: Read[T], project: Callable[[T], U]) -> Read[U]:
    payload = project(answer.payload) if answer.payload is not None else None
    return cast("Read[U]", replace(cast("Any", answer), payload=payload))


def _person_id(caller: Caller) -> str:
    if caller.person_id is None:
        raise ValueError("saved places require a person caller")
    return caller.person_id


def _ask(body: Any) -> PlaceAsk:
    if isinstance(body, SavePlaceOperation):
        return PlaceAsk(id=str(body.id), kind=body.kind, room=body.room, name=body.name,
                        note=body.note, lat=body.coordinate.latitude, lng=body.coordinate.longitude,
                        radius_m=body.radius_m)
    if isinstance(body, RenamePlaceOperation):
        return PlaceAsk(id=str(body.id), kind=body.kind, subject=body.subject,
                        revision=body.revision, name=body.name)
    if isinstance(body, RemovePlaceOperation):
        return PlaceAsk(id=str(body.id), kind=body.kind, subject=body.subject,
                        revision=body.revision)
    raise TypeError("unexpected place operation payload")


def places_route(reads: PlaceReads, room_label: RoomLabel) -> CollectionRoute[PlaceItem]:
    """Declare `GET /v1/presence/places` and its one item, for a signed-in person."""

    def _shown(place: ShownPlace) -> PlaceItem:
        return _item(place, room_label)

    async def _list(request: ReadRequest) -> Read[Page[PlaceItem]]:
        read = await reads.list(_person_id(request.caller), cursor=request.cursor,
                                limit=request.limit or DEFAULT_PAGE_LIMIT)
        return _map(read, lambda page: cast(
            "Page[PlaceItem]", replace(cast("Any", page), items=tuple(map(_shown, page.items)))))

    async def _get(request: ReadRequest) -> Read[PlaceItem]:
        if request.item_id is None:
            raise ValueError("a place read requires its id")
        return _map(await reads.item(_person_id(request.caller), request.item_id), _shown)

    return CollectionRoute(
        contract=ContractName.PRESENCE, collection="places", stable_name="places",
        item_type=PlaceItem, callers=frozenset({CallerKind.PERSON}), list_handler=_list,
        item_handler=_get, paged=True,
        description=(
            "Homes and saved places of the location circles the caller shares now, by id. A "
            "home is a saved place where somebody who shares with the caller lives. A place of "
            "any other circle is nothing found."),
    )


def place_operations_route(operations: PlaceOperations) -> OperationRoute:
    """Declare location's kinds on `POST /v1/intake/operations`, and their records."""

    async def _submit(request: OperationRequest) -> OperationAnswer[PlaceOperationItem]:
        answer = await operations.apply(_person_id(request.caller), _ask(request.payload))
        payload = None if answer.payload is None else _operation_item(answer.payload)
        return cast("OperationAnswer[PlaceOperationItem]",
                    replace(cast("Any", answer), payload=payload))

    async def _get(request: ReadRequest) -> Read[PlaceOperationItem]:
        if request.item_id is None:
            raise ValueError("an operation read requires its id")
        return _map(await operations.get_operation(_person_id(request.caller), request.item_id),
                    _operation_item)

    return OperationRoute(
        contract=ContractName.INTAKE, stable_name="place_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=tuple(OperationKindSpec(kind, model) for kind, model in _KINDS),
        result_type=PlaceOperationItem, submit_handler=_submit, get_handler=_get,
    )
