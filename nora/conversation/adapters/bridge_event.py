"""The `intake` `event` operation: a bridge hands Nora one captured event over her private door,
as an operation whose identity is the event's own id. The envelope is checked here, so a broken
one is `rejected` with a closed reason, and what is refused is kept nowhere and logged nowhere."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from nora.domain.api import (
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
    ServiceRegistration,
)
from nora.platform.bridge.envelope import KINDS, Envelope
from nora.platform.bridge.rehydrate import message_from_dict
from nora.web.v1 import OperationKindSpec, OperationRoute

#: The largest envelope a bridge writes, with room: Discord's longest message, 4,000 characters,
#: at most three times (body, raw content, quote) at 12 bytes each as escaped JSON is about 144 KB,
#: beside at most 10 attachments' and the mentions' metadata. Signal's inline text is shorter.
ENVELOPE_MAX_BYTES = 256 * 1024
#: Twice the envelope, so an envelope over its limit still reaches this owner and is answered
#: `rejected` with its reason; a body past this is refused by the door before anyone reads it.
EVENT_BODY_BYTES = 2 * ENVELOPE_MAX_BYTES

RejectReason = Literal["broken", "too_large", "unknown_version", "unknown_kind", "source_conflict"]
_SOURCE = "conversation.bridge_events"
_SCOPE = Scope(kind=ScopeKind.SELF)
_SEP = "\x1f"


class Recorded(Protocol):
    @property
    def event_id(self) -> str: ...
    @property
    def conflict(self) -> bool: ...


RecordEvent = Callable[[Envelope], Awaitable[Recorded]]
"""Records an event and its work durably, or raises; repeats act once."""
FindEvent = Callable[[str], Awaitable[Mapping[str, Any] | None]]
"""The recorded event either of its ids names, or None."""


class BridgeEventOperation(BaseModel):
    """`event`: one captured event, its `id` the envelope's own event id."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: str = Field(min_length=1, max_length=128)
    kind: Literal["event"]
    envelope: dict[str, Any]


class BridgeEventItem(BaseModel):
    """The answer: the id that was sent, the canonical id of the recorded event, or why it was
    refused."""

    id: str
    kind: Literal["event"]
    event_id: str | None = None
    reason: RejectReason | None = None


def _refusal(fields: dict[str, Any]) -> RejectReason:
    """Why an envelope that `Envelope.from_fields` refused cannot be taken."""
    version = fields.get("v")
    if version not in (1, 2) or isinstance(version, bool):
        return "unknown_version"
    if fields.get("kind") not in KINDS:
        return "unknown_kind"
    return "broken"


def _whole(value: Any, *, optional: bool = True) -> bool:
    """An integer a BIGINT column holds; a bool is not one."""
    if value is None:
        return optional
    return type(value) is int and 0 <= value < 2**63


def _storable(envelope: Envelope) -> bool:
    """Whether each value fits its column and the ingest, so no retry fails on it in the store."""
    try:
        if envelope.message is not None:
            message_from_dict(envelope.message)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    return (all(_whole(v, optional=False) for v in (envelope.received_ms, envelope.queued_ms))
            and _whole(envelope.sent_ms) and _whole(envelope.admission_rev)
            and isinstance(envelope.sender_name, str | None)
            and isinstance(envelope.receipt, dict | None))


def _check(body: BridgeEventOperation) -> Envelope | RejectReason:
    """The envelope, or why it is refused: too large, unreadable, or not the event it names."""
    encoded = json.dumps(body.envelope, separators=(",", ":"))
    if len(encoded.encode()) > ENVELOPE_MAX_BYTES:
        return "too_large"
    try:
        envelope = Envelope.from_fields(body.envelope)
    except (AttributeError, KeyError, TypeError, ValueError):
        return _refusal(body.envelope)
    source = envelope.source_key.split(_SEP)
    if (envelope.event_id != body.id or len(source) != 5 or source[:4] != [
            envelope.platform, envelope.account_key, envelope.conversation_id, envelope.kind]
            # Postgres stores no NUL, in text or in JSON.
            or "\\u0000" in encoded or not _storable(envelope)):
        return "broken"
    return envelope


def _account(platform: str, account_key: str) -> str:
    return f"{platform}:{account_key}"


def _registered(service: ServiceRegistration | None, envelope: Envelope) -> bool:
    """An event of a registered source for the service's own account; no sources accepts none."""
    return (service is not None and envelope.platform in service.sources
            and service.platform_account == _account(envelope.platform, envelope.account_key))


def bridge_event_operations_route(
    *, record: RecordEvent, find: FindEvent,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> OperationRoute:
    """Declare `event` on `POST /v1/intake/operations` for services, and its read-back by either
    of the event's ids, for the service of the event's account alone."""

    def _answer(outcome: OperationOutcome, item: BridgeEventItem | None) -> OperationAnswer[Any]:
        return OperationAnswer(outcome=outcome, payload=item, observed_at=clock(),
                               source=_SOURCE, scope=_SCOPE)

    async def _submit(request: OperationRequest) -> OperationAnswer[BridgeEventItem]:
        body = request.payload
        if not isinstance(body, BridgeEventOperation):
            raise TypeError("unexpected event operation payload")
        checked = _check(body)
        if isinstance(checked, str):
            return _answer(OperationOutcome.REJECTED,
                           BridgeEventItem(id=body.id, kind="event", reason=checked))
        if not _registered(request.caller.service, checked):
            return _answer(OperationOutcome.DENIED, None)
        recorded = await record(checked)
        if recorded.conflict:
            return _answer(OperationOutcome.REJECTED, BridgeEventItem(
                id=body.id, kind="event", reason="source_conflict"))
        return _answer(OperationOutcome.COMPLETE, BridgeEventItem(
            id=body.id, kind="event", event_id=recorded.event_id))

    async def _get(request: ReadRequest) -> Read[BridgeEventItem]:
        if request.item_id is None:
            raise ValueError("get_operation requires item_id")
        row = await find(request.item_id)
        service = request.caller.service
        if row is None or service is None or service.platform_account != _account(
                str(row["platform"]), str(row["account_key"])):
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=clock(),
                        source=_SOURCE, scope=_SCOPE)
        return Read(outcome=ReadOutcome.OK, payload=BridgeEventItem(
            id=request.item_id, kind="event", event_id=str(row["id"])),
            observed_at=clock(), source=_SOURCE, scope=_SCOPE)

    return OperationRoute(
        contract=ContractName.INTAKE,
        stable_name="bridge_event_operations",
        callers=frozenset({CallerKind.SERVICE}),
        kinds=(OperationKindSpec("event", BridgeEventOperation),),
        result_type=BridgeEventItem,
        submit_handler=_submit,
        get_handler=_get,
        max_body_bytes=EVENT_BODY_BYTES,
    )
