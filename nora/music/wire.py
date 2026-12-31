"""Builds a group's music from the shared dependencies: its routes for the public door, and the
fetching the running app does."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from nora.agent.own_pages import OwnClearances
from nora.domain.blobs import CheckedBlobs
from nora.domain.changes import ChangeAudience
from nora.infra.blocking import RunBlocking
from nora.infra.music.ytdlp_source import YtDlpSource
from nora.memory import EffectRecorder
from nora.music.adapters.chat import GroupMusicInChat
from nora.music.adapters.sound import SourceSounds
from nora.music.adapters.store import SqlMusicStore
from nora.music.app.audience import MusicChangeAudience
from nora.music.app.fetching import Fetching
from nora.music.app.operations import MusicOperations
from nora.music.app.reads import MusicReads
from nora.music.domain.ports import MemberUnits, PersonNames, SoundBlobs

#: How long the fetching waits when there was nothing to do.
FETCH_INTERVAL_SECONDS = 2.0


@dataclass(frozen=True)
class DoorMusic:
    """What the public door's music routes are built over: its reads, its operations, the
    names people go by, and who is told of a change."""

    reads: MusicReads
    operations: MusicOperations
    names: PersonNames
    audience: ChangeAudience


def person_names(person: Callable[[str], Awaitable[Any]]) -> PersonNames:
    """The names people go by, from the directory's `person` read."""

    async def _names(ids: frozenset[str]) -> dict[str, str]:
        names: dict[str, str] = {}
        for person_id in ids:
            found = await person(person_id)
            if found is not None and found.display_name:
                names[person_id] = found.display_name
        return names

    return _names


def door(
    engine: Any, *, member_units: MemberUnits, clearances: OwnClearances, names: PersonNames,
    blobs: CheckedBlobs | None, session: aiohttp.ClientSession, run: RunBlocking,
) -> DoorMusic:
    """The music the door serves, over `engine`; searching asks the track source, in the threads
    `run` has for it, and nothing the door does fetches a sound."""
    async def _opens(person: str, unit: str) -> bool:
        return any(held.unit for held in (await clearances(person, unit)).values())

    async def _units(person: str) -> tuple[str, ...]:
        return tuple(unit for unit, held in (await clearances(person)).items() if held.unit)

    store = SqlMusicStore(engine)
    reads = MusicReads(store=store, opens=_opens, names=names,
                       source=SourceSounds(YtDlpSource(run=run), session), blobs=blobs)
    return DoorMusic(reads=reads,
                     operations=MusicOperations(store=store, member_units=member_units),
                     names=names, audience=MusicChangeAudience(_units))


def chat(
    engine: Any, *, member_units: MemberUnits,
    canonical_person: Callable[[str], Awaitable[str | None]], effects: EffectRecorder,
) -> GroupMusicInChat:
    """A group's music as people ask Nora for it in a chat."""
    store = SqlMusicStore(engine)

    async def _member(person: str, unit: str) -> bool:
        return unit in await member_units(person)

    async def _no_names(_ids: frozenset[str]) -> dict[str, str]:
        return {}

    return GroupMusicInChat(
        reads=MusicReads(store=store, opens=_member, names=_no_names,
                         source=SourceSounds(YtDlpSource())),
        operations=MusicOperations(store=store, member_units=member_units),
        member_units=member_units, canonical_person=canonical_person, effects=effects)


@dataclass(frozen=True)
class FetchingLoop:
    """The running app's loop over `Fetching.once`, with the HTTP session it owns."""

    engine: Any
    blobs: SoundBlobs | None

    async def run(self) -> None:
        """Fetches until cancelled; the session closes with it."""
        async with aiohttp.ClientSession() as session:
            sounds = SourceSounds(YtDlpSource(aac_first=True), session)
            fetching = Fetching(store=SqlMusicStore(self.engine), maker=sounds, source=sounds,
                                blobs=self.blobs)
            await fetching.run(interval_seconds=FETCH_INTERVAL_SECONDS)


def fetching(engine: Any, *, blobs: SoundBlobs | None) -> FetchingLoop:
    """The fetching the running app does for every unit's music."""
    return FetchingLoop(engine=engine, blobs=blobs)
