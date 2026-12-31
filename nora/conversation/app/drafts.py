"""Use cases for `graph` `drafts` and the `intake` `approval`: the asker reads the words Nora
proposes to say for them, and approves them once. Sending is the running Nora's."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from nora.conversation.app.direct_transcript import TextScreen
from nora.conversation.domain.direct_transcript import DirectAccess
from nora.conversation.domain.drafts import (
    Draft,
    DraftReason,
    Drafts,
    DraftState,
    standing,
)
from nora.domain.api import (
    InvalidCursorError,
    NamedRoom,
    OperationAnswer,
    OperationOutcome,
    Page,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
    decode_cursor,
    encode_cursor,
)
from nora.domain.lineage import PORTAL
from nora.domain.managed import CheckResult, Verdict, room_scope_id
from nora.domain.management import Scope as AccessScope
from nora.domain.management import ScopeKind as AccessScopeKind
from nora.domain.values import now_utc
from nora.domain.values import parse_uuid as _uuid

log = logging.getLogger("nora.conversation.drafts")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_READ_SOURCE = "graph.drafts"
_SOURCE = "intake.approvals"
_ORDER = "made_at desc,id desc"

RoomLabel = Callable[[str, str], str]
#: The id a room is registered under, given any of its ids.
PrimaryRoom = Callable[[str, str], str]
#: The draft is not one of the actor's or not there, waits no longer, or the operation's identity
#: was used for another draft.
ApprovalRejection = Literal["no_such_draft", "draft_not_waiting", "operation_conflict"]


class ViewerRooms(Protocol):
    """The rooms a person may view now, by platform and conversation id."""

    @property
    def rooms(self) -> frozenset[tuple[str, str]]: ...


#: Asked in one question; a `CheckResult` means it could not be answered.
ViewerAccess = Callable[[str], Awaitable[ViewerRooms | CheckResult]]


@dataclass(frozen=True)
class ShownDraft:
    """A draft as its asker sees it: the room by id and name only while they may view it, and no
    words where Nora may not say them."""

    draft: Draft
    state: DraftState
    reason: DraftReason | None
    text: str | None
    room: NamedRoom | None
    #: The message it was asked for in, where that is a line of the asker's own portal room.
    line: int | None


@dataclass(frozen=True)
class Approval:
    """What an approval came to: recorded, or why it changed nothing, and how its draft stands."""

    id: UUID
    draft_id: UUID
    reason: ApprovalRejection | None
    state: DraftState | None
    recorded_at: datetime


def encode_draft_cursor(draft: Draft) -> str:
    """The place after `draft` in the walk."""
    return encode_cursor({"v": 1, "t": draft.made_at.astimezone(UTC).isoformat(),
                          "id": str(draft.id)})


def decode_draft_cursor(token: str) -> tuple[datetime, UUID]:
    """The place a cursor names, or raise."""
    data = decode_cursor(token)
    raw_id, raw_at = data.get("id"), data.get("t")
    draft_id = _uuid(raw_id) if isinstance(raw_id, str) else None
    if set(data) != {"v", "t", "id"} or data["v"] != 1 or draft_id is None:
        raise InvalidCursorError("invalid draft cursor")
    try:
        at = datetime.fromisoformat(raw_at) if isinstance(raw_at, str) else None
    except ValueError as exc:
        raise InvalidCursorError("invalid draft cursor") from exc
    if at is None or at.utcoffset() is None:
        raise InvalidCursorError("invalid draft cursor")
    return at, draft_id


def _standing(
    draft: Draft, now: datetime, screen: TextScreen,
) -> tuple[DraftState, DraftReason | None]:
    """How it stands; words Nora may not say are refused before anybody approves them."""
    state, reason = standing(draft, now)
    return ("refused", "guard") if state == "waiting" and screen(draft.text) else (state, reason)


class DraftReads:
    """The asker's own drafts, and nobody else's."""

    def __init__(
        self, *, drafts: Drafts, access: DirectAccess, viewer_access: ViewerAccess,
        screen: TextScreen, room_label: RoomLabel | None = None,
        primary_room: PrimaryRoom | None = None,
        clock: Callable[[], datetime] = now_utc, outside: bool = False,
    ) -> None:
        self._drafts = drafts
        # For an MCP client: only what was asked for in a shared room, and is for one.
        self._outside = outside
        self._access = access
        self._viewer_access = viewer_access
        self._screen = screen
        self._room_label = room_label
        self._primary_room = primary_room
        self._clock = clock

    async def _rooms(self, viewer: str) -> frozenset[tuple[str, str]]:
        """The shared rooms the viewer may view now."""
        reach = await self._viewer_access(viewer)
        if isinstance(reach, CheckResult):
            raise LookupError("room access unavailable")
        rooms: frozenset[tuple[str, str]] = reach.rooms
        return rooms

    async def _shown(self, viewer: str, drafts: tuple[Draft, ...]) -> tuple[ShownDraft, ...]:
        """Shape rows for release, asking after they were read which rooms may be named."""
        if not drafts:
            return ()
        rooms, now = await self._rooms(viewer), self._clock()
        shown = []
        for draft in drafts:
            if self._outside and not self._may_leave(draft, rooms):
                continue
            state, reason = _standing(draft, now, self._screen)
            at = (draft.room.platform, draft.room.conversation_id)
            shown.append(ShownDraft(
                draft, state, reason, None if self._screen(draft.text) else draft.text,
                NamedRoom.of(at, self._room_label, self._primary_room)
                if at in rooms else None,
                draft.message if draft.source.platform == PORTAL else None))
        return tuple(shown)

    @staticmethod
    def _may_leave(draft: Draft, rooms: frozenset[tuple[str, str]]) -> bool:
        """Whether both where it was asked for and where it is to be said are shared `rooms`."""
        return all((room.platform, room.conversation_id) in rooms
                   for room in (draft.source, draft.room))

    async def _askers(self, viewer: str) -> frozenset[str]:
        return frozenset({viewer, *await self._access.former_persons(viewer)})

    def _unavailable(self, observed_at: datetime, exc: Exception) -> Read[Any]:
        log.error("draft read failed: error=%s", type(exc).__name__)
        return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                    source=_READ_SOURCE, scope=_SELF_SCOPE, failed_sources=(_READ_SOURCE,),
                    complete=False)

    async def list_drafts(
        self, viewer: str, *, cursor: str | None, limit: int,
    ) -> Read[Page[ShownDraft]]:
        """One page of the viewer's drafts, newest first."""
        before = decode_draft_cursor(cursor) if cursor is not None else None
        observed_at = self._clock()
        try:
            # What is withheld is never read, so neither the page's end nor its cursor tells of it.
            within = await self._rooms(viewer) if self._outside else None
            rows = await self._drafts.page(
                await self._askers(viewer), before=before, limit=limit + 1, within=within)
            items = await self._shown(viewer, rows[:limit])
            if self._outside and len(items) != len(rows[:limit]):
                raise LookupError("a room was lost meanwhile")
        except Exception as exc:  # noqa: BLE001 — fail closed; never log a person or the words
            return self._unavailable(observed_at, exc)
        more = encode_draft_cursor(rows[limit - 1]) if len(rows) > limit else None
        return Read(outcome=ReadOutcome.OK, observed_at=observed_at, source=_READ_SOURCE,
                    scope=_SELF_SCOPE,
                    payload=Page(items=items, order=_ORDER, complete=True, next_cursor=more))

    async def get_draft(self, viewer: str, *, ref: str) -> Read[ShownDraft]:
        """One of the viewer's drafts; somebody else's does not exist."""
        observed_at = self._clock()
        draft_id = _uuid(ref)
        try:
            draft = None if draft_id is None else await self._drafts.find(
                await self._askers(viewer), draft_id)
            shown = await self._shown(viewer, (draft,)) if draft is not None else ()
        except Exception as exc:  # noqa: BLE001 — fail closed; never log a person or the words
            return self._unavailable(observed_at, exc)
        return Read(outcome=ReadOutcome.OK if shown else ReadOutcome.NOTHING_FOUND,
                    payload=shown[0] if shown else None, observed_at=observed_at,
                    source=_READ_SOURCE, scope=_SELF_SCOPE)


