"""Route declarations for self-scoped `management` reads (`identities`, `accounts`, `rooms`)."""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, TypeVar

from pydantic import BaseModel, Field, SerializerFunctionWrapHandler, model_serializer

from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    Page,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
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
from nora.people.app.portal_links import AccountAct, AccountActs, PortalLinks, UnlinkableReason
from nora.people.app.recognition import OwnRecognition, RecognitionOperations
from nora.people.app.social_choice import SocialChoiceOperations
from nora.web.v1 import CollectionRoute

T = TypeVar("T")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_IDENTITIES_SOURCE = "people.identities"
_RECOGNITION_SOURCE = "people.recognition"
_SOCIAL_SOURCE = "people.social_reading"
_ACCOUNTS_SOURCE = "people.accounts"
_LINKS_SOURCE = "people.links"
_ROOMS_SOURCE = "people.rooms"


class RecognitionItem(BaseModel):
    """The holder's own recognition: off, on, or not started (this deployment
    recognises nobody)."""

    state: Literal["off", "on", "not_started"]
    since: datetime | None


class SocialReadingItem(BaseModel):
    """Whether what the holder posts on their social accounts is read."""

    state: Literal["off", "on"]
    since: datetime | None = Field(
        default=None, description="When they last chose. Not recorded yet: always null.")


class IdentityItem(BaseModel):
    """The asking person's canonical identity record. `recognition` and `social_reading` are the
    holder's alone: on their own record each is present, null when it could not be read;
    elsewhere it is absent."""

    id: str
    name: str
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


def _project_identity(
    person: ManagedPerson, own: OwnRecognition | None, social_read: bool | None,
) -> IdentityItem:
    """The holder's own record: the only projection there is, so it always says their choices."""
    shown = None if own is None else RecognitionItem(state=own.state, since=own.since)
    social = None if social_read is None else SocialReadingItem(
        state="on" if social_read else "off")
    return IdentityItem(id=person.person_id, name=person.display_name,
                        recognition=shown, social_reading=social)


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


def _project_room(room: ViewableRoom) -> RoomItem:
    return RoomItem(
        id=room.id,
        name=room.name,
        platform=room.platform,
        unit=room.unit,
    )


def identities_route(
    *,
    bindings: BindingStore,
    recognition: RecognitionOperations | None = None,
    social: SocialChoiceOperations | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[IdentityItem]:
    """Declare the `management` `identities` collection and one-item read route for a person.
    A choice that cannot be read, or is not wired, leaves the read partial."""

    async def _own(person: ManagedPerson) -> tuple[IdentityItem, tuple[str, ...]]:
        own = None if recognition is None else await recognition.own(person.person_id)
        read = None if social is None else await social.own(person.person_id)
        failed = tuple(source for source, found in (
            (_RECOGNITION_SOURCE, own), (_SOCIAL_SOURCE, read)) if found is None)
        return _project_identity(person, own, read), failed

    async def _list_identities(request: ReadRequest) -> Read[Page[IdentityItem]]:
        observed_at = clock()
        outcome, person = await read_own_identity(request.caller, bindings=bindings)
        if outcome.status is not OutcomeStatus.COMPLETE or person is None:
            return _unavailable_read(_IDENTITIES_SOURCE, observed_at)
        item, failed = await _own(person)
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=(item,), order="id", next_cursor=None, complete=True),
            observed_at=observed_at,
            source=_IDENTITIES_SOURCE,
            scope=_SELF_SCOPE,
            failed_sources=failed,
            complete=not failed,
        )

    async def _get_identity(request: ReadRequest) -> Read[IdentityItem]:
        observed_at = clock()
        outcome, person = await read_own_identity(request.caller, bindings=bindings)
        if outcome.status is not OutcomeStatus.COMPLETE or person is None:
            return _unavailable_read(_IDENTITIES_SOURCE, observed_at)
        if request.item_id != person.person_id:
            return _nothing_found_read(_IDENTITIES_SOURCE, observed_at)
        item, failed = await _own(person)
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
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[RoomItem]:
    """Declare the `management` `rooms` collection and one-item read route for a person."""

    async def _list_rooms(request: ReadRequest) -> Read[Page[RoomItem]]:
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
        items = tuple(_project_room(entry) for entry in found)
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
    )
