"""A person's direct line with Nora as the transcript read sees it: the lines whose address they
held when each was written, across every account of theirs."""

from __future__ import annotations

from typing import Protocol

from nora.domain.managed import CheckResult
from nora.domain.management import Scope
from nora.domain.transcript_history import RecordHit


class DirectAccess(Protocol):
    """The access question the read asks, and the person's earlier ids (`IdentityAccess`)."""

    async def check(self, *, scope: Scope, person_id: str, permit: str) -> CheckResult: ...

    async def former_persons(self, person_id: str) -> tuple[str, ...]: ...


class TranscriptRows(Protocol):
    """The direct-line read by owner (`SqlTranscriptHistory.direct_rows`)."""

    async def direct_rows(
        self, owners: frozenset[str], *, end_ms: int, as_of_ms: int, limit: int,
    ) -> tuple[tuple[RecordHit, ...], bool, bool]: ...
