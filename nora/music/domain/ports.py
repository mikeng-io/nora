"""What a group's music needs from outside: its store, the track source, a maker of sounds, the
blob store, and who is in which unit."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from nora.music.domain.model import (
    FoundTrack,
    Held,
    OperationRecord,
    ReportMark,
    Sound,
    StoredSong,
    Work,
)

#: The units a person is a member of now, asked in one question.
MemberUnits = Callable[[str], Awaitable[tuple[str, ...]]]
#: Whether a person may know what is one unit's own; it raises where nobody can tell.
OpensUnit = Callable[[str, str], Awaitable[bool]]
#: The names people go by, for those of these ids that have one.
PersonNames = Callable[[frozenset[str]], Awaitable[dict[str, str]]]


class MusicCommitUncertainError(Exception):
    """A change was sent to the database and its commit was not confirmed."""


class ListChange(Protocol):
    """One unit's list, held alone until the change ends: nobody else changes it meanwhile."""

    held: Held

    async def recorded(self, actor: str, operation_id: str) -> OperationRecord | None:
        """This actor's record of this identity, a report included."""
        ...

    async def song(self, song_id: str) -> StoredSong | None:
        """A song Nora found for this unit."""
        ...

    async def remember(self, track: FoundTrack) -> StoredSong:
        """The song for this track, found for this unit now if it was not before."""
        ...

    async def unplayable(self, song_id: str) -> None:
        """Marks a song as one that can never be fetched."""
        ...

    async def failed(self, song_id: str) -> None:
        """Marks when the list went on without a song whose sound did not come."""
        ...

    async def write(
        self, after: Held, record: OperationRecord | None, *, heard: bool = True,
    ) -> None:
        """Stores `after`, records `record`, and sets going what the change implies, with its
        notices, all in this change. A song gone past was played, unless it was not `heard`."""
        ...

    async def record(self, record: OperationRecord) -> None:
        """Records an operation that changed nothing."""
        ...

    async def report(self, after: Held, mark: ReportMark, *, heard_again: bool) -> None:
        """Moves only the position and keeps `mark` in place of the report before it."""
        ...


class MusicStore(Protocol):
    """Where a group's music, its songs, their sounds and the work on them are kept."""

    def change(self, unit: str) -> AbstractAsyncContextManager[ListChange]:
        """Holds the unit's list, made empty if it has none, until the change ends."""
        ...

    async def held(self, unit: str) -> Held | None:
        """The unit's list as it stands, without waiting for a change."""
        ...

    async def operation(self, actor: str, operation_id: str) -> OperationRecord | None:
        """This actor's record of this identity, a report included."""
        ...

    async def song(self, song_id: str) -> StoredSong | None:
        """A song Nora found, of whichever unit."""
        ...

    async def history(
        self, unit: str, *, after: tuple[datetime, str] | None, limit: int,
    ) -> tuple[StoredSong, ...]:
        """What the unit played, newest first, after a place in that order."""
        ...

    async def remember(self, unit: str, tracks: Sequence[FoundTrack]) -> tuple[StoredSong, ...]:
        """The songs for these tracks, found for this unit now if they were not before."""
        ...

    async def sound(self, song_id: str) -> Sound | None:
        """A song's sound, once it was fetched."""
        ...

    async def lately_played(self, unit: str, limit: int) -> tuple[str, ...]:
        """The track addresses the unit played last, so a pick is not one of them."""
        ...

    async def claim(self, owner: str, lease_seconds: float) -> Work | None:
        """Takes one piece of work that is due and nobody holds, or whose claim expired."""
        ...

    async def finish(self, work: Work) -> None:
        """Ends a piece of work this owner still holds."""
        ...

    async def later(self, work: Work, delay_seconds: float) -> None:
        """Gives a piece of work back, to be tried again after `delay_seconds`."""
        ...

    async def keep_sound(self, work: Work, sound: Sound) -> bool:
        """Records a song's sound and ends its work; False when the claim was lost."""
        ...

    async def look_ahead(self, unit: str, songs: Sequence[str]) -> None:
        """Asks for the sounds of songs further down the list, those not asked for yet."""
        ...

    async def made_since(self, moment: datetime) -> bool:
        """Whether any song's sound was made since then: the source answers."""
        ...

    async def key_in_use(self, key: str) -> bool:
        """Whether anything of Nora's, a song or not, still needs the bytes under this key."""
        ...


@dataclass(frozen=True, slots=True)
class Made:
    """A song's sound, made playable everywhere, its loudness and where it is first and last
    heard."""

    data: bytes
    levels: bytes
    sounds_from: float
    sounds_to: float


@dataclass(frozen=True, slots=True)
class NotMade:
    """Why a sound could not be made: `never` when asking again cannot help."""

    never: bool


class SoundMaker(Protocol):
    """Fetches a song from its source and makes the sound and loudness the page plays."""

    async def make(self, locator: str) -> Made | NotMade: ...


class SongSource(Protocol):
    """The track source as music asks it: songs for words or a link, songs like one, and
    a song's picture."""

    async def find(self, words: str, limit: int) -> Sequence[FoundTrack]: ...

    async def like(self, locator: str) -> Sequence[FoundTrack]: ...

    async def picture(self, locator: str) -> bytes | None:
        """The source's small JPEG of a song; None when it gives none now."""
        ...


class SoundBlobs(Protocol):
    """The blob store's part the fetching uses."""

    async def put(self, *, data: bytes) -> str: ...

    async def delete(
        self, *, key: str, idle_seconds: float,
    ) -> Literal["deleted", "absent", "kept"]: ...