class Approvals:
    """Approve one draft once. The operation is complete when the approval is recorded; the
    draft says what became of the words."""

    def __init__(
        self, *, drafts: Drafts, access: DirectAccess, screen: TextScreen, sent: bool,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._drafts = drafts
        self._access = access
        self._screen = screen
        # Whether a running Nora sends approved drafts: nothing is accepted that nobody would send.
        self._sent = sent
        self._clock = clock

    def _answer(self, outcome: OperationOutcome, observed_at: datetime,
                payload: Approval | None = None) -> OperationAnswer[Approval]:
        failed = outcome in (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN)
        return OperationAnswer(
            outcome=outcome, payload=payload, observed_at=observed_at, source=_SOURCE,
            scope=_SELF_SCOPE, failed_sources=(_SOURCE,) if failed else (), complete=not failed)

    def _reject(self, reason: ApprovalRejection, operation_id: UUID, draft_id: UUID,
                now: datetime, draft: Draft | None = None) -> OperationAnswer[Approval]:
        """Nothing was changed and nothing recorded, so the answer's own time stands for it."""
        state = None if draft is None else _standing(draft, now, self._screen)[0]
        return self._answer(OperationOutcome.REJECTED, now, Approval(
            operation_id, draft_id, reason, state, now))

    def _approved(self, draft: Draft, operation_id: UUID, now: datetime) -> Approval:
        return Approval(operation_id, draft.id, None, standing(draft, now)[0],
                        draft.approved_at or now)

    async def _askers(self, actor: str) -> frozenset[str]:
        return frozenset({actor, *await self._access.former_persons(actor)})

    async def take(
        self, *, actor: str, operation_id: UUID, draft_id: UUID,
    ) -> OperationAnswer[Approval]:
        """Record `actor`'s approval of their waiting draft, while they may speak in its room."""
        now = self._clock()
        try:
            askers = await self._askers(actor)
            if (held := await self._drafts.approved_by(askers, operation_id)) is not None:
                return self._repeat(held, operation_id, draft_id, now)
            draft = await self._drafts.find(askers, draft_id)
            if draft is None:
                return self._reject("no_such_draft", operation_id, draft_id, now)
            if _standing(draft, now, self._screen)[0] != "waiting":
                return self._reject("draft_not_waiting", operation_id, draft_id, now, draft)
            if not self._sent:
                return self._answer(OperationOutcome.UNAVAILABLE, now)
            verdict = (await self._access.check(
                scope=AccessScope(AccessScopeKind.ROOM, room_scope_id(
                    draft.room.platform, draft.room.conversation_id)),
                person_id=actor, permit="speak")).verdict
        except Exception as exc:  # noqa: BLE001 — fail closed; never log a person or the words
            log.error("draft approval refused: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNAVAILABLE, now)
        if verdict is not Verdict.ALLOWED:
            return self._answer(OperationOutcome.DENIED if verdict is Verdict.DENIED
                                else OperationOutcome.UNAVAILABLE, now)
        return await self._record(askers, operation_id, draft_id, now)

    def _repeat(self, held: Draft, operation_id: UUID, draft_id: UUID,
                now: datetime) -> OperationAnswer[Approval]:
        if held.id != draft_id:
            return self._reject("operation_conflict", operation_id, draft_id, now)
        return self._answer(OperationOutcome.COMPLETE, now,
                            self._approved(held, operation_id, now))

    async def _record(
        self, askers: frozenset[str], operation_id: UUID, draft_id: UUID, now: datetime,
    ) -> OperationAnswer[Approval]:
        """Write it, or say how the draft stands when somebody else was first."""
        failed = False
        try:
            if (taken := await self._drafts.approve(
                    askers, draft_id, approval_id=operation_id, now=now)) is not None:
                return self._answer(OperationOutcome.COMPLETE, now,
                                    self._approved(taken, operation_id, now))
        except Exception as exc:  # noqa: BLE001 — a race on the id, or a write that failed
            log.warning("draft approval write failed: error=%s", type(exc).__name__)
            failed = True
        try:
            if (held := await self._drafts.approved_by(askers, operation_id)) is not None:
                return self._repeat(held, operation_id, draft_id, now)
            draft = await self._drafts.find(askers, draft_id)
        except Exception as exc:  # noqa: BLE001 — whether it committed is unknown
            log.error("draft approval read-back failed: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNCERTAIN, now)
        if failed:
            return self._answer(OperationOutcome.UNAVAILABLE, now)
        return self._reject("no_such_draft" if draft is None else "draft_not_waiting",
                            operation_id, draft_id, now, draft)

    async def get(self, actor: str, *, operation_id: str) -> Read[Approval]:
        """Read back one of `actor`'s own approvals, with how its draft stands now."""
        now = self._clock()
        parsed = _uuid(operation_id)
        try:
            draft = None if parsed is None else await self._drafts.approved_by(
                await self._askers(actor), parsed)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("draft approval read failed: error=%s", type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=now,
                        source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,),
                        complete=False)
        if draft is None or parsed is None:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=now,
                        source=_SOURCE, scope=_SELF_SCOPE)
        return Read(outcome=ReadOutcome.OK, payload=self._approved(draft, parsed, now),
                    observed_at=now, source=_SOURCE, scope=_SELF_SCOPE)
