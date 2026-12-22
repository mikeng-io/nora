"""Use case for `intake` `message`: a person says something to Nora in their portal room."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID

from nora.conversation.domain.direct_transcript import DirectAccess
from nora.conversation.domain.portal_message import PortalLine, PortalLines, PortalMessageRecord
from nora.domain.api import (
    OperationAnswer,
    OperationOutcome,
    Read,
    ReadOutcome,
    Scope,
    ScopeKind,
)
from nora.domain.lineage import PORTAL
from nora.domain.managed import Verdict
from nora.domain.management import Scope as AccessScope
from nora.domain.management import ScopeKind as AccessScopeKind
from nora.domain.models import NormalizedMessage

log = logging.getLogger("nora.conversation.portal_message")

_SELF_SCOPE = Scope(kind=ScopeKind.SELF)
_SOURCE = "intake.messages"

Answer = OperationAnswer[PortalMessageRecord]


def _now_utc() -> datetime:
    return datetime.now(UTC)


def _parse_uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw)
    except ValueError:
        return None


class PortalMessages:
    """Record a person's message once per operation id, with the turn it is owed, and read it
    back. Nora stamps the room, the sender and the time; the request says only the text."""

    def __init__(
        self,
        *,
        lines: PortalLines,
        access: DirectAccess,
        primary_unit: Callable[[], str | None],
        answered: bool,
        clock: Callable[[], datetime] = _now_utc,
    ) -> None:
        self._lines = lines
        self._access = access
        self._primary_unit = primary_unit
        # Whether a runner answers portal turns: nothing is accepted that nobody would answer.
        self._answered = answered
        self._clock = clock

    def _answer(self, outcome: OperationOutcome, observed_at: datetime,
                record: PortalMessageRecord | None = None) -> Answer:
        failed = outcome in (OperationOutcome.UNAVAILABLE, OperationOutcome.UNCERTAIN)
        return OperationAnswer(
            outcome=outcome, payload=record, observed_at=observed_at, source=_SOURCE,
            scope=_SELF_SCOPE, failed_sources=(_SOURCE,) if failed else (), complete=not failed,
        )

    def _repeat(self, line: PortalLine, operation_id: UUID, text: str,
                observed_at: datetime) -> Answer:
        """The same text is the same record; another text on the id changes nothing."""
        if line.body != text:
            return self._answer(OperationOutcome.REJECTED, observed_at)
        return self._answer(OperationOutcome.COMPLETE, observed_at, PortalMessageRecord(
            id=operation_id, message_id=str(line.message_id), recorded_at=line.recorded_at))

    async def _owners(self, actor: str) -> frozenset[str]:
        return frozenset({actor, *await self._access.former_persons(actor)})

    async def _admitted(self, actor: str) -> tuple[OperationOutcome | None, str]:
        """`direct` on the primary unit: `None` and the unit when allowed, else the outcome."""
        unit = self._primary_unit()
        if not self._answered or unit is None:
            return OperationOutcome.UNAVAILABLE, ""
        result = await self._access.check(
            scope=AccessScope(AccessScopeKind.UNIT, unit), person_id=actor, permit="direct",
        )
        if result.verdict is Verdict.DENIED:
            return OperationOutcome.DENIED, unit
        if result.verdict is not Verdict.ALLOWED:
            return OperationOutcome.UNAVAILABLE, unit
        return None, unit

    async def take(self, *, actor: str, operation_id: UUID, text: str) -> Answer:
        """Record `text` as `actor`'s line in their portal room, with its owed turn."""
        observed_at = self._clock()
        try:
            owners = await self._owners(actor)
            if (line := await self._lines.find(owners, operation_id)) is not None:
                return self._repeat(line, operation_id, text, observed_at)
            refused, unit = await self._admitted(actor)
            if refused is not None:
                return self._answer(refused, observed_at)
        except Exception as exc:  # noqa: BLE001 — fail closed; never log the person or the text
            log.error("portal message refused: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNAVAILABLE, observed_at)
        message = NormalizedMessage(
            platform=PORTAL, conversation_id=actor, conversation_type="dm", sender_id=actor,
            sender_name=None, timestamp=int(observed_at.timestamp() * 1000), body=text, raw={},
            message_id=str(operation_id), admitted_unit=unit,
        )
        try:
            row_id = await self._lines.record(message, person_id=actor)
        except Exception as exc:  # noqa: BLE001 — a race on the id, or a write that failed
            log.warning("portal message write failed: error=%s", type(exc).__name__)
            return await self._after_failed_write(owners, operation_id, text, observed_at)
        return self._answer(OperationOutcome.COMPLETE, observed_at, PortalMessageRecord(
            id=operation_id, message_id=str(row_id),
            recorded_at=datetime.fromtimestamp(message.timestamp / 1000, tz=UTC)))

    async def _after_failed_write(
        self, owners: frozenset[str], operation_id: UUID, text: str, observed_at: datetime,
    ) -> Answer:
        """Read again: a line found is the one a concurrent send wrote, or this one committed."""
        try:
            line = await self._lines.find(owners, operation_id)
        except Exception as exc:  # noqa: BLE001 — whether it committed is unknown
            log.error("portal message read-back failed: error=%s", type(exc).__name__)
            return self._answer(OperationOutcome.UNCERTAIN, observed_at)
        if line is None:
            return self._answer(OperationOutcome.UNAVAILABLE, observed_at)
        return self._repeat(line, operation_id, text, observed_at)

    async def get(self, actor: str, *, operation_id: str) -> Read[PortalMessageRecord]:
        """Read back one of `actor`'s own messages, also one a former id of theirs sent; asks
        no access, since an identity once used stays used."""
        observed_at = self._clock()
        parsed = _parse_uuid(operation_id)
        try:
            line = None if parsed is None else await self._lines.find(
                await self._owners(actor), parsed)
        except Exception as exc:  # noqa: BLE001 — fail closed as unavailable
            log.error("portal message read failed: error=%s", type(exc).__name__)
            return Read(
                outcome=ReadOutcome.UNAVAILABLE, payload=None, observed_at=observed_at,
                source=_SOURCE, scope=_SELF_SCOPE, failed_sources=(_SOURCE,), complete=False,
            )
        if line is None or parsed is None:
            return Read(outcome=ReadOutcome.NOTHING_FOUND, payload=None, observed_at=observed_at,
                        source=_SOURCE, scope=_SELF_SCOPE)
        return Read(
            outcome=ReadOutcome.OK, observed_at=observed_at, source=_SOURCE, scope=_SELF_SCOPE,
            payload=PortalMessageRecord(id=parsed, message_id=str(line.message_id),
                                        recorded_at=line.recorded_at),
        )
