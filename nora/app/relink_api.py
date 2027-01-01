"""The `management` operation `relink`: whoever may manage credentials has WhatsApp linked again
with a code that only their own browser can open (docs/design/platform/whatsapp.md). Her first
account there is linked the same way, by whoever holds every management action."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from nora.app.connections_api import WhoConnects, asked_of
from nora.app.known_services import WHATSAPP
from nora.domain.api import (
    Caller,
    CallerKind,
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.infra.sql.connections import ConnectionFacts
from nora.infra.sql.relinks import OPEN_STATES, Relink, RelinkState, SqlRelinks
from nora.web.v1 import OperationKindSpec, OperationRoute
from nora.web.v1.operations import FreshProofCheck

log = logging.getLogger("nora.app.relink_api")

_SOURCE = "management.relink"
_SELF = Scope(kind=ScopeKind.SELF)


class RelinkOperation(BaseModel):
    """Typed request body for `relink`. Where Nora never had an account there it links the
    first, which takes every management action. `key` is the public half of a key pair that the
    browser made for this: a P-256 point, uncompressed, in base64url."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    kind: Literal["relink"]
    subject: Literal["whatsapp"]
    key: Annotated[str, Field(pattern=r"^B[A-Za-z0-9_-]{86}$")]


class RelinkItem(BaseModel):
    """How a request to link again stands. Reading it is what keeps it going."""

    id: str
    kind: Literal["relink"] = "relink"
    subject: Literal["whatsapp"] = "whatsapp"
    outcome: OperationOutcome
    state: Literal["asked", "showing", "joining"] | None = Field(
        default=None, description="Where it is while it goes on: `showing` while `sealed` holds a "
        "code to scan, `joining` once that was scanned.")
    reason: Literal["other_number", "no_number", "working", "failed", "closed"] | None = Field(
        default=None, description="Why nothing was linked. `other_number`: the phone belonged to "
        "another number than before. `no_number`: nobody knows which that was. `working`: WhatsApp "
        "is not signed out. `closed`: it was left, took too long or was asked for anew.")
    sealed: str | None = Field(
        default=None, description="The code, for the browser that asked alone: a P-256 point (65 "
        "bytes), a nonce (12) and AES-256-GCM, whose key is HKDF-SHA256 of the shared secret "
        "with this id as its info. It opens as the rows of the code, dark as 1.")
    recorded_at: datetime


def _item(found: Relink) -> RelinkItem:
    outcome = _outcome(found.state)
    return RelinkItem.model_validate({
        "id": str(found.id), "outcome": outcome, "sealed": found.sealed,
        "recorded_at": found.asked_at,
        "state": found.state if outcome is OperationOutcome.PENDING else None,
        "reason": found.state if outcome is OperationOutcome.REJECTED else None})


def _outcome(state: RelinkState) -> OperationOutcome:
    if state in OPEN_STATES:
        return OperationOutcome.PENDING
    return OperationOutcome.COMPLETE if state == "linked" else OperationOutcome.REJECTED


def relink_operations_route(
    store: SqlRelinks, *, who: WhoConnects, fresh_proof: FreshProofCheck,
    facts: Callable[[], Awaitable[Mapping[str, ConnectionFacts]]],
) -> OperationRoute:
    """Declare `relink` beside people's kinds on `POST /v1/management/operations`. `who` says what
    somebody may do with connections, `facts` what is on record of each."""

    def _answer(
        outcome: OperationOutcome, payload: RelinkItem | None = None,
    ) -> OperationAnswer[RelinkItem]:
        return OperationAnswer(outcome=outcome, payload=payload, observed_at=datetime.now(UTC),
                               source=_SOURCE, scope=_SELF)

    async def _asked_by(caller: Caller) -> tuple[OperationOutcome | None, bool, bool]:
        """Why `caller` may not, or None; if it would be her first; if they may do everything."""
        refused, everything = await asked_of(caller, who)
        if refused is not None:
            return refused, False, False
        try:
            first = not (await facts()).get(WHATSAPP, ConnectionFacts()).had_account
        except Exception as exc:  # noqa: BLE001 — fail closed; the error's text may quote a row
            log.error("whether WhatsApp had an account is unavailable: %s", type(exc).__name__)
            return OperationOutcome.UNAVAILABLE, False, False
        refused = OperationOutcome.DENIED if first and not everything else None
        return refused, first, everything

    async def _refused_first(request: OperationRequest) -> OperationAnswer[RelinkItem] | None:
        refused, *_ = await _asked_by(request.caller)
        return None if refused is None else _answer(refused)

    async def _submit(request: OperationRequest) -> OperationAnswer[RelinkItem]:
        body, person = request.payload, request.caller.person_id
        if not isinstance(body, RelinkOperation):
            raise TypeError("unexpected relink payload")
        refused, first, everything = await _asked_by(request.caller)
        if refused is not None or person is None:
            return _answer(refused or OperationOutcome.DENIED)
        found = await store.ask_relink(body.id, person_id=person, key=body.key, first=first)
        if found is None:
            return _answer(OperationOutcome.REJECTED)
        if found.first and not everything:
            # It was asked for as her first, and its code is not for who lost a right since.
            return _answer(OperationOutcome.DENIED)
        return _answer(_outcome(found.state), _item(found))

    async def _get(request: ReadRequest) -> Read[RelinkItem]:
        person, now = request.caller.person_id, datetime.now(UTC)
        try:
            asked = UUID(request.item_id or "")
        except ValueError:
            asked = None
        allowed, everything = ((None, False) if asked is None or person is None
                               else await asked_of(request.caller, who))
        if allowed is OperationOutcome.UNAVAILABLE:
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=now,
                        source=_SOURCE, scope=_SELF, failed_sources=(_SOURCE,), complete=False)
        found = None
        if allowed is None and asked is not None and person is not None:
            found = await store.watch_relink(
                asked, person_id=person, everything=everything)
        return Read(outcome=ReadOutcome.NOTHING_FOUND if found is None else ReadOutcome.OK,
                    payload=None if found is None else _item(found), observed_at=now,
                    source=_SOURCE, scope=_SELF)

    return OperationRoute(
        contract=ContractName.MANAGEMENT, stable_name="relink_operations",
        callers=frozenset({CallerKind.PERSON}),
        kinds=(OperationKindSpec(
            "relink", RelinkOperation, fresh_proof=True, refused_first=_refused_first),),
        result_type=RelinkItem, submit_handler=_submit, get_handler=_get, fresh_proof=fresh_proof)
