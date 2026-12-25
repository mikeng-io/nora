"""Route declarations for `management` reads of oneself, the people one may see, and rooms."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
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
    Caller,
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
from nora.domain.resource_registry import readable_key
from nora.people.app.managed_authority import AuthorityService
from nora.people.app.management_reads import (
    RoomLabel,
    UnitLabel,
    ViewableRoom,
    list_own_accounts,
    list_own_rooms,
    read_own_identity,
)
from nora.people.app.people_in_reach import PeopleInReach, SeenPeople
from nora.people.app.portal_links import AccountAct, AccountActs, PortalLinks, UnlinkableReason
from nora.people.app.recognition import OwnRecognition, RecognitionOperations
from nora.people.app.social_choice import SocialChoiceOperations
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
_SOCIAL_SOURCE = "people.social_reading"
_ACCOUNTS_SOURCE = "people.accounts"
_LINKS_SOURCE = "people.links"
_ROOMS_SOURCE = "people.rooms"
_REACH_SOURCE = "people.in_reach"
_MEMBERS_SOURCE = "people.members"
#: What a cursor of `identities` is bound to, beside its `room`.
_ALL = {"list": "identities"}


class RecognitionItem(BaseModel):
    """The holder's own answer to being recognised in pictures, and `since` when they gave it."""

    state: Literal["off", "on", "included", "unanswered", "not_started"] = Field(
        description="`on` is their yes, `off` their no. `unanswered` counts as no and is when to "
        "ask them. `included`: they have not answered, and members are recognised here until they "
        "say no. `not_started`: nobody is recognised here, so there is nothing to ask.")
    since: datetime | None
    told: bool = Field(default=True, description="False while they are named without having "
                       "answered to all of it, as `included` or in `group_pictures`, and have not "
                       "closed the notice that says so: show it, then `acknowledge_recognition`.")
    everywhere: bool = Field(default=True, description="False while they are `included` in some "
                             "of their groups alone: in the others only their own yes counts.")
    group_pictures: bool = Field(default=False, description="Whether people are also named in "
                                 "pictures that somebody sends in a group room here, unless just "
                                 "anyone may see or speak in that room.")


class LookItem(BaseModel):
    """How a person chose to be drawn, `hue` in degrees. What is null they left open."""

    model_config = ConfigDict(extra="forbid", strict=True)

    hue: Annotated[float, Field(ge=0, lt=360, allow_inf_nan=False)] | None
    shape: LookShape | None
    eyes: LookEyes | None
    mouth: LookMouth | None


class SocialReadingItem(BaseModel):
    """Whether what the holder posts on their social accounts is read."""

    state: Literal["off", "on"]
    since: datetime | None = Field(
        default=None, description="When they last chose. Not recorded yet: always null.")


