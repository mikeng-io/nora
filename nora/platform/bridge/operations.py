"""What Nora asks of a platform, recorded in `bridge_action` before it is done (docs/design/api/
conventions.md «Operations»). A row keeps the words it always had: an act that was recorded
before, and is sent again, is then still the same act, and is not done twice."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from nora.domain.api import (
    Caller,
    OperationAnswer,
    OperationOutcome,
    OperationRequest,
    Read,
    ReadOutcome,
    ReadRequest,
    Scope,
    ScopeKind,
)
from nora.domain.operation_records import Effect, Ended
from nora.platform.bridge.contract import (
    RATE_LIMITED,
    Edit,
    Poll,
    React,
    Send,
    ShowTyping,
    Vote,
    milliseconds,
    moment,
)
from nora.platform.bridge.service import ActionReply, DurableActionService

log = logging.getLogger("nora.bridge.operations")

#: Whose operations keep their id as it is; another caller's is kept under its name.
NORA = "nora"
_SCOPE = Scope(kind=ScopeKind.INSTALLATION)
_NO_PAYLOAD = (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN)
_OP = {"show_typing": "typing"}
_KIND = {op: kind for kind, op in _OP.items()}
#: How an executor says for how long the platform asks to wait.
WAIT = "retry_after="
#: The contract's words for what the rows call otherwise.
_REASONS = {"attachment_missing": "no_such_file", "no_channel": "no_such_room"}

Execute = Callable[[Mapping[str, Any]], Awaitable[ActionReply]]


def _request(op: Any) -> dict[str, Any]:
    """An operation in the words of its row."""
    target = {"kind": "dm" if op.direct else "group",
              "id": op.room if isinstance(op, Edit | React | Vote) else op.subject,
              "thread": op.thread or ""}
    if isinstance(op, Send):
        quote = op.quote
        return {
            "target": target, "text": op.text,
            "mentions": [{"start": m.start, "length": m.length, "recipient": m.account,
                          "handle": m.handle} for m in op.mentions],
            "styles": [{"start": s.start, "length": s.length, "style": s.style.upper()}
                       for s in op.styles],
            "preview": None if op.preview is None else op.preview.model_dump(),
            "attachments": [{"key": a.key, "file_name": a.name, "media_type": a.media_type,
                             **({"animated": True} if a.animated else {})}
                            for a in op.attachments],
            "quote": None if quote is None else {
                "ts": milliseconds(quote.sent_at), "author_id": quote.account,
                "platform_message_id": quote.id}}
    if isinstance(op, React):
        return {"target": target, "emoji": op.emoji, "to_author": op.account,
                "to_timestamp": 0 if op.sent_at is None else milliseconds(op.sent_at),
                "to_message_id": op.subject or "", "remove": op.remove}
    if isinstance(op, Edit):
        return {"target": target, "message_id": op.subject or "", "text": op.text}
    if isinstance(op, Poll):
        return {"target": target, "question": op.question, "options": op.options,
                "multiple": op.multiple}
    if isinstance(op, Vote):
        return {"target": target, "poll": op.subject, "options": op.options}
    if isinstance(op, ShowTyping):
        return {"target": target}
    raise TypeError(f"a bridge does no {op.kind}")


def action_of(op: Any, action_id: str) -> dict[str, Any]:
    """The act an operation asks for, as the ledger and the executors know it."""
    return {"action_id": action_id, "op": _OP.get(op.kind, op.kind), "request": _request(op),
            "owner": op.authority.model_dump()}


def _ended(reply: ActionReply) -> Ended:
    outcome = {
        "confirmed": OperationOutcome.COMPLETE, "rejected": OperationOutcome.REJECTED,
        "unavailable": OperationOutcome.UNAVAILABLE,
    }.get(reply.state, OperationOutcome.UNCERTAIN)
    if outcome is OperationOutcome.REJECTED and reply.kind == "unsupported":
        outcome = OperationOutcome.UNSUPPORTED
    refs = reply.platform_refs or ((reply.platform_ref,) if reply.platform_ref else ())
    said: dict[str, Any] = {"messages": list(refs), "detail": reply.message}
    if reply.platform_ms is not None:
        said["sent_at"] = moment(reply.platform_ms).isoformat()
    return Ended(outcome, reply.kind or None, said)


def _reply(ended: Ended) -> ActionReply:
    state = {
        OperationOutcome.COMPLETE: "confirmed", OperationOutcome.REJECTED: "rejected",
        OperationOutcome.DENIED: "rejected", OperationOutcome.UNSUPPORTED: "rejected",
        OperationOutcome.UNAVAILABLE: "rejected",  # said before anything was done
    }.get(ended.outcome, "uncertain")
    kind = "" if ended.outcome is OperationOutcome.COMPLETE else (
        "unsupported" if ended.outcome is OperationOutcome.UNSUPPORTED
        else ended.reason or ended.outcome.value)
    refs = tuple(ended.said.get("messages") or ())
    sent_at = ended.said.get("sent_at")
    return ActionReply(
        state, kind=kind, message=str(ended.said.get("detail") or ""),
        platform_ref=refs[0] if refs else None, platform_refs=refs,
        platform_ms=None if sent_at is None else milliseconds(datetime.fromisoformat(sent_at)))


def platform_effect(act: Execute) -> Effect:
    """What a platform's executor does, as the effect of an operation."""
    async def _do(request: OperationRequest) -> Ended:
        op = request.payload
        return _ended(await act(action_of(op, _action_id(request.caller, op.id))))
    return _do


def _action_id(caller: Caller, operation_id: str) -> str:
    """An identity is its caller's alone; `/` is in no operation's id."""
    name = caller.service.name if caller.service is not None else caller.kind.value
    return operation_id if name == NORA else f"{name}/{operation_id}"


