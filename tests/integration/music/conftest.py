"""A group's music over a real database: the door's music routes, a fetching, and doubles for the
track source and the sound maker, with who is in which unit kept in a dict a test changes."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import pytest
from aiohttp import web

from nora.domain.api import Caller, CallerKind
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_registration import serve_every_unit
from nora.music.adapters.api import music_blob_route, music_operations_route, music_routes
from nora.music.adapters.store import SqlMusicStore
from nora.music.app.fetching import Fetching
from nora.music.app.operations import MusicOperations
from nora.music.app.reads import MusicReads
from nora.music.domain.model import BANDS, FoundTrack
from nora.music.domain.ports import Made, NotMade
from nora.testing import FakeBlobStore

UNIT = "family"


def track(n: int, seconds: int = 200) -> FoundTrack:
    return FoundTrack(locator=f"https://www.youtube.com/watch?v=song{n:07d}",
                      title=f"Song {n}", by="The Low Tide", seconds=seconds)


@dataclass
class Source:
    """Answers each search with the tracks set for it, and like any song with `like`."""

    found: list[FoundTrack] = field(default_factory=lambda: [track(n) for n in range(1, 6)])
    like_these: list[FoundTrack] = field(default_factory=list)
    asked: int = 0
    pictures: dict[str, bytes] = field(default_factory=dict)
    pictured: list[str] = field(default_factory=list)

    async def find(self, words: str, limit: int) -> Sequence[FoundTrack]:
        self.asked += 1
        return self.found[:limit]

    async def like(self, locator: str) -> Sequence[FoundTrack]:
        self.asked += 1
        return self.like_these

    async def picture(self, locator: str) -> bytes | None:
        self.pictured.append(locator)
        return self.pictures.get(locator)


@dataclass
class Maker:
    """Makes a small sound per address; `never` names addresses that can never be had, `late` those
    that do not come for now, and while `away` the source gives none."""

    never: set[str] = field(default_factory=set)
    late: set[str] = field(default_factory=set)
    away: bool = False
    made: list[str] = field(default_factory=list)

    async def make(self, locator: str) -> Made | NotMade:
        self.made.append(locator)
        if locator in self.never:
            return NotMade(never=True)
        if self.away or locator in self.late:
            return NotMade(never=False)
        return Made(data=b"sound of " + locator.encode(), levels=bytes(len(BANDS) * 3),
                    sounds_from=0.5, sounds_to=190.0)


async def _names(ids: frozenset[str]) -> dict[str, str]:
    return {person: person.title() for person in ids}


def _identify(authorization: str | None) -> Caller | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    return Caller(kind=CallerKind.PERSON, person_id=authorization.removeprefix("Bearer "))


@dataclass
class World:
    url: str
    members: dict[str, set[str]]
    source: Source
    maker: Maker
    blobs: FakeBlobStore
    engines: list[Any] = field(default_factory=list)

    async def member_units(self, person: str) -> tuple[str, ...]:
        return tuple(sorted(self.members.get(person, set())))

    async def opens(self, person: str, unit: str) -> bool:
        return unit in self.members.get(person, set())

    def store(self) -> SqlMusicStore:
        engine = serve_every_unit(create_sql_engine(self.url))
        self.engines.append(engine)
        return SqlMusicStore(engine)

    def door(self, store: SqlMusicStore | None = None) -> web.Application:
        from nora.web.v1 import build_door

        store = store or self.store()
        reads = MusicReads(store=store, opens=self.opens, names=_names,
                           source=self.source, blobs=self.blobs)
        lists, songs = music_routes(reads)
        operations = MusicOperations(store=store, member_units=self.member_units)
        return build_door(
            routes=(lists, songs), identify=_identify, record=lambda *_a: None,
            trace_id=lambda: None, operations=(music_operations_route(operations, _names),),
            blobs=(music_blob_route(reads),),
        )

    def fetching(self, owner: str | None = None) -> Fetching:
        return Fetching(store=self.store(), maker=self.maker, source=self.source,
                        blobs=self.blobs, owner=owner)


@pytest.fixture
async def world(clean_pg_url: str) -> AsyncIterator[World]:
    made = World(url=clean_pg_url, members={"mei": {UNIT}, "theo": {UNIT}, "ravi": {"other"}},
                 source=Source(), maker=Maker(), blobs=FakeBlobStore())
    yield made
    for engine in made.engines:
        await engine.dispose()


def as_(person: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {person}"}


def op(kind: str, unit: str = UNIT, **fields: Any) -> dict[str, Any]:
    return {"id": str(uuid4()), "kind": kind, "unit": unit, **fields}
