"""Route declarations for `management` reads of oneself, the people one may see, and rooms."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
)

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
from nora.domain.managed import ManagedAccount, ManagedPerson, OutcomeStatus
from nora.domain.managed_ports import BindingStore, TopologySource
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reads import (
    RoomLabel,
    ViewableRoom,
    list_own_accounts,
    list_own_rooms,
    read_own_identity,
)
from nora.people.app.people_in_reach import PeopleInReach, SeenPeople
from nora.people.app.recognition import OwnRecognition, RecognitionOperations
from nora.people.domain.people_in_reach import (
    KnownPerson,
    Look,
    LookEyes,
    LookMouth,
    LookShape,
)
from nora.web.v1 import CollectionRoute, PersonRef, SubCollectionRoute

T = TypeVar("T")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_IDENTITIES_SOURCE = "people.identities"
_RECOGNITION_SOURCE = "people.recognition"
_ACCOUNTS_SOURCE = "people.accounts"
_ROOMS_SOURCE = "people.rooms"
_REACH_SOURCE = "people.in_reach"
_MEMBERS_SOURCE = "people.members"


class RecognitionItem(BaseModel):
    """The holder's own recognition: off, on, or not started (this deployment
    recognises nobody)."""

    state: Literal["off", "on", "not_started"]
    since: datetime | None


class LookItem(BaseModel):
    """How a person chose to be drawn, `hue` in degrees. What is null they left open."""

    model_config = ConfigDict(extra="forbid", strict=True)

    hue: Annotated[float, Field(ge=0, lt=360, allow_inf_nan=False)] | None
    shape: LookShape | None
    eyes: LookEyes | None
    mouth: LookMouth | None


class IdentityItem(BaseModel):
    """One person the caller may see; `self` marks the caller, and `look` is null until that
    person chose one. `recognition` is the holder's alone: on their own record it is present,
    null when it could not be read; elsewhere it is absent."""

    id: str
    name: str | None
    self: bool
    look: LookItem | None
    recognition: RecognitionItem | None = None

    @model_serializer(mode="wrap")
    def _holder_only(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if "recognition" not in self.model_fields_set:
            data.pop("recognition", None)
        return data


class AccountItem(BaseModel):
    """One platform account bound to the asking person: carries no identifier."""

    id: str
    platform: str
    label: str | None = None


class RoomItem(BaseModel):
    """One group room the asking person may view: carries no conversation or guild id."""

    id: str
    name: str | None = None
    platform: str
    unit: str

    @model_serializer(mode="wrap")
    def _omit_missing_name(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if data.get("name") is None:
            data.pop("name", None)
        return data


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _unavailable_read(source: str, observed_at: datetime) -> Read[T]:
    return Read(
        outcome=ReadOutcome.UNAVAILABLE,
        payload=None,
        observed_at=observed_at,
        source=source,
        scope=_SELF_SCOPE,
        failed_sources=(source,),
        complete=False,
    )


def _nothing_found_read(source: str, observed_at: datetime) -> Read[T]:
    return Read(
        outcome=ReadOutcome.NOTHING_FOUND,
        payload=None,
        observed_at=observed_at,
        source=source,
        scope=_SELF_SCOPE,
    )


def _look(look: Look | None) -> LookItem | None:
    return None if look is None else LookItem.model_validate({
        "hue": look.hue, "shape": look.shape, "eyes": look.eyes, "mouth": look.mouth})


def _project_identity(
    person: ManagedPerson, own: OwnRecognition | None, look: Look | None,
) -> IdentityItem:
    """The holder's own record, which always says recognition."""
    shown = None if own is None else RecognitionItem(state=own.state, since=own.since)
    return IdentityItem.model_validate({
        "id": person.person_id, "name": person.display_name or None, "self": True,
        "look": _look(look), "recognition": shown})


def _project_known(person: KnownPerson) -> IdentityItem:
    """Somebody else's record, which never says recognition."""
    return IdentityItem.model_validate({
        "id": person.id, "name": person.name or None, "self": False,
        "look": _look(person.look)})


def _project_account(account: ManagedAccount) -> AccountItem:
    return AccountItem(
        id=account.account_id,
        platform=account.platform,
        label=account.label or None,
    )


class RoomsQuery(BaseModel):
    """`person` keeps the rooms where the caller sees that person."""

    person: str | None = Field(default=None, min_length=1, max_length=128)


def _project_room(room: ViewableRoom) -> RoomItem:
    return RoomItem(
        id=room.id,
        name=room.name,
        platform=room.platform,
        unit=room.unit,
    )


def _after(request: ReadRequest, bound: dict[str, str]) -> str | None:
    """The id a cursor stopped at; one minted for another list is refused."""
    if request.cursor is None:
        return None
    data = decode_cursor(request.cursor)
    after = data.pop("after", None)
    if data != bound or not isinstance(after, str):
        raise InvalidCursorError("invalid people cursor")
    return after


