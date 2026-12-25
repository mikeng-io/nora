"""Route declaration for the `management` `sessions` collection on Nora's API."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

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
from nora.domain.authentication import PersonSession
from nora.domain.managed import OutcomeStatus
from nora.domain.managed_ports import BindingStore
from nora.people.app.account_session import opened_at_telegram
from nora.people.app.authentication import list_own_sessions
from nora.people.domain.sessions import Issuer, SessionAuthority
from nora.web.v1 import CollectionRoute

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_SESSIONS_SOURCE = "people.sessions"


SessionMethod = Literal["code", "other"]

_CODE_METHODS = frozenset({"code", "code_recovery"})


def _project_method(methods: tuple[str, ...]) -> SessionMethod | None:
    if not methods:
        return None
    if methods[0] in _CODE_METHODS:
        return "code"
    return "other"


class SessionItem(BaseModel):
    """One active session belonging to the asking person: no device detail, address or token."""

    id: str
    opened_at: datetime
    expires_at: datetime
    method: SessionMethod | None = None
    current: bool


async def _project_sessions(
    sessions: tuple[PersonSession, ...],
    caller: Caller,
    bindings: BindingStore,
) -> tuple[SessionItem, ...]:
    items = [
        SessionItem(
            id=item.session_id,
            opened_at=item.authenticated_at,
            expires_at=item.expires_at,
            # Kratos opens a session for a platform's word as it does for a code.
            method="other" if await opened_at_telegram(bindings, item.session_id)
            else _project_method(item.methods),
            current=(
                caller.session_id is not None and item.session_id == caller.session_id
            ),
        )
        for item in sessions
    ]
    items.sort(key=lambda entry: (entry.opened_at, entry.id))
    return tuple(items)


def _now_utc() -> datetime:
    return datetime.now(UTC)


def sessions_route(
    *,
    bindings: BindingStore,
    sessions: SessionAuthority,
    issuer: Issuer | None = None,
    clock: Callable[[], datetime] = _now_utc,
) -> CollectionRoute[SessionItem]:
    """Declare the `management` `sessions` collection and one-item read route for a person;
    `issuer` lets a client sign-in ask too."""

    async def _list_sessions(request: ReadRequest) -> Read[Page[SessionItem]]:
        observed_at = clock()
        outcome, found = await list_own_sessions(
            request.caller, bindings=bindings, sessions=sessions, issuer=issuer,
        )
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return Read(
                outcome=ReadOutcome.UNAVAILABLE,
                payload=None,
                observed_at=observed_at,
                source=_SESSIONS_SOURCE,
                scope=_SELF_SCOPE,
                failed_sources=(_SESSIONS_SOURCE,),
                complete=False,
            )
        items = await _project_sessions(found, request.caller, bindings)
        return Read(
            outcome=ReadOutcome.OK,
            payload=Page(items=items, order="opened_at,id", next_cursor=None, complete=True),
            observed_at=observed_at,
            source=_SESSIONS_SOURCE,
            scope=_SELF_SCOPE,
        )

    async def _get_session(request: ReadRequest) -> Read[SessionItem]:
        observed_at = clock()
        outcome, found = await list_own_sessions(
            request.caller, bindings=bindings, sessions=sessions, issuer=issuer,
        )
        if outcome.status is not OutcomeStatus.COMPLETE or found is None:
            return Read(
                outcome=ReadOutcome.UNAVAILABLE,
                payload=None,
                observed_at=observed_at,
                source=_SESSIONS_SOURCE,
                scope=_SELF_SCOPE,
                failed_sources=(_SESSIONS_SOURCE,),
                complete=False,
            )
        items = await _project_sessions(found, request.caller, bindings)
        matched = next((item for item in items if item.id == request.item_id), None)
        if matched is None:
            return Read(
                outcome=ReadOutcome.NOTHING_FOUND,
                payload=None,
                observed_at=observed_at,
                source=_SESSIONS_SOURCE,
                scope=_SELF_SCOPE,
            )
        return Read(
            outcome=ReadOutcome.OK,
            payload=matched,
            observed_at=observed_at,
            source=_SESSIONS_SOURCE,
            scope=_SELF_SCOPE,
        )

    return CollectionRoute(
        contract=ContractName.MANAGEMENT,
        collection="sessions",
        stable_name="sessions",
        summary="List the caller's own sessions.",
        item_type=SessionItem,
        callers=frozenset({CallerKind.PERSON}),
        list_handler=_list_sessions,
        item_handler=_get_session,
    )
