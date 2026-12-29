"""The admission use case's storage contract."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from nora.domain.doctrine_check import CheckSubject, CheckVerdict, LawRule, Tension
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import CreateClaim, PassContext, RowFacts, Thing
from nora.memory.domain.conditions import ItemMatch
from nora.memory.domain.lesson_admission import LessonInventory
from nora.memory.domain.skill_admission import DeedRecord, SkillInventory

if TYPE_CHECKING:
    from nora.memory.domain.write_engine import GraphWriteEngine


class AdmissionWriteRefusedError(Exception):
    def __init__(self, refusal: Refusal) -> None:
        self.refusal = refusal


class AdmissionUnavailableError(Exception):
    def __init__(self, *, commit_uncertain: bool) -> None:
        self.commit_uncertain = commit_uncertain


@dataclass(frozen=True, slots=True)
class Stored:
    id: str
    base: str | None = None
    other_deliveries: tuple[str, ...] = ()
    #: Of a revised claim: the names it lacks, and the attribute and value that its writer did not
    #: say again.
    unsaid: tuple[str, ...] = ()
    kept: tuple[str, str] | None = None
    #: Of a claim: who owes or is owed, where whoever its writer named is nobody known here.
    unknown_people: tuple[str, ...] = ()
    #: The trigger an intention now runs by, which may not be the one its writer gave.
    trigger: object = field(default=None, compare=False)
    #: Of a talk, picture or post: the things it is joined to now, by name and id, and those of
    #: them that something else was about before.
    things: tuple[tuple[str, str], ...] = ()
    known: tuple[str, ...] = ()

    @property
    def rows(self) -> tuple[str, ...]:
        return (self.id, *self.other_deliveries, *(id_ for _, id_ in self.things))


@dataclass(frozen=True, slots=True)
class Unavailable:
    id: str
    commit_uncertain: bool


@dataclass(frozen=True, slots=True)
class GradeCheck:
    """What became of one proposed grade by the end of the call that proposed it."""

    problem: Refusal | Unavailable | None = None  # None: admission would store it.
    replaced: bool = False  # A later grade in the call was kept in its place.
    dropped: bool = False  # A problem in the call dropped the row's grade, and none is kept now.


@dataclass(frozen=True, slots=True)
class AdmissionResult:
    outcomes: tuple[Stored | Refusal | Unavailable, ...]
    revisions: tuple[Stored, ...]
    retirements: tuple[Stored, ...]


class RoomSlots(Protocol):
    def resolve(self, room: str, unit: str) -> str | None: ...

    async def held(self, room: str) -> bool:
        """Whether any process holds the room; `AdmissionUnavailableError` when unreadable."""
        ...


class LessonChecker(Protocol):
    @property
    def model(self) -> str: ...
    def rules(self) -> tuple[LawRule, ...]: ...
    async def judge(
        self, lesson: str, *, subject: CheckSubject = "lesson",
    ) -> tuple[CheckVerdict, tuple[LawRule, ...]]: ...


class TensionWriter(Protocol):
    async def record(self, tension: Tension) -> str: ...


@dataclass(frozen=True, slots=True)
class NewMatter:
    """What tells whether a matter that is to be written is held already."""

    sort: str
    name: str
    says: str
    valid_to: datetime | None


@dataclass(frozen=True, slots=True)
class HeldThing:
    """An entity that goes by a name, and whether a given talk is joined to it already."""

    row: RowFacts
    linked: bool


class AdmissionStore(Protocol):
    @property
    def writes(self) -> GraphWriteEngine:
        """Where what is admitted is written."""
        ...

    async def lesson_inventory(self, unit: str) -> LessonInventory: ...

    async def skill_inventory(self, unit: str) -> SkillInventory: ...

    async def skill_deeds(
        self, unit: str, ids: tuple[str, ...], at: datetime | None,
    ) -> Mapping[str, DeedRecord]: ...

    async def read(self, unit: str, ids: frozenset[str]) -> Mapping[str, RowFacts]: ...

    async def recorded(self, unit: str, intention: str, condition: ItemMatch) -> bool: ...

    async def matters_like(
        self, unit: str, at: datetime | None, matter: NewMatter,
    ) -> Mapping[str, RowFacts]:
        """The open matters of a unit that may be the same as a new one, the likeliest first, as of
        `at` or now."""
        ...

    async def talk_of(self, unit: str, message: str) -> str | None:
        """The talk that holds a message now."""
        ...

    async def things_called(
        self, unit: str, thing: Thing, source: str,
    ) -> tuple[HeldThing, ...]:
        """Every entity of the unit that goes by the name or an alias of `thing`, whoever may know
        of it: first by its name, the oldest first. `source` is what is to be joined."""
        ...

    async def waits_on_offer(self, unit: str, intention: str) -> bool: ...

    async def confirmed(
        self, context: PassContext, graph_id: str, witness: str | None,
    ) -> bool: ...

    async def check_grade(self, unit: str, proposal: CreateClaim) -> None: ...
