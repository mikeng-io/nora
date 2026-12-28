"""A person's two direct rooms with Nora as the transcript read sees them: the lines whose address
they held when each was written, on Nora's own surface or across every account of theirs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from nora.domain.managed import CheckResult
from nora.domain.management import Scope
from nora.domain.transcript_history import RecordHit
from nora.domain.turn_step import TurnStep

#: A person's two direct rooms: on Nora's own surface, and across their accounts.
DirectRoomName = Literal["portal", "accounts"]

#: Where the answer a person's portal line is owed stands (docs/design/web/chat.md «While she
#: works»); `unknown` when that cannot be read.
AnswerState = Literal["waiting", "working", "answered", "ended", "unknown"]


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
        portal: bool | None = True,
    ) -> tuple[RecordHit, ...]: ...

    async def direct_line(
        self, owners: frozenset[str], digest: str, *, as_of_ms: int,
    ) -> RecordHit | None: ...

    async def turn_lines(
        self, owners: frozenset[str], turns: frozenset[int], *, since_ms: int,
    ) -> tuple[RecordHit, ...]: ...


@dataclass(frozen=True)
class OwedTurn:
    """The newest turn a person's portal line is owed: its id, which names her lines, whether
    it runs under a live lease, whether it has ended, and the step this run of it is at."""

    id: int
    working: bool
    ended: bool
    step: TurnStep | None = None
    #: It waits because she has no model, and she has none now.
    lacks_model: bool = False


@dataclass(frozen=True)
class ShownAnswer:
    """Where the answer a line is owed stands, while she works on it her step, if any, and while
    it waits what has to be there first, if that is known."""

    state: AnswerState
    step: TurnStep | None = None
    waits_for: Literal["model"] | None = None


class OwedTurns(Protocol):
    """The turns the portal lines are owed (`SqlOwedTurns`)."""

    async def newest(
        self, owners: frozenset[str], line_ids: frozenset[int],
    ) -> Mapping[int, OwedTurn]:
        """By line id, the newest turn a line among `line_ids` is owed in a portal room of one
        of `owners`; a line with none is absent."""
        ...
