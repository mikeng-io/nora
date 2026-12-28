"""What naming and learning read and write: the held social pictures of a unit, the faces a look
found in one item, and the ports that supply them. No face outlives the look that found it."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from nora.media.domain.face_references import FaceReference, LearnedFace
from nora.media.domain.faces import (
    Confirmation,
    Face,
    Learning,
    MatcherSettings,
    Refusal,
)

#: What looking at one item came to, whoever was in it. "Somebody unknown" is `found` with no
#: sighting in the unit that reads it.
LookResult = Literal["found", "nothing_found", "unavailable"]

#: How a person stands in a unit: said yes, so may be learned, compared and named; is off, for a no
#: and for no answer alike; has left it; or cannot be read, which decides nothing.
Standing = Literal["nameable", "off", "left", "unreadable"]


@dataclass(frozen=True, slots=True)
class HeldMedium:
    sha256: str
    media_type: str

    @property
    def kind(self) -> str:
        return self.media_type.partition("/")[0].lower()


@dataclass(frozen=True, slots=True)
class HeldItem:
    """One social item with its media, and its graph id in each unit that holds a copy."""

    network: str
    item_id: str
    poster: str
    taken_at: datetime
    media: tuple[HeldMedium, ...]
    copies: Mapping[str, str]

    @property
    def occasion(self) -> str:
        return f"{self.network}:{self.item_id}"


@dataclass(frozen=True, slots=True)
class PersonStanding:
    """A person's ids, canonical first, how they stand in one unit, and the pictures and videos
    that they said do not show them."""

    ids: tuple[str, ...]
    standing: Standing
    refused: frozenset[str] = frozenset()


class HeldItems(Protocol):
    """The social items units hold, without any removed at its source, forgotten or opted out."""

    async def item(self, network: str, item_id: str) -> HeldItem | None:
        """The item, or None when no unit holds it. Raises when its poster cannot be asked."""
        ...

    async def posters(self, unit: str) -> frozenset[str]:
        """Whose posts the unit holds."""
        ...

    async def pictures(
        self, unit: str, posters: Collection[str], *, limit: int,
    ) -> tuple[HeldItem, ...]:
        """The unit's items by `posters` with a held picture, newest first and shared evenly
        between them, videos left out, at most `limit` pictures. Raises when one of them cannot
        be asked whether they may be read: what is learned rests on all of them."""
        ...

    async def waiting(self, unit: str, known: str, *, limit: int) -> tuple[HeldItem, ...]:
        """The unit's items whose bytes are still held and that were not compared with `known`:
        first those never compared, the newest first, then the longest ago."""
        ...

    async def count_waiting(self, unit: str, known: str) -> int:
        """How many `waiting` would give without a limit."""
        ...

    async def weighed(self, unit: str, graph_id: str, known: str | None) -> None:
        """Keep that the unit's copy of an item was compared with `known` just now; None when it
        shows no face, so it never waits again, and "" when that was not finished."""
        ...

    async def unlooked(
        self, units: Collection[str], *, limit: int, without: Collection[str],
    ) -> tuple[HeldItem, ...]:
        """The newest items one of `units` holds whose last look was unavailable and whose bytes
        are still held, except the occasions `without`."""
        ...

    async def record_look(self, item: HeldItem, result: LookResult) -> None:
        """Keep a later look with the item's settled perception."""
        ...

    async def new_since(self, unit: str, since: datetime | None) -> int:
        """How many of the unit's items were recorded after `since`."""
        ...

    async def units(self) -> tuple[str, ...]: ...

    async def current_units(self) -> tuple[str, ...]: ...

    async def withdrawn(self, unit: str, occasions: Collection[str]) -> frozenset[str]:
        """Which of `occasions` the unit may no longer read: removed at the source, forgotten, or
        by someone who opted out. One that only expired is not among them."""
        ...


class References(Protocol):
    """The references a unit holds and who may be matched or learned there."""

    async def held(self, unit: str) -> tuple[FaceReference, ...]: ...

    async def standings(
        self, unit: str, person_ids: Collection[str],
    ) -> Mapping[str, PersonStanding]: ...

    async def replace(self, unit: str, person_id: str, faces: Sequence[LearnedFace]) -> int: ...

    async def delete_person(self, person_id: str, *, unit: str | None = None) -> None: ...

    async def discard(self, unit: str, references: Collection[FaceReference]) -> None:
        """Delete these of the unit's references, and hide the sightings that rest on them."""
        ...


class FrameSampler(Protocol):
    async def sample(self, video: bytes) -> tuple[bytes, ...] | None:
        """Frames spread across a whole video, or None when they could not all be cut."""
        ...


class Learner(Protocol):
    """`learn()` away from the event loop. Raises when it does not finish."""

    async def __call__(
        self, faces: Sequence[Face], settings: MatcherSettings, *,
        confirmed: Collection[Confirmation], refused: Collection[Refusal],
    ) -> Learning: ...


class RunLock(Protocol):
    """Lets one process learn at a time."""

    def __call__(self) -> Any:
        """An async context manager giving whether this process got the turn."""
        ...
