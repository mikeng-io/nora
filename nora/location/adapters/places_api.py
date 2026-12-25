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
    NamedRoom,
    OperationAnswer,
    OperationRequest,
    Page,
    Read,
    ReadRequest,
)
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
PrimaryRoom = Callable[[str, str], str]

#: One line of words: no blank ends, and no character that is not seen, such as one of no width or
#: one that turns the direction of the text.
_UNSEEN = r"\p{Cc}\p{Cf}\p{Zl}\p{Zp}"
_LINE = rf"^[^\s{_UNSEEN}](?:[^{_UNSEEN}]*[^\s{_UNSEEN}])?$"
Name = Annotated[str, StringConstraints(min_length=1, max_length=NAME_MAX, pattern=_LINE)]
Note = Annotated[str, StringConstraints(min_length=1, max_length=NOTE_MAX, pattern=_LINE)]
Ref = Annotated[str, StringConstraints(max_length=128, pattern=r"^[a-z]+:[0-9a-f]{12}$")]
Unit = Annotated[str, StringConstraints(min_length=1, max_length=128,
                                        pattern=r"^[^\s\x00](?:[^\x00]*[^\s\x00])?$")]


class PlaceCoordinate(BaseModel):
    """Where a saved place is: the place's own point, never a person's position."""

    model_config = ConfigDict(extra="forbid", strict=True)

    latitude: Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
    longitude: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]


class PlaceItem(BaseModel):
    """A place somebody saved lies in `unit`; one the provider holds has a `room` that stands for
    its location circle, and `people` whose home it is. `saved_by` is null for the provider's and
    once whoever saved it left the unit. `revision` is there for whoever may remove it."""

    id: str
    name: str
    kind: PlaceKind
    people: list[PersonRef]
    unit: str | None = None
    unit_primary: Annotated[bool, Field(description=(
        "Whether the primary unit holds it, so that a message can be about it. The provider's "
        "may be held in several units."))]
    room: RoomRef | None = None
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
    """Saves a place for `unit`, one the caller belongs to; everybody in it sees the place."""

    kind: Literal["save_place"]
    unit: Unit
    name: Name
    note: Note | None = None
    coordinate: PlaceCoordinate
    radius_m: Annotated[float, Field(ge=RADIUS_MIN_M, le=RADIUS_MAX_M)] | None = None


class RenamePlaceOperation(_Op):
    """Gives a place the caller saved another name. One the provider holds is no such place here,
    as it is for `remove_place`: it is changed at the provider."""

    kind: Literal["rename_place"]
    subject: Ref
    revision: int
    name: Name


class RemovePlaceOperation(_Op):
    """Removes a place, for everyone and for Nora: one the caller saved, or one of their unit
    whose saver no longer belongs to it."""

    kind: Literal["remove_place"]
    subject: Ref
    revision: int


class PlaceOperationItem(BaseModel):
    """How an operation on a place ended. `subject` is the place, the new one after a save, and
    `revision` the place's own as it stands, for a caller who may change it."""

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


def _item(
    shown: ShownPlace, room_label: RoomLabel | None, primary_room: PrimaryRoom | None,
    primary_unit: str | None,
) -> PlaceItem:
    room = None if shown.room is None else NamedRoom.of(shown.room, room_label, primary_room)
    saver = shown.saved_by
    return PlaceItem(
        id=shown.id, name=shown.name, kind=shown.kind, unit=shown.unit,
        unit_primary=primary_unit is not None and primary_unit in shown.units,
        people=[PersonRef(id=person, name=name) for person, name in shown.people],
        room=None if room is None else RoomRef(id=room.id, name=room.name),
        coordinate=PlaceCoordinate(latitude=shown.lat, longitude=shown.lng),
        radius_m=shown.radius_m, note=shown.note,
        saved_by=None if saver is None else PersonRef(id=saver[0], name=saver[1]),
        saved_at=shown.saved_at, revision=shown.revision,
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
        return PlaceAsk(id=str(body.id), kind=body.kind, unit=body.unit, name=body.name,
                        note=body.note, lat=body.coordinate.latitude, lng=body.coordinate.longitude,
                        radius_m=body.radius_m)
    if isinstance(body, RenamePlaceOperation):
        return PlaceAsk(id=str(body.id), kind=body.kind, subject=body.subject,
                        revision=body.revision, name=body.name)
    if isinstance(body, RemovePlaceOperation):
        return PlaceAsk(id=str(body.id), kind=body.kind, subject=body.subject,
                        revision=body.revision)
    raise TypeError("unexpected place operation payload")


def places_route(
    reads: PlaceReads, room_label: RoomLabel | None = None,
    primary_room: PrimaryRoom | None = None, primary_unit: Callable[[], str | None] | None = None,
) -> CollectionRoute[PlaceItem]:
    """Declare `GET /v1/presence/places` and its one item, for a signed-in person."""

    def _shown(place: ShownPlace) -> PlaceItem:
        return _item(place, room_label, primary_room, primary_unit and primary_unit())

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
        summary="List the saved places the caller may see.",
        item_type=PlaceItem, callers=frozenset({CallerKind.PERSON}), list_handler=_list,
        item_handler=_get, paged=True,
        description=(
            "The places people saved for the units the caller belongs to, and the provider's in "
            "the location circles they share now, by id. A home is a provider's place where "
            "somebody who shares with the caller lives. Any other place is nothing found."),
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
