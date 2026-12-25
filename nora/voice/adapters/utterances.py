"""The `intake` `woken_utterance` operation: the wake gate tells Nora what somebody said to her
after her name (docs/design/voice/README.md «Hearing»). Voice places it in the server's voice room
and records it once, as the speaker's own message; one from a server without such a room is refused
and written down nowhere. No log line holds the words."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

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
    operation_digest,
)
from nora.domain.models import NormalizedMessage
from nora.platform.bridge.contract import milliseconds
from nora.platform.bridge.envelope import Envelope, canonical_source_key
from nora.platform.bridge.rehydrate import message_to_dict
from nora.voice.adapters.contract import Id, OperationId
from nora.web.v1 import OperationKindSpec, OperationRoute

log = logging.getLogger("nora.voice.utterances")

_SOURCE = "voice.utterances"
_SCOPE = Scope(kind=ScopeKind.SELF)
_PLATFORM = "discord"
#: The gate keeps one for two transcriptions and six attempts to tell it, 106 seconds with the 30
#: seconds a transcription may take by default. `[speech.stt] timeout_seconds` up to 125 still fits.
_KEPT_AT_MOST = timedelta(minutes=5)
#: How far the gate's clock may be ahead of this one.
_AHEAD_AT_MOST = timedelta(seconds=5)
_NO_PAYLOAD = (OperationOutcome.DENIED, OperationOutcome.UNCERTAIN)
#: The words as escaped JSON, six bytes to a character at most, and what is around them.
_MAX_WORDS = 8000
_MAX_BODY_BYTES = 8 * _MAX_WORDS


class WokenUtterance(BaseModel):
    """What one person said after her name in a voice room, in words. The sound is gone by now."""

    model_config = ConfigDict(extra="forbid")

    id: OperationId
    kind: Literal["woken_utterance"]
    subject: Id = Field(description="The server it was heard on, by the platform's own word.")
    platform: Literal["discord"]
    voice_room: Id = Field(description="The voice room it was heard in.")
    account: Id = Field(description="Who spoke, by the platform's own word.")
    words: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=_MAX_WORDS, pattern=r"^[^\x00]*$")]
    heard_at: AwareDatetime = Field(description="One more than five minutes old or five seconds "
                                                "ahead is refused, unless it is a repeat.")


class WokenUtteranceItem(BaseModel):
    """What became of an utterance. It does not repeat the words."""

    id: str
    kind: Literal["woken_utterance"]
    subject: str | None = None
    outcome: OperationOutcome
    reason: Literal["no_voice_room", "not_heard_now", "operation_conflict"] | None = None
    recorded_at: datetime


class Recorded(Protocol):
    @property
    def is_new(self) -> bool: ...
    @property
    def conflict(self) -> bool: ...


RecordUtterance = Callable[[Envelope], Awaitable[Recorded]]
"""Records it with the work it asks for, durably and once, or raises."""
FindEvent = Callable[[str], Awaitable[Any]]
"""The recorded event of an id, or None."""


def _event_id(service: ServiceRegistration, operation: str) -> str:
    """The id its record has: an identity is its caller's alone."""
    return f"woken:{service.name}:{operation}"


def _ended(held: Mapping[str, Any]) -> OperationOutcome:
    return (OperationOutcome.UNCERTAIN if held["state"] == "uncertain"
            else OperationOutcome.COMPLETE)


def _message(said: WokenUtterance, room: str) -> NormalizedMessage:
    return NormalizedMessage(
        platform=_PLATFORM, conversation_id=room, conversation_type="group",
        sender_id=said.account, sender_name=None,  # nobody told it, so it is not guessed
        timestamp=milliseconds(said.heard_at), body=said.words, voice=True,
        voice_room=said.voice_room,
        # Where it was spoken, for whoever reads the trace: `room` alone says where it belongs.
        raw={"voice": True, "user_id": said.account, "guild_id": said.subject,
             "voice_channel_id": said.voice_room})


