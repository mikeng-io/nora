"""In-memory `MemoryOperations` fake: claim states, revisions, records and one lock per store."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from nora.memory import (
    ACTIONABLE_CLAIM_STATES,
    FORGETTABLE_CLAIM_STATES,
    MemoryCommitUncertainError,
    MemoryOperationIn,
    MemoryOperationRecord,
    MemoryOperationWrite,
)


@dataclass
class FakeClaim:
    """One claim the fake holds: who it is about, its state and the id it replaces."""

    identities: tuple[str, ...]
    state: str = "live"
    replaces: str | None = None


@dataclass
class FakeMemoryOperations:
    """Match `SqlMemoryIntake`'s operation path; `effects` lists each applied (kind, unit, id)."""

    claims: dict[tuple[str, str], FakeClaim] = field(default_factory=dict)
    records: dict[tuple[str, UUID], MemoryOperationRecord] = field(default_factory=dict)
    effects: list[tuple[str, str, str]] = field(default_factory=list)
    lose_commit: bool = False
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def _store(self, op: MemoryOperationIn) -> MemoryOperationWrite:
        held = self.records.get((op.actor, op.id))
        if held is not None:
            if held.digest == op.digest:
                return MemoryOperationWrite("repeat", held)
            return MemoryOperationWrite("conflict")
        record = MemoryOperationRecord(
            actor=op.actor, id=op.id, kind=op.kind, unit=op.unit, subject=op.subject,
            digest=op.digest, outcome=op.outcome, reason=op.reason, current=op.current,
            recorded_at=datetime.now(UTC),
        )
        self.records[(op.actor, op.id)] = record
        return MemoryOperationWrite("written", record)

    async def operation(
        self, *, actor: str, operation_id: UUID,
    ) -> MemoryOperationRecord | None:
        return self.records.get((actor, operation_id))

    async def record_rejection(self, record: MemoryOperationIn) -> MemoryOperationWrite:
        async with self._lock:
            return self._store(record)

    async def current_claim(self, *, unit: str, claim_id: str) -> str | None:
        claim, current = self.claims.get((unit, claim_id)), claim_id
        while claim is not None and claim.state == "superseded":
            successor = next((
                key[1] for key, held in self.claims.items()
                if key[0] == unit and held.replaces == current
            ), None)
            if successor is None:
                break
            claim, current = self.claims[(unit, successor)], successor
        if claim is None or claim.state == "superseded" or current == claim_id:
            return None
        return current

    async def apply(self, record: MemoryOperationIn, *, at: datetime) -> MemoryOperationWrite:
        async with self._lock:
            held = self.records.get((record.actor, record.id))
            if held is not None:
                return self._store(record)
            claim = self.claims.get((record.unit, record.subject))
            states = (
                FORGETTABLE_CLAIM_STATES if record.kind == "forget" else ACTIONABLE_CLAIM_STATES
            )
            forgotten = ("forget", record.unit, record.subject) in self.effects
            if claim is None or claim.state not in states or (
                claim.state == "hidden" and forgotten
            ):
                return MemoryOperationWrite("gone")
            if record.kind == "forget" and record.actor in claim.identities:
                claim.state = "hidden"
            elif record.kind == "dispute":
                claim.state = "hidden" if record.actor in claim.identities else "awaiting_weighing"
            self.effects.append((record.kind, record.unit, record.subject))
            written = self._store(record)
            if self.lose_commit:
                raise MemoryCommitUncertainError("fake commit answer lost")
            return written