class IdentityItem(BaseModel):
    """One person the caller may see; `self` marks the caller, and `look` is null until that
    person chose one. `recognition` and `social_reading` are the holder's alone: on their own
    record each is present, null when it could not be read; elsewhere it is absent."""

    id: str
    name: str | None
    self: bool
    look: LookItem | None
    recognition: RecognitionItem | None = None
    social_reading: SocialReadingItem | None = Field(
        default=None, description="Null when it could not be read just now: neither off nor on. "
        "`turn_off_social_reading` is taken all the same, and needs no fresh proof.")

    @model_serializer(mode="wrap")
    def _holder_only(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        for own in ("recognition", "social_reading"):
            if own not in self.model_fields_set:
                data.pop(own, None)
        return data


class AccountItem(BaseModel):
    """One platform account bound to the asking person: carries no identifier. `can` is null
    when it could not be read; it and `reason` are absent where linking is not served."""

    id: str
    platform: str
    label: str | None = None
    can: Annotated[tuple[AccountAct, ...] | None, Field(description=(
        "What this session may do with the account, once fresh proof is given. Without a "
        "management action, only the account the session was opened with proves itself."))] = None
    reason: Annotated[UnlinkableReason | None, Field(description=(
        "Why `link` is not in `can`: `account_not_proved` asks for a sign-in with this "
        "account, `second_factor_needed` for a passkey or second factor. With "
        "`linking_not_set_up` this installation makes no link codes."))] = None

    @model_serializer(mode="wrap")
    def _omit_unserved(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        if "can" not in self.model_fields_set:
            data.pop("can", None)
            data.pop("reason", None)
        return data


class RoomItem(BaseModel):
    """One group room the asking person may view, without a conversation or guild id. `name` and
    `server`, a Discord server's, are as last seen; `unit_name` is what people are shown. A message
    can be about a thread, a row or a saved place of the primary unit alone (`unit_primary`)."""

    id: str
    name: str | None = None
    platform: str
    unit: str
    unit_name: str
    unit_primary: bool
    server: str | None = None

    @model_serializer(mode="wrap")
    def _omit_missing_name(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data: dict[str, Any] = handler(self)
        return {k: v for k, v in data.items() if v is not None or k not in ("name", "server")}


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
    person: ManagedPerson, own: OwnRecognition | None, social_read: bool | None,
    look: Look | None,
) -> IdentityItem:
    """The holder's own record, which always says their choices."""
    shown = None if own is None else RecognitionItem(
        state=own.state, since=own.since, told=own.told, everywhere=own.everywhere,
        group_pictures=own.group_pictures)
    social = None if social_read is None else SocialReadingItem(
        state="on" if social_read else "off")
    return IdentityItem.model_validate({
        "id": person.person_id, "name": person.display_name or None, "self": True,
        "look": _look(look), "recognition": shown, "social_reading": social})


class IdentitiesQuery(BaseModel):
    """`room` keeps the active people on the member list of a room the caller may view now."""

    room: str | None = Field(default=None, min_length=1, max_length=128)


def _project_known(person: KnownPerson) -> IdentityItem:
    """Somebody else's record, which never says recognition."""
    return IdentityItem.model_validate({
        "id": person.id, "name": person.name or None, "self": False,
        "look": _look(person.look)})


def _project_account(
    account: ManagedAccount, served: bool, acts: dict[str, AccountActs] | None,
) -> AccountItem:
    item = AccountItem(
        id=account.account_id,
        platform=account.platform,
        label=account.label or None,
    )
    if served:
        found = None if acts is None else acts.get(account.account_id, AccountActs())
        item.can = None if found is None else found.can
        item.reason = None if found is None else found.reason
    return item


class RoomsQuery(BaseModel):
    """`person` keeps the rooms where the caller sees that person."""

    person: str | None = Field(default=None, min_length=1, max_length=128)


def _project_room(room: ViewableRoom) -> RoomItem:
    return RoomItem(
        id=room.id,
        name=room.name,
        platform=room.platform,
        unit=room.unit,
        unit_name=room.unit_name,
        unit_primary=room.unit_primary,
        server=room.server,
    )


def _start(
    people: Sequence[KnownPerson], request: ReadRequest, bound: dict[str, str],
) -> int:
    """Where the page begins; a cursor minted for another list is refused."""
    # The cursor holds the last person shown and their place, never a name.
    if request.cursor is None:
        return 0
    data = decode_cursor(request.cursor)
    after, place = data.pop("after", None), data.pop("place", None)
    if data != bound or not isinstance(after, str) or type(place) is not int or place < 0:
        raise InvalidCursorError("invalid people cursor")
    now = next((index for index, person in enumerate(people) if person.id == after), None)
    # Once they left or moved down, whoever followed came up into their place. The order is by
    # name, so somebody not shown yet whose new name comes earlier is missed until the list is
    # read again. An id never shown answers the same.
    return place if now is None or now > place else now + 1


def _people_page(
    people: Sequence[KnownPerson], request: ReadRequest, bound: dict[str, str],
) -> tuple[Sequence[KnownPerson], str | None]:
    """One page of `people`, and the cursor to the next."""
    start = _start(people, request, bound)
    taken = people[start:start + (request.limit or DEFAULT_PAGE_LIMIT)]
    end = start + len(taken)
    return taken, _cursor(taken[-1].id, end - 1, bound) if end < len(people) else None


def _cursor(after: str, place: int, bound: dict[str, str]) -> str:
    return encode_cursor({**bound, "after": after, "place": place})


@dataclass(frozen=True)
class _Read:
    """The caller, how they are drawn, whom they see (None when it cannot be told), and what
    could not be read."""

    person: ManagedPerson
    look: Look | None
    seen: SeenPeople | None
    failed: tuple[str, ...]


def _identities_read(
    page: Page[IdentityItem], failed: tuple[str, ...], observed_at: datetime,
) -> Read[Page[IdentityItem]]:
    return Read(
        outcome=ReadOutcome.OK,
        payload=page,
        observed_at=observed_at,
        source=_IDENTITIES_SOURCE,
        scope=_SELF_SCOPE,
        failed_sources=failed,
        complete=page.complete and not failed,
    )


class _Identities:
    """The reads behind `identities`: the caller, and whom `people` says they see."""

    def __init__(
        self, *, bindings: BindingStore, recognition: RecognitionOperations | None,
        social: SocialChoiceOperations | None, people: PeopleInReach | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._bindings = bindings
        self._recognition = recognition
        self._social = social
        self._people = people
        self._clock = clock

    async def _own(
        self, person: ManagedPerson, look: Look | None,
    ) -> tuple[IdentityItem, tuple[str, ...]]:
        own = None if self._recognition is None else await self._recognition.own(person.person_id)
        read = None if self._social is None else await self._social.own(person.person_id)
        failed = tuple(source for source, found in (
            (_RECOGNITION_SOURCE, own), (_SOCIAL_SOURCE, read)) if found is None)
        return _project_identity(person, own, read, look), failed

    async def _read(self, request: ReadRequest, *, alone: bool) -> _Read | None:
        """The caller, read last, and whom they see unless `alone`; None when they are unknown."""
        caller, seen, me = request.caller.person_id, None, None
        if self._people is not None and caller is not None:
            seen = await (self._people.alone(caller) if alone else self._people.seen_by(caller))
            # How the caller is drawn asks access nothing, so it is told while that is away.
            drawn = seen or await self._people.alone(caller)
            me = None if drawn is None else drawn.people.get(caller)
            if me is None:
                return None
        _, person = await read_own_identity(request.caller, bindings=self._bindings)
        if person is None:
            return None
        return _Read(person, None if me is None else me.look, seen,
                     () if seen is not None else (_REACH_SOURCE,))

    async def _page(
        self, read: _Read, others: Sequence[KnownPerson], request: ReadRequest,
        bound: dict[str, str], *, listed: bool, whole: bool,
    ) -> tuple[Page[IdentityItem], tuple[str, ...]]:
        """One page of the caller, if `listed`, then `others`, and what could not be read."""
        me, failed = KnownPerson(read.person.person_id, read.person.display_name), read.failed
        shown = [*((me,) if listed else ()), *(other for other in others if not other.held)]
        page, cursor = _people_page(shown, request, bound)
        items: list[IdentityItem] = []
        for known in page:
            if known is me:
                own, unread = await self._own(read.person, read.look)
                items.append(own)
                failed += unread
            else:
                items.append(_project_known(known))
        whole = whole and not any(other.held for other in others)
        return Page(items=tuple(items), order="self,name,id", next_cursor=cursor,
                    complete=whole), failed

    async def read_page(self, request: ReadRequest) -> Read[Page[IdentityItem]]:
        room = None if request.params is None else request.params.room
        if room is not None:
            return await self._list_in_room(request, room)
        observed_at = self._clock()
        # The caller comes first, so a page of one needs no answer about anybody else.
        first = request.limit == 1 and request.cursor is None
        read = await self._read(request, alone=first)
        if read is None:
            return _unavailable_read(_IDENTITIES_SOURCE, observed_at)
        if read.seen is None and request.cursor is not None:
            return _unavailable_read(_REACH_SOURCE, observed_at)
        others = () if read.seen is None else read.seen.others()
        page, failed = await self._page(
            read, others, request, _ALL, listed=True, whole=read.seen is not None)
        if first and read.seen is not None:  # whether anybody follows is for the next page to say
            page = replace(page, next_cursor=_cursor(read.person.person_id, 0, _ALL))
        return _identities_read(page, failed, observed_at)

    async def _list_in_room(self, request: ReadRequest, room: str) -> Read[Page[IdentityItem]]:
        read_at, caller = self._clock(), request.caller.person_id
        if self._people is None or caller is None:
            return _unavailable_read(_REACH_SOURCE, read_at)
        outcome, found = await self._people.in_room(caller, room)
        _, person = await read_own_identity(request.caller, bindings=self._bindings)
        if outcome.status is not OutcomeStatus.COMPLETE or person is None:
            return _unavailable_read(_REACH_SOURCE, read_at)
        if found is None:
            return _nothing_found_read(_IDENTITIES_SOURCE, read_at)
        me = next((known for known in found.people if known.id == caller), None)
        others = [known for known in found.people if known.id != caller]
        read = _Read(person, None if me is None else me.look, None, ())
        page, failed = await self._page(
            read, others, request, {**_ALL, "room": room}, listed=me is not None,
            whole=found.observed_at is not None)
        return _identities_read(page, failed, found.observed_at or read_at)

    async def read_one(self, request: ReadRequest) -> Read[IdentityItem]:
        observed_at = self._clock()
        read = await self._read(request, alone=request.item_id == request.caller.person_id)
        if read is None:
            return _unavailable_read(_IDENTITIES_SOURCE, observed_at)
        failed = read.failed
        if request.item_id == read.person.person_id:
            item, unread = await self._own(read.person, read.look)
            failed += unread
        else:
            if read.seen is None:
                return _unavailable_read(_REACH_SOURCE, observed_at)
            known = read.seen.people.get(request.item_id or "")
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


def identities_route(
    *,
    bindings: BindingStore,
    recognition: RecognitionOperations | None = None,
    social: SocialChoiceOperations | None = None,
    people: PeopleInReach | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[IdentityItem]:
    """Declare the `management` `identities` collection and one-item read route for a person.
    The caller's own record needs no access store, so without `people`, or while it cannot
    answer, it is given alone and the read is partial, as when a choice cannot be read."""
    reads = _Identities(
        bindings=bindings, recognition=recognition, social=social, people=people, clock=clock)
    return CollectionRoute(
        contract=ContractName.MANAGEMENT,
        collection="identities",
        stable_name="identities",
        summary="List the caller and the people in the rooms they may view.",
        item_name="identity",
        item_type=IdentityItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=reads.read_page,
        item_handler=reads.read_one,
        paged=True,
        query_type=IdentitiesQuery,
        description="The caller first, then by name the active people on the member list of a "
                    "room the caller may view now. In a room that anyone may view, only for a "
                    "caller who is on its list. Not `complete` while who is seen cannot be "
                    "told: the caller is then given alone. The first page of one is the caller and "
                    "asks nothing else; the page after it may be empty. With `room`, the people "
                    "of that one room as its `members` are, the caller first if on its list. "
                    "Somebody renamed between two pages may be shown twice or missed: begin again "
                    "for a list that holds everybody.",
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
        page, cursor = _people_page(shown, request, {"list": "members", "room": room})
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
    links: PortalLinks | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[AccountItem]:
    """Declare the `management` `accounts` collection and one-item read route for a person.
    What the session may do with each that cannot be read leaves the read partial."""

    async def _acts(
        caller: Caller, found: Collection[ManagedAccount],
    ) -> tuple[dict[str, AccountActs] | None, tuple[str, ...]]:
        acts = None if links is None else await links.account_acts(caller, found)
        return acts, (_LINKS_SOURCE,) if links is not None and acts is None else ()

    async def _list_accounts(request: ReadRequest) -> Read[Page[AccountItem]]:
        observed_at = clock()
        outcome, found = await list_own_accounts(request.caller, bindings=bindings)
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return _unavailable_read(_ACCOUNTS_SOURCE, observed_at)
        acts, failed = await _acts(request.caller, found)
        items = tuple(_project_account(entry, links is not None, acts) for entry in found)
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=items, order="platform,id", next_cursor=None, complete=True),
            observed_at=observed_at,
            source=_ACCOUNTS_SOURCE,
            scope=_SELF_SCOPE,
            failed_sources=failed,
            complete=not failed,
        )

    async def _get_account(request: ReadRequest) -> Read[AccountItem]:
        observed_at = clock()
        outcome, found = await list_own_accounts(request.caller, bindings=bindings)
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return _unavailable_read(_ACCOUNTS_SOURCE, observed_at)
        matched = next((entry for entry in found if entry.account_id == request.item_id), None)
        if matched is None:
            return _nothing_found_read(_ACCOUNTS_SOURCE, observed_at)
        acts, failed = await _acts(request.caller, found)
        return Read(
            outcome=ReadOutcome.OK,
            payload=_project_account(matched, links is not None, acts),
            observed_at=observed_at,
            source=_ACCOUNTS_SOURCE,
            scope=_SELF_SCOPE,
            failed_sources=failed,
            complete=not failed,
        )

    return CollectionRoute(
        contract=ContractName.MANAGEMENT,
        collection="accounts",
        stable_name="accounts",
        summary="List the caller's own accounts on each platform.",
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
    server_label: RoomLabel | None = None, unit_label: UnitLabel = readable_key,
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
            if seen.people[person].held:  # as `identities` answers of them
                return _unavailable_read(_ROOMS_SOURCE, observed_at)
        outcome, found = await list_own_rooms(
            request.caller,
            bindings=bindings,
            topology=topology,
            authority=authority,
            room_label=room_label,
            server_label=server_label, unit_label=unit_label,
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
            server_label=server_label, unit_label=unit_label,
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
        summary="List the group rooms the caller may view.",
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
