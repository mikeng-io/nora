"""A person's two direct rooms with Nora as the transcript read sees them: the lines whose address
they held when each was written, on Nora's own surface or across every account of theirs."""

from __future__ import annotations

from typing import Literal, Protocol

from nora.domain.managed import CheckResult
from nora.domain.management import Scope
from nora.domain.transcript_history import RecordHit

#: A person's two direct rooms: on Nora's own surface, and across their accounts.
DirectRoomName = Literal["portal", "accounts"]


class DirectAccess(Protocol):
    """The access question the read asks, and the person's earlier ids (`IdentityAccess`)."""

    async def check(self, *, scope: Scope, person_id: str, permit: str) -> CheckResult: ...

    async def former_persons(self, person_id: str) -> tuple[str, ...]: ...


class TranscriptRows(Protocol):
    """The direct-line reads by owner (`SqlTranscriptHistory`)."""

    async def direct_rows(
        self, owners: frozenset[str], *, portal: bool, end_ms: int, as_of_ms: int, limit: int,
    ) -> tuple[tuple[RecordHit, ...], bool, bool]: ...

    async def direct_lines(
        self, owners: frozenset[str], ids: frozenset[int], *, as_of_ms: int,
    ) -> tuple[RecordHit, ...]: ...
