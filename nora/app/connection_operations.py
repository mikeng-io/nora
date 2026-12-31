"""The `management` operations on connections: give a credential, say that an account is meant,
leave what is under way, pause, go on and disconnect (docs/design/system/connections.md).

The door records what is asked, and what is given only sealed. The main process carries it out and
is the one that decides: what is refused here is refused early, not instead."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from nora.app.connections_api import (
    Connections,
    Held,
    WhoConnects,
    offers_of,
    open_attempt_for,
    revision_of,
)
from nora.app.operator_caller import asker, callers_by
from nora.app.status_api import read_of_held, refused_to_manage
from nora.domain.api import (
    Caller,
    ContractName,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.connections import (
    ACCEPT,
    END,
    GIVE,
    LEAVE,
    PAUSE,
    RESUME,
    ConnectionRefusal,
    Offer,
    TryState,
)
from nora.domain.credentials import SecretValue
from nora.infra.sql.connections import Attempt, ConnectionFacts
from nora.obs.logging import LEAST_SECRET_CHARS
from nora.web.v1 import OperationKindSpec, OperationRoute
from nora.web.v1.operations import FreshProofCheck

log = logging.getLogger("nora.app.connection_operations")

_SOURCE = "management.connections"
_SELF = Scope(kind=ScopeKind.SELF)
#: No provider's key comes near it, and a request of one fits in what the route takes.
_LONGEST_VALUE = 3000

_Service = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
_Revision = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")]


class _Asked(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    subject: _Service


class GiveCredential(_Asked):
    """Gives what the service asks for, for the first time or in place of what is there, which
    works on until the new one worked. No value is in any answer, record or log."""

    kind: Literal["give_credential"]
    values: dict[str, SecretStr] = Field(
        min_length=1, max_length=4,
        description="By the names in `asks` of the connection, each one word of "
        f"{LEAST_SECRET_CHARS} to {_LONGEST_VALUE} characters.")
    revision: _Revision

    @field_validator("values")
    @classmethod
    def _one_word_each(cls, values: dict[str, SecretStr]) -> dict[str, SecretStr]:
        for value in values.values():
            text = value.get_secret_value()
            # It travels in a header or a path, where a space or a line's end would say more.
            if not LEAST_SECRET_CHARS <= len(text) <= _LONGEST_VALUE or not all(
                    "!" <= c <= "~" for c in text):
                raise ValueError("a value is too short, too long or more than one word")
        return values


class AcceptAccount(_Asked):
    """Says that `account`, as it was shown, is meant. Only then a first account counts."""

    kind: Literal["accept_account"]
    trying: UUID = Field(description="The operation that brought it.")
    account: str = Field(min_length=1, max_length=256)


class LeaveConnecting(_Asked):
    """Leaves what is under way. What was given for it is removed, and what worked works on."""

    kind: Literal["leave_connecting"]
    trying: UUID


class PauseConnection(_Asked):
    """Stops one that keeps its account and its credential."""

    kind: Literal["pause_connection"]
    revision: _Revision


class ResumeConnection(_Asked):
    """Goes on with one that was paused."""

    kind: Literal["resume_connection"]
    revision: _Revision


class Disconnect(_Asked):
    """Ends one and removes its credential. Which account it was stays known."""

    kind: Literal["disconnect"]
    revision: _Revision


class ConnectionChange(BaseModel):
    """How what was asked of a connection stands."""

    id: str
    kind: str
    subject: str
    outcome: OperationOutcome
    state: TryState | None = Field(
        default=None, description="While it goes on: `asked`, `trying` while the service is asked, "
        "`answered` once it said whose account it is and somebody has to say that it is meant.")
    reason: ConnectionRefusal | None = Field(
        default=None, description="Why nothing was changed. `turned_away`: the service does not "
        "take it. `other_account`: it belongs to another account than before. `waiting`: another "
        "one is being tried. `lapsed`: nobody went on for ten minutes. `not_allowed`: a first "
        "account takes every management action. `at_host`: the host's file holds it. "
        "`not_offered`: it can't be done here.")
    account: str | None = Field(
        default=None, description="Whose it is, once the service said so and where it says so. "
        "Told to who asked, and to who may say that it is meant while it waits for that.")
    recorded_at: datetime


#: What has to be offered for each kind that changes one.
_NEEDS: dict[str, frozenset[Offer]] = {
    GIVE: frozenset({"connect", "replace"}), PAUSE: frozenset({"pause"}),
    RESUME: frozenset({"resume"}), END: frozenset({"disconnect"})}
_MODELS: tuple[tuple[str, type[_Asked]], ...] = (
    (GIVE, GiveCredential), (ACCEPT, AcceptAccount), (LEAVE, LeaveConnecting),
    (PAUSE, PauseConnection), (RESUME, ResumeConnection), (END, Disconnect))


def _outcome(attempt: Attempt) -> OperationOutcome:
    if not attempt.outcome:
        return OperationOutcome.PENDING
    return (OperationOutcome.COMPLETE if attempt.outcome == "complete"
            else OperationOutcome.REJECTED)


def _item(attempt: Attempt) -> ConnectionChange:
    outcome = _outcome(attempt)
    return ConnectionChange(
        id=attempt.id, kind=attempt.kind, subject=attempt.service, outcome=outcome,
        state=attempt.state if outcome is OperationOutcome.PENDING else None,
        reason=attempt.reason, recorded_at=attempt.asked_at,
        account=None if attempt.account is None else attempt.account.name)


async def _refusal(
    connections: Connections, body: Any, facts: ConnectionFacts, *, everything: bool,
) -> ConnectionRefusal | None:
    """Why it can't be done, as far as that is known before anything is recorded."""
    service = next((s for s in await connections.known() if s.id == body.subject), None)
    if service is None or not service.connects:
        return "at_host" if facts.at_host else "not_offered"
    if facts.at_host:
        return "at_host"
    if body.kind in (ACCEPT, LEAVE):
        return "not_allowed" if body.kind == ACCEPT and not everything else None
    offered = offers_of(service, facts, everything=everything, seals=connections.reads.seals)
    if body.revision != revision_of(facts):
        return "stale_revision"
    if body.kind == GIVE and set(body.values) != set(service.asks):
        return "not_offered"
    if _NEEDS[body.kind] & set(offered):
        return None
    if body.kind != GIVE:
        return "not_connected"
    return "waiting" if facts.attempt is not None else "not_allowed"


