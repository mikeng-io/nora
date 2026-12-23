"""Use case for the `intake` `pick`: whoever an offer was put to, and may speak in its room,
chooses one of its options while it is open. What Nora does about it follows from the record."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol
from uuid import UUID

from nora.conversation.domain.direct_transcript import DirectAccess
from nora.conversation.domain.picks import NewPick, PickRejection, Picks, RecordedPick
from nora.domain.api import (
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
)
from nora.domain.managed import Verdict, room_scope_id
from nora.domain.management import Scope as AccessScope
from nora.domain.management import ScopeKind as AccessScopeKind

log = logging.getLogger("nora.conversation.picks")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "intake.picks"


class SeenOffer(Protocol):
    """An offer as the actor may see it (`nora.memory` `ShownOffer`)."""

    @property
    def unit(self) -> str: ...
    @property
    def id(self) -> str: ...
    @property
    def place(self) -> tuple[str, str]: ...
    @property
    def asked_as(self) -> tuple[str, ...]: ...


#: One offer for a viewer by its id; nothing found when they may not see its matter.
SeeOffer = Callable[[str, str], Awaitable[Read[Any]]]


def _now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class PickAnswer:
    """What a pick came to: recorded, or why it changed nothing."""

    id: UUID
    offer_id: str
    option: str
    reason: PickRejection | None
    recorded_at: datetime


class PickOperations:
    def __init__(
        self, *, picks: Picks, see: SeeOffer, access: DirectAccess, taken: bool,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._picks = picks
        self._see = see
        self._access = access
        # Whether a running Nora acts on picks: none is taken that nobody would act on.
        self._taken = taken
        self._clock = clock

    def _answer(self, outcome: OperationOutcome, observed_at: datetime,
                payload: PickAnswer | None = None) -> OperationAnswer[PickAnswer]:
        failed = outcome in (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN)
        return OperationAnswer(
            outcome=outcome, payload=payload, observed_at=observed_at, source=_SOURCE,
            scope=_SELF_SCOPE, failed_sources=(_SOURCE,) if failed else (), complete=not failed)

    def _recorded(self, pick: RecordedPick, operation_id: UUID) -> PickAnswer:
        return PickAnswer(operation_id, pick.offer, pick.option, None, pick.recorded_at)

    async def _actors(self, actor: str) -> frozenset[str]:
        return frozenset({actor, *await self._access.former_persons(actor)})

    async def take(
        self, *, actor: str, operation_id: UUID, offer_id: str, option: str,
    ) -> OperationAnswer[PickAnswer]:
        """Record `actor`'s pick, or change the one they made before."""
        now = self._clock()

        def _reject(reason: PickRejection) -> OperationAnswer[PickAnswer]:
            return self._answer(OperationOutcome.REJECTED, now, PickAnswer(
                operation_id, offer_id, option, reason, now))

        try:
            held = await self._picks.find(await self._actors(actor), operation_id)
            if held is not None:
                answer = self._recorded(held, operation_id)
                if (answer.offer_id, answer.option) != (offer_id, option):
                    return _reject("operation_conflict")
                return self._answer(OperationOutcome.COMPLETE, now, answer)
            seen = await self._see(actor, offer_id)
            if seen.outcome is ReadOutcome.NOTHING_FOUND:
                return _reject("no_such_offer")
            offer: SeenOffer | None = seen.payload
            if offer is None:
                return self._answer(OperationOutcome.UNAVAILABLE, now)
            if not offer.asked_as:
                return _reject("not_asked")
            if not self._taken:
                return self._answer(OperationOutcome.UNAVAILABLE, now)
            verdict = (await self._access.check(
                scope=AccessScope(AccessScopeKind.ROOM, room_scope_id(*offer.place)),
                person_id=actor, permit="speak")).verdict
        except Exception as exc:  # noqa: BLE001 — fail closed; never log a person or the words
            log.error("pick refused: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNAVAILABLE, now)
        if verdict is not Verdict.ALLOWED:
            return self._answer(OperationOutcome.DENIED if verdict is Verdict.DENIED
                                else OperationOutcome.UNAVAILABLE, now)
        try:
            made = await self._picks.record(
                NewPick(offer.unit, offer.id, actor, offer.asked_as, option),
                operation_id=operation_id, now=now)
        except Exception as exc:  # noqa: BLE001 — whether it committed is unknown
            log.error("pick write failed: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNCERTAIN, now)
        if not isinstance(made, RecordedPick):
            return _reject(made)
        return self._answer(OperationOutcome.COMPLETE, now, self._recorded(made, operation_id))

    async def get(self, actor: str, *, operation_id: str) -> Read[PickAnswer]:
        """Read back one of `actor`'s own picks."""
        now = self._clock()
        try:
            parsed = UUID(operation_id)
        except ValueError:
            parsed = None
        try:
            held = None if parsed is None else await self._picks.find(
                await self._actors(actor), parsed)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("pick read failed: error=%s", type(exc).__name__)
            return Read(outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=now,
                        source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,),
                        complete=False)
        if held is None or parsed is None:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=now,
                        source=_SOURCE, scope=_SELF_SCOPE)
        return Read(outcome=ReadOutcome.OK, payload=self._recorded(held, parsed),
                    observed_at=now, source=_SOURCE, scope=_SELF_SCOPE)