def _people_page(
    people: Sequence[KnownPerson], request: ReadRequest, bound: dict[str, str],
) -> tuple[Sequence[KnownPerson], str | None]:
    """One page of `people`, and the cursor to the next, which holds an id and never a name."""
    after, start = _after(request, bound), 0
    if after is not None:
        places = {person.id: index for index, person in enumerate(people)}
        if after not in places:  # gone since, or never shown: one answer for both
            raise InvalidCursorError("invalid people cursor")
        start = places[after] + 1
    taken = people[start:start + (request.limit or DEFAULT_PAGE_LIMIT)]
    more = start + len(taken) < len(people)
    return taken, encode_cursor({**bound, "after": taken[-1].id}) if more else None


def identities_route(
    *,
    bindings: BindingStore,
    recognition: RecognitionOperations | None = None,
    people: PeopleInReach | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[IdentityItem]:
    """Declare the `management` `identities` collection and one-item read route for a person.
    The caller's own record needs no access store, so without `people`, or while it cannot
    answer, it is given alone and the read is partial, as when recognition cannot be read."""

    async def _own(
        person: ManagedPerson, seen: SeenPeople | None,
    ) -> tuple[IdentityItem, tuple[str, ...]]:
        own = None if recognition is None else await recognition.own(person.person_id)
        failed = (_RECOGNITION_SOURCE,) if own is None else ()
        me = None if seen is None else seen.people.get(person.person_id)
        return _project_identity(person, own, None if me is None else me.look), failed

    async def _read(
        request: ReadRequest,
        *, alone: bool,
    ) -> tuple[ManagedPerson | None, SeenPeople | None, tuple[str, ...]]:
        """The caller, whom they see unless `alone`, and what failed. The caller is read last."""
        caller, seen = request.caller.person_id, None
        if people is not None and caller is not None:
            seen = await (people.alone(caller) if alone else people.seen_by(caller))
        _, person = await read_own_identity(request.caller, bindings=bindings)
        return person, seen, () if seen is not None else (_REACH_SOURCE,)

    async def _list_identities(request: ReadRequest) -> Read[Page[IdentityItem]]:
        observed_at = clock()
        # The caller comes first, so a page of one needs no answer about anybody else.
        first = request.limit == 1 and request.cursor is None
        person, seen, failed = await _read(request, alone=first)
        if person is None:
            return _unavailable_read(_IDENTITIES_SOURCE, observed_at)
        if seen is None and request.cursor is not None:
            return _unavailable_read(_REACH_SOURCE, observed_at)
        others = () if seen is None else seen.others()
        shown = [KnownPerson(person.person_id, person.display_name),
                 *(other for other in others if not other.held)]
        page, cursor = _people_page(shown, request, {})
        if first and seen is not None:  # whether anybody follows is for the next page to say
            cursor = encode_cursor({"after": person.person_id})
        items: list[IdentityItem] = []
        for known in page:
            if known.id == person.person_id:
                own, unread = await _own(person, seen)
                items.append(own)
                failed += unread
            else:
                items.append(_project_known(known))
        whole = seen is not None and len(shown) == len(others) + 1
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=tuple(items), order="self,name,id", next_cursor=cursor,
                         complete=whole),
            observed_at=observed_at,
            source=_IDENTITIES_SOURCE,
            scope=_SELF_SCOPE,
            failed_sources=failed,
            complete=whole and not failed,
        )

    async def _get_identity(request: ReadRequest) -> Read[IdentityItem]:
        observed_at = clock()
        own_item = request.item_id == request.caller.person_id
        person, seen, failed = await _read(request, alone=own_item)
        if person is None:
            return _unavailable_read(_IDENTITIES_SOURCE, observed_at)
        if request.item_id == person.person_id:
            item, unread = await _own(person, seen)
            failed += unread
        else:
            if seen is None:
                return _unavailable_read(_REACH_SOURCE, observed_at)
            known = seen.people.get(request.item_id or "")
            if known is None:
                return _nothing_found_read(_IDENTITIES_SOURCE, observed_at)
            if known.held:
                return _unavailable_read(_IDENTITIES_SOURCE, observed_at)
            item = _project_known(known)
        return Read(
            outcome=ReadOutcome.OK,
            payload=item,
            observed_at=observed_at,
            source=_IDENTITIES_SOURCE,
            scope=_SELF_SCOPE,
            failed_sources=failed,
            complete=not failed,
        )

    return CollectionRoute(
        contract=ContractName.MANAGEMENT,
        collection="identities",
        stable_name="identities",
        item_type=IdentityItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list_identities,
        item_handler=_get_identity,
        paged=True,
        description="The caller first, then by name the active people on the member list of a "
                    "room the caller may view now. In a room that anyone may view, only for a "
                    "caller who is on its list. Not `complete` while who is seen cannot be "
                    "told: the caller is then given alone. The first page of one is the caller and "
                    "asks nothing else; the page after it may be empty.",
    )