def _retry_after(kind: str, message: str) -> float | None:
    if kind != RATE_LIMITED or not message.startswith(WAIT):
        return None
    try:
        return max(float(message.removeprefix(WAIT)), 0.0)
    except ValueError:
        return None


class _Begun(asyncio.Event):
    """One operation this process is doing; set once its identity is written down, or could not
    be."""


class BridgeActionRecords:
    """`OperationRecords` over a bridge's rows of `bridge_action`. What asks is checked against
    Nora's own records before anything is done (`validate_owner`)."""

    def __init__(self, actions: DurableActionService, *, source: str) -> None:
        self._actions, self._source = actions, source
        self._in_flight: dict[str, _Begun] = {}
        self._idle = asyncio.Event()
        self._idle.set()

    async def submit(self, request: OperationRequest, *, effect: Effect) -> OperationAnswer[Any]:
        op = request.payload
        action_id = _action_id(request.caller, str(op.id))
        # A second one waits until the first is written down: only one of them may find it new.
        while (other := self._in_flight.get(action_id)) is not None and not other.is_set():
            await other.wait()
        mine = _Begun()
        first = self._in_flight.setdefault(action_id, mine) is mine
        self._idle.clear()

        async def _execute(action: Mapping[str, Any]) -> ActionReply:
            mine.set()
            return _reply(await effect(request))

        try:
            reply = await self._actions.run(action_of(op, action_id), execute=_execute)
            if reply.state == "unavailable":
                return self._answer(OperationOutcome.UNAVAILABLE, None)
            if reply.kind == "owner":
                return self._refused(op, OperationOutcome.DENIED, "not_authorised")
            if reply.state == "conflict":
                return self._refused(op, OperationOutcome.REJECTED, "operation_conflict")
            if reply.state == "uncertain":
                return self._answer(OperationOutcome.UNCERTAIN, None)
            row = await self._actions.row(action_id)
            if row is None:  # refused before it was written down
                return self._refused(op, OperationOutcome.REJECTED, reply.kind)
            item = self._item(str(op.id), row, in_flight=not first)
            return self._answer(OperationOutcome(item["outcome"]), item)
        except Exception as exc:  # noqa: BLE001 — it may have happened: never a failure
            log.error("operation begun without an end: %s", type(exc).__name__)
            return self._answer(OperationOutcome.UNCERTAIN, None)
        finally:
            mine.set()
            if self._in_flight.get(action_id) is mine:
                del self._in_flight[action_id]
                if not self._in_flight:
                    self._idle.set()

    async def settled(self) -> None:
        """Wait until no act is under way, also none whose caller has hung up."""
        await self._idle.wait()

    async def get(self, request: ReadRequest) -> Read[Any]:
        """The record of an identity, for the caller it was recorded for; raises when unreadable.
        A bridge's own acts, such as a receipt, are nobody's to read."""
        operation_id = str(request.item_id)
        action_id = _action_id(request.caller, operation_id)
        in_flight = action_id in self._in_flight  # before the row: it may end in between
        row = None if "/" in operation_id else await self._actions.row(action_id)
        if row is not None and row["owner_kind"] == "event_receipt":
            row = None
        return Read(
            outcome=ReadOutcome.NOTHING_FOUND if row is None else ReadOutcome.OK,
            payload=None if row is None else self._item(operation_id, row, in_flight=in_flight),
            observed_at=datetime.now(UTC), source=self._source, scope=_SCOPE)

    @staticmethod
    def _item(
        operation_id: str, row: Mapping[str, Any], *, in_flight: bool,
    ) -> dict[str, Any]:
        """A row in the contract's words; one without an end is `pending` or `uncertain`."""
        error, asked = row.get("error") or {}, row["request"]
        kind, message = str(error.get("kind") or ""), str(error.get("message") or "")
        ref, refs, ms = row.get("platform_ref"), row.get("platform_refs"), row.get("platform_ms")
        ended = row["state"] not in ("prepared", "started")
        outcome = _ended(ActionReply(row["state"], kind=kind)).outcome if ended else (
            OperationOutcome.PENDING if in_flight else OperationOutcome.UNCERTAIN)
        return {
            "id": operation_id, "kind": _KIND.get(row["op"], row["op"]),
            "subject": asked.get("to_message_id") or asked.get("message_id") or asked.get("poll")
            or (None if row["op"] in ("react", "edit") else (asked.get("target") or {}).get("id")),
            "outcome": outcome.value, "reason": _REASONS.get(kind, kind) or None,
            "recorded_at": row["created_at"],
            "authority": {"kind": row["owner_kind"], "id": row["owner_id"],
                          "generation": row["owner_generation"]},
            "messages": list(refs or ([ref] if ref else ())),
            "sent_at": None if ms is None else moment(ms),
            "retry_after_seconds": _retry_after(kind, message)}

    def _refused(self, op: Any, outcome: OperationOutcome, reason: str) -> OperationAnswer[Any]:
        """One that changed nothing, and is not recorded."""
        return self._answer(outcome, {
            "id": op.id, "kind": op.kind, "subject": getattr(op, "subject", None),
            "outcome": outcome.value, "reason": reason, "recorded_at": datetime.now(UTC)})

    def _answer(
        self, outcome: OperationOutcome, payload: dict[str, Any] | None,
    ) -> OperationAnswer[Any]:
        away = outcome in _NO_PAYLOAD
        return OperationAnswer(
            outcome=outcome, payload=None if away else payload, observed_at=datetime.now(UTC),
            source=self._source, scope=_SCOPE, failed_sources=(self._source,) if away else (),
            complete=not away)
