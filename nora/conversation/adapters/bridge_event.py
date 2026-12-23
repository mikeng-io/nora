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
from nora.domain.models import NormalizedMessage
from nora.domain.observations import Observation
from nora.platform.bridge.envelope import (
    KINDS,
    MAX_EVENT_ID_CHARS,
    V1_KINDS,
    Envelope,
    wire_ok,
)
from nora.platform.bridge.rehydrate import message_from_dict, observation_from_dict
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

    id: str = Field(min_length=1, max_length=MAX_EVENT_ID_CHARS)
    kind: Literal["event"]
    envelope: dict[str, Any]


class BridgeEventItem(BaseModel):
    """The answer: the id that was sent, the canonical id of the recorded event, or why it was
    refused."""

    id: str
    kind: Literal["event"]
    event_id: str | None = None
    reason: RejectReason | None = None


_TEXT_FIELDS = ("platform", "account_key", "kind", "source_key", "event_id", "conversation_id",
                "conversation_type", "sender_id", "time_quality")


def _known(fields: dict[str, Any]) -> RejectReason | None:
    """An envelope of a version or kind Nora does not know: the bridge is newer than she is."""
    version, kind = fields.get("v"), fields.get("kind")
    if type(version) is not int or version not in (1, 2):
        return "unknown_version"
    if not isinstance(kind, str):
        return "broken"
    if kind not in KINDS:
        return "unknown_kind"
    return "broken" if version == 1 and kind not in V1_KINDS else None


def _whole(value: Any, *, optional: bool = True) -> bool:
    """A count or a time a BIGINT column holds; a bool is not one."""
    if value is None:
        return optional
    return type(value) is int and 0 <= value < 2**63


def _typed(fields: dict[str, Any]) -> bool:
    """Every field has the type its column and the work that follows read, uncoerced."""
    trace, receipt = fields.get("trace") or {}, fields.get("receipt")
    return (all(isinstance(fields.get(name), str) for name in _TEXT_FIELDS)
            and all(_whole(fields.get(n), optional=False) for n in ("received_ms", "queued_ms"))
            and _whole(fields.get("sent_ms")) and _whole(fields.get("admission_rev"))
            and isinstance(fields.get("sender_name"), str | None)
            and isinstance(trace, dict) and all(isinstance(v, str) for v in trace.values())
            and (receipt is None or (isinstance(receipt, dict)
                                     and all(isinstance(v, str) for v in receipt.values())))
            and isinstance(fields.get("attachments") or [], list)
            and all(isinstance(a, dict) for a in fields.get("attachments") or []))


def _message_typed(d: dict[str, Any]) -> bool:
    """The message's own values have the types ingest reads, so it cannot fail there on them."""
    quote, media = d.get("quote"), d.get("media") or []
    return (isinstance(d.get("body"), str) and _whole(d.get("timestamp"), optional=False)
            and isinstance(d.get("raw") or {}, dict) and isinstance(d.get("message_id", ""), str)
            and isinstance(d.get("thread", ""), str)
            and isinstance(d.get("mentions") or [], list)
            and all(isinstance(m, str) for m in d.get("mentions") or [])
            and (quote is None or (isinstance(quote, dict) and _whole(quote.get("quoted_ts"))
                                   and isinstance(quote.get("author_id"), str)
                                   and isinstance(quote.get("text") or "", str)))
            and isinstance(media, list) and all(
                isinstance(a, dict) and isinstance(a.get("platform_id"), str)
                and _whole(a.get("size")) for a in media))


def _bound(envelope: Envelope, message: NormalizedMessage | None,
           observation: Observation | None) -> bool:
    """Inner values name the envelope's own platform, room, room type and sender, no record."""
    if message is not None and (
            (message.platform, message.conversation_id, message.conversation_type,
             message.sender_id, message.sender_name) != (
                envelope.platform, envelope.conversation_id, envelope.conversation_type,
                envelope.sender_id, envelope.sender_name)
            # A quoted row id, or what a message was asked about, names a record of Nora's: only a
            # portal line carries one.
            or message.about is not None
            or (message.quote is not None and message.quote.row_id is not None)):
        return False
    return observation is None or (
        (observation.scope.platform, observation.scope.account_key,
         observation.scope.conversation_id, observation.actor_id) == (
            envelope.platform, envelope.account_key, envelope.conversation_id,
            envelope.sender_id)
        and (envelope.kind in V1_KINDS or envelope.kind == observation.object_kind))


def _check(body: BridgeEventOperation) -> Envelope | RejectReason:
    """The envelope, or why it is refused; never raises: unstorable or mismatched is `broken`."""
    fields = body.envelope
    if not wire_ok(fields):
        return "broken"
    if len(json.dumps(fields, separators=(",", ":")).encode()) > ENVELOPE_MAX_BYTES:
        return "too_large"
    if (unknown := _known(fields)) is not None:
        return unknown
    if not _typed(fields):
        return "broken"
    try:
        envelope = Envelope.from_fields(fields)
        if envelope.message is not None and not _message_typed(envelope.message):
            return "broken"
        message = None if envelope.message is None else message_from_dict(envelope.message)
        observation = (None if envelope.observation is None
                       else observation_from_dict(envelope.observation))
    except (AttributeError, LookupError, TypeError, ValueError):
        return "broken"
    source = envelope.source_key.split(_SEP)
    if (envelope.event_id != body.id or len(source) != 5 or source[:4] != [
            envelope.platform, envelope.account_key, envelope.conversation_id, envelope.kind]
            or not _bound(envelope, message, observation)):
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