def _members_route(
    people: PeopleInReach, clock: Callable[[], datetime],
) -> SubCollectionRoute[PersonRef]:
    """Declare `rooms/{id}/members`: the people of a room the caller may view now."""

    async def _list_members(request: ReadRequest) -> Read[Page[PersonRef]]:
        read_at, caller, room = clock(), request.caller.person_id, request.item_id
        if caller is None or room is None:
            return _unavailable_read(_MEMBERS_SOURCE, read_at)
        outcome, found = await people.in_room(caller, room)
        if outcome.status is not OutcomeStatus.COMPLETE:
            return _unavailable_read(_MEMBERS_SOURCE, read_at)
        if found is None:
            return _nothing_found_read(_MEMBERS_SOURCE, read_at)
        shown = [person for person in found.people if not person.held]
        page, cursor = _people_page(shown, request, {"room": room})
        whole = found.observed_at is not None and len(shown) == len(found.people)
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(
                items=tuple(PersonRef(id=p.id, name=p.name or None) for p in page),
                order="name,id", next_cursor=cursor, complete=whole),
            observed_at=found.observed_at or read_at,
            source=_MEMBERS_SOURCE,
            scope=_SELF_SCOPE,
            complete=whole,
        )

    return SubCollectionRoute(
        name="members", stable_name="room_members", item_type=PersonRef,
        list_handler=_list_members, paged=True,
    )


def accounts_route(
    *,
    bindings: BindingStore,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[AccountItem]:
    """Declare the `management` `accounts` collection and one-item read route for a person."""

    async def _list_accounts(request: ReadRequest) -> Read[Page[AccountItem]]:
        observed_at = clock()
        outcome, found = await list_own_accounts(request.caller, bindings=bindings)
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return _unavailable_read(_ACCOUNTS_SOURCE, observed_at)
        items = tuple(_project_account(entry) for entry in found)
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=items, order="platform,id", next_cursor=None, complete=True),
            observed_at=observed_at,
            source=_ACCOUNTS_SOURCE,
            scope=_SELF_SCOPE,
        )

    async def _get_account(request: ReadRequest) -> Read[AccountItem]:
        observed_at = clock()
        outcome, found = await list_own_accounts(request.caller, bindings=bindings)
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return _unavailable_read(_ACCOUNTS_SOURCE, observed_at)
        matched = next((entry for entry in found if entry.account_id == request.item_id), None)
        if matched is None:
            return _nothing_found_read(_ACCOUNTS_SOURCE, observed_at)
        return Read(
            outcome=ReadOutcome.OK,
            payload=_project_account(matched),
            observed_at=observed_at,
            source=_ACCOUNTS_SOURCE,
            scope=_SELF_SCOPE,
        )

    return CollectionRoute(
        contract=ContractName.MANAGEMENT,
        collection="accounts",
        stable_name="accounts",
        item_type=AccountItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list_accounts,
        item_handler=_get_account,
    )


def rooms_route(
    *,
    bindings: BindingStore,
    topology: TopologySource,
    authority: AuthorityService,
    room_label: RoomLabel,
    people: PeopleInReach | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[RoomItem]:
    """Declare the `management` `rooms` collection and one-item read route for a person, with
    each room's members when `people` is given."""

    async def _list_rooms(request: ReadRequest) -> Read[Page[RoomItem]]:
        observed_at, caller = clock(), request.caller.person_id
        person = None if request.params is None else request.params.person
        shared: frozenset[str] = frozenset()
        if person is not None:
            seen = None if people is None or caller is None else await people.seen_by(caller)
            if seen is None:
                return _unavailable_read(_ROOMS_SOURCE, observed_at)
            shared = seen.shared_with(person)
            if not shared:
                return _nothing_found_read(_ROOMS_SOURCE, observed_at)
        outcome, found = await list_own_rooms(
            request.caller,
            bindings=bindings,
            topology=topology,
            authority=authority,
            room_label=room_label,
        )
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return _unavailable_read(_ROOMS_SOURCE, observed_at)
        items = tuple(
            _project_room(entry) for entry in found if person is None or entry.id in shared)
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=items, order="unit,platform,id", next_cursor=None, complete=True),
            observed_at=observed_at,
            source=_ROOMS_SOURCE,
            scope=_SELF_SCOPE,
        )

    async def _get_room(request: ReadRequest) -> Read[RoomItem]:
        observed_at = clock()
        outcome, found = await list_own_rooms(
            request.caller,
            bindings=bindings,
            topology=topology,
            authority=authority,
            room_label=room_label,
        )
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return _unavailable_read(_ROOMS_SOURCE, observed_at)
        matched = next((entry for entry in found if entry.id == request.item_id), None)
        if matched is None:
            return _nothing_found_read(_ROOMS_SOURCE, observed_at)
        return Read(
            outcome=ReadOutcome.OK,
            payload=_project_room(matched),
            observed_at=observed_at,
            source=_ROOMS_SOURCE,
            scope=_SELF_SCOPE,
        )

    return CollectionRoute(
        contract=ContractName.MANAGEMENT,
        collection="rooms",
        stable_name="rooms",
        item_type=RoomItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list_rooms,
        item_handler=_get_room,
        query_type=RoomsQuery,
        sub_collection=None if people is None else _members_route(people, clock),
        description="A room's `members` are the active people on its member list, by name. "
                    "Their answer's `when` is the time that list was last seen whole; where no "
                    "such time is known the page is not `complete`.",
    )