def connection_operations_route(
    connections: Connections, *, who: WhoConnects, fresh_proof: FreshProofCheck | None,
) -> OperationRoute:
    """Declare them beside people's kinds on `POST /v1/management/operations`; without
    `fresh_proof` they are the operator's."""

    def _answer(
        outcome: OperationOutcome, payload: ConnectionChange | None = None,
    ) -> OperationAnswer[ConnectionChange]:
        return OperationAnswer(outcome=outcome, payload=payload, observed_at=datetime.now(UTC),
                               source=_SOURCE, scope=_SELF)

    async def _asked_of(caller: Caller) -> tuple[OperationOutcome | None, bool]:
        """Why `caller` may ask for nothing, or None, and whether they hold every action."""
        told: list[Held | None] = []

        async def _note(caller: Caller, read: Callable[[bool], Awaitable[Any]]) -> Any:
            async def _with(held: Held | None) -> Any:
                told.append(held)
                return await read(held is not None)
            return await who(caller, _with)

        return await refused_to_manage(caller, _note), told == ["everything"]

    async def _refused_first(
        request: OperationRequest,
    ) -> OperationAnswer[ConnectionChange] | None:
        refused, _ = await _asked_of(request.caller)
        return None if refused is None else _answer(refused)

    async def _submit(request: OperationRequest) -> OperationAnswer[ConnectionChange]:
        body, person = request.payload, asker(request.caller)
        if not isinstance(body, _Asked):
            raise TypeError("unexpected connection payload")
        refused, everything = await _asked_of(request.caller)
        if refused is not None or person is None:
            return _answer(refused or OperationOutcome.DENIED)
        kind: str = getattr(body, "kind", "")
        if await connections.reads.attempt_of(str(body.id)) is None:
            facts = (await connections.reads.connection_facts()).get(
                body.subject, ConnectionFacts())
            if kind == GIVE and not connections.reads.seals:
                return _answer(OperationOutcome.UNAVAILABLE)
            reason = await _refusal(connections, body, facts, everything=everything)
            if reason is not None:
                return _answer(OperationOutcome.REJECTED, ConnectionChange(
                    id=str(body.id), kind=kind, subject=body.subject, reason=reason,
                    outcome=OperationOutcome.REJECTED, recorded_at=datetime.now(UTC)))
            asked = body.model_dump(mode="json", include={"revision", "trying", "account"})
            asked["everything"] = everything
            if "revision" in asked:  # by the name the main process knows it
                asked["revision"] = facts.revision
        else:
            asked = {}  # it is told as it stands, and nothing of this is looked at
        found = await connections.reads.ask_connection(
            str(body.id), kind, body.subject, person_id=person, asked=asked,
            value=next(((name, SecretValue(value.get_secret_value()))
                        for name, value in body.values.items()), None)
            if isinstance(body, GiveCredential) else None)
        if found is None:
            return _answer(OperationOutcome.REJECTED)
        return _answer(_outcome(found), _item(found))

    async def _of_another(caller: Caller, id_: str, held: Held) -> Attempt | None:
        """An attempt somebody else asked for, as long as `caller` may do something with it."""
        facts, everything = await connections.reads.connection_facts(), held == "everything"
        for service in await connections.known():
            found = open_attempt_for(service, facts.get(service.id, ConnectionFacts()),
                                     person=asker(caller), everything=everything)
            if found is not None and found.id == id_:
                waits = everything and found.state == "answered"
                return found if waits else replace(found, account=None)
        return None

    async def _get(request: ReadRequest) -> Read[ConnectionChange]:
        async def _one(held: Held) -> ConnectionChange | None:
            id_ = request.item_id or ""
            found = await connections.reads.attempt_of(id_)
            if found is not None and found.person_id != asker(request.caller):
                found = await _of_another(request.caller, id_, held)
            return None if found is None else _item(found)

        return await read_of_held(request, _SOURCE, _one, by_management=who,
                                  clock=lambda: datetime.now(UTC), log=log)

    return OperationRoute(
        contract=ContractName.MANAGEMENT, stable_name="connection_operations",
        callers=callers_by(fresh_proof),
        kinds=tuple(OperationKindSpec(
            kind, model, fresh_proof=fresh_proof is not None, refused_first=_refused_first)
            for kind, model in _MODELS),
        result_type=ConnectionChange, submit_handler=_submit, get_handler=_get,
        fresh_proof=fresh_proof)
