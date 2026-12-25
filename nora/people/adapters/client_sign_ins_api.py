"""Route declaration for the `management` `client-sign-ins` collection on Nora's API."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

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
from nora.domain.authentication import ClientSignIn
from nora.domain.managed import OutcomeStatus
from nora.domain.managed_ports import BindingStore
from nora.people.app.client_sign_in import list_own_client_sign_ins
from nora.people.domain.sessions import Issuer, SessionAuthority
from nora.web.v1 import CollectionRoute, OperationKindName

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "people.client_sign_ins"


class ClientSignInItem(BaseModel):
    """One client the asking person let call Nora for them: no token and nothing of the device."""

    id: str = Field(description="Names it in `end_session`, which ends it.")
    claimed_name: str = Field(
        description="What the client called itself when it was approved: its own claim.")
    kinds: list[OperationKindName] | None = Field(
        description="The `contract.kind` operations it may submit. Null: every one the person may.")
    approved_at: datetime
    last_used_at: datetime | None = Field(
        default=None, description="Not recorded by the issuer: always null.")
    current: bool = Field(description="Whether this answer was asked for through it.")


def _item(found: ClientSignIn, caller: Caller) -> ClientSignInItem:
    approval = found.approval
    return ClientSignInItem(
        id=approval.sign_in_id,
        claimed_name=approval.claimed_name,
        kinds=None if approval.kinds is None else sorted(approval.kinds),
        approved_at=found.approved_at,
        current=approval.sign_in_id == caller.client_sign_in_id,
    )


def _now_utc() -> datetime:
    return datetime.now(UTC)


def client_sign_ins_route(
    *,
    bindings: BindingStore,
    sessions: SessionAuthority,
    issuer: Issuer | None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[ClientSignInItem]:
    """Declare the `management` `client-sign-ins` collection and one-item read for a person.
    Without an `issuer` it is unavailable."""

    async def _own(
        request: ReadRequest,
    ) -> tuple[ReadOutcome, tuple[ClientSignInItem, ...]]:
        outcome, found = await list_own_client_sign_ins(
            request.caller, bindings=bindings, sessions=sessions, issuer=issuer)
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return ReadOutcome.UNAVAILABLE, ()
        items = [_item(entry, request.caller) for entry in found]
        return ReadOutcome.OK, tuple(sorted(items, key=lambda item: (item.approved_at, item.id)))

    def _none(outcome: ReadOutcome, observed_at: datetime) -> Read[Any]:
        failed = outcome is ReadOutcome.UNAVAILABLE
        return Read(
            outcome=outcome, payload=None, observed_at=observed_at, source=_SOURCE,
            scope=_SELF_SCOPE, failed_sources=(_SOURCE,) if failed else (), complete=not failed)

    async def _list(request: ReadRequest) -> Read[Page[ClientSignInItem]]:
        observed_at = clock()
        outcome, items = await _own(request)
        if outcome is not ReadOutcome.OK:
            return _none(outcome, observed_at)
        return Read(
            outcome=ReadOutcome.OK, payload=Page(items=items, order="approved_at,id"),
            observed_at=observed_at, source=_SOURCE, scope=_SELF_SCOPE)

    async def _get(request: ReadRequest) -> Read[ClientSignInItem]:
        observed_at = clock()
        outcome, items = await _own(request)
        if outcome is not ReadOutcome.OK:
            return _none(outcome, observed_at)
        matched = next((item for item in items if item.id == request.item_id), None)
        if matched is None:
            return _none(ReadOutcome.NOTHING_FOUND, observed_at)
        return Read(outcome=ReadOutcome.OK, payload=matched, observed_at=observed_at,
                    source=_SOURCE, scope=_SELF_SCOPE)

    return CollectionRoute(
        contract=ContractName.MANAGEMENT,
        collection="client-sign-ins",
        stable_name="client_sign_ins",
        summary="List the client sign-ins the caller approved.",
        item_name="client sign-in",
        item_type=ClientSignInItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list,
        item_handler=_get,
    )