def woken_utterance_operations(
    *, record: RecordUtterance, find: FindEvent, room_of: Callable[[str], str | None],
    account_key: str, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> OperationRoute:
    """Declare `woken_utterance` on `POST /v1/intake/operations`. `room_of` is the one text room
    of a server that takes what is heard there, or None."""

    def _answer(
        said: WokenUtterance, outcome: OperationOutcome, reason: Any = None,
        at: datetime | None = None,
    ) -> OperationAnswer[WokenUtteranceItem]:
        return OperationAnswer(
            outcome=outcome, observed_at=clock(), source=_SOURCE, scope=_SCOPE,
            complete=outcome is not OperationOutcome.UNCERTAIN,
            failed_sources=(_SOURCE,) if outcome is OperationOutcome.UNCERTAIN else (),
            payload=None if outcome in _NO_PAYLOAD else WokenUtteranceItem(
                id=said.id, kind="woken_utterance", subject=said.subject, outcome=outcome,
                reason=reason, recorded_at=at or clock()))

    def _standing(
        said: WokenUtterance, held: Mapping[str, Any], digest: str,
    ) -> OperationAnswer[WokenUtteranceItem]:
        if not str(held["source_key"]).endswith(digest):
            return _answer(said, OperationOutcome.REJECTED, "operation_conflict",
                           held["created_at"])
        # Begun without an end only where she hears Discord herself: there it is handed on in this
        # process, and a stop in between leaves it so.
        return _answer(said, _ended(held), at=held["created_at"])

    async def _submit(request: OperationRequest) -> OperationAnswer[WokenUtteranceItem]:
        said, service = request.payload, request.caller.service
        if not isinstance(said, WokenUtterance):
            raise TypeError("unexpected utterance operation payload")
        if service is None or said.platform not in service.sources:
            return _answer(said, OperationOutcome.DENIED)
        event, digest = _event_id(service, said.id), operation_digest(said.model_dump(mode="json"))
        if (held := await find(event)) is not None:
            return _standing(said, held, digest)
        # The room's newest line is told by this time, so the gate does not choose it freely.
        if not -_AHEAD_AT_MOST <= clock() - said.heard_at <= _KEPT_AT_MOST:
            log.warning("a woken utterance was refused: its time is not one it can be told at")
            return _answer(said, OperationOutcome.REJECTED, "not_heard_now")
        room = room_of(said.subject)
        if room is None:
            log.warning("a woken utterance was refused: no conversation in policy.toml has "
                        "voice = true for its server %s", said.subject)
            return _answer(said, OperationOutcome.REJECTED, "no_voice_room")
        at = milliseconds(said.heard_at)
        recorded = await record(Envelope(
            platform=_PLATFORM, account_key=account_key, kind="message",
            source_key=canonical_source_key(
                _PLATFORM, account_key, room, "message", f"{event}:{digest}"),
            event_id=event, conversation_id=room, conversation_type="group",
            sender_id=said.account, sender_name=None, sent_ms=at,
            received_ms=milliseconds(clock()), queued_ms=milliseconds(clock()),
            time_quality="upstream", message=message_to_dict(_message(said, room))))
        held = await find(event)
        if held is None:
            raise RuntimeError("the utterance was not kept")
        if recorded.is_new:
            log.info("a woken utterance was taken in for %s", room)
        return _standing(said, held, digest)

    async def _get(request: ReadRequest) -> Read[WokenUtteranceItem]:
        service, item = request.caller.service, None
        if service is not None and request.item_id is not None:
            held = await find(_event_id(service, request.item_id))
            item = None if held is None else WokenUtteranceItem(
                id=request.item_id, kind="woken_utterance",
                subject=str(held["conversation_id"]).partition("/")[0],
                outcome=_ended(held), recorded_at=held["created_at"])
        return Read(outcome=ReadOutcome.NOTHING_FOUND if item is None else ReadOutcome.OK,
                    payload=item, observed_at=clock(), source=_SOURCE, scope=_SCOPE)

    return OperationRoute(
        contract=ContractName.INTAKE, stable_name="woken_utterances",
        callers=frozenset({CallerKind.SERVICE}),
        kinds=(OperationKindSpec("woken_utterance", WokenUtterance),),
        result_type=WokenUtteranceItem, max_body_bytes=_MAX_BODY_BYTES,
        submit_handler=_submit, get_handler=_get)
