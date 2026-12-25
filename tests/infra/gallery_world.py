"""The gallery over the recognition world: its routes on the public door, read by members whose
managed access the test sets, with every picture generated."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import MappingProxyType
from typing import Any, TypeVar
from uuid import uuid4

import sqlalchemy as sa
from PIL import Image

from nora.agent.lineage import LineagePolicy
from nora.app.api import build_public_door, public_operations
from nora.domain.authentication import PersonSession
from nora.domain.faces import FoundFace
from nora.domain.managed import ManagedPerson, PersonLifecycle
from nora.domain.sightings import Sighting
from nora.infra.sql.cognitive_graph_schema import CLAIM, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import MESSAGES
from nora.infra.sql.schema_gallery import CLEAN_FILM, SMALL_COPY
from nora.media import gallery_routes, media_blob_route
from nora.media import wire as media_wire
from nora.media.adapters.small_copy_maker import CleanFilmProcess, SmallCopyProcess
from nora.media.adapters.small_copy_process import RefusedError, shrink
from nora.media.adapters.small_copy_store import SqlCleanFilms, SqlSmallCopies
from nora.media.app.small_copies import SmallCopies
from nora.media.domain.face_references import LearnedFace
from nora.media.domain.small_copies import LONG_SIDE, MOST_PIXELS, CannotBeMadeError, MadeCopy
from nora.memory import MemberPosts, wire
from nora.people import ViewerScopes
from nora.testing.faces import FakeFaceFinder
from nora.testing.session_authority import FakeSessionAuthority
from tests.infra.managed_member_access import managed_member_access
from tests.infra.recognition_world import FAMILY, FRIENDS, MEMBERS, World
from tests.unit.face_fixtures import axis

__all__ = ["FAMILY", "FRIENDS", "GalleryWorld", "gallery_world", "still"]

PEOPLE = ("ada", "bea", "cy", "dee", "eve")
CAPTION, READING = "Generated caption words", "a generated reading"


def still(
    width: int = 90, height: int = 60, *, colour: Any = "teal", kind: str = "JPEG", **saved: Any,
) -> bytes:
    """A generated picture; a new `colour` gives other bytes."""
    out = BytesIO()
    Image.new("RGB", (width, height), colour).save(out, format=kind, **saved)
    return out.getvalue()


def scopes(*units: str) -> ViewerScopes:
    """Access to the one room of each unit."""
    rooms = {("signal", f"room-{unit}"): unit for unit in units}
    return ViewerScopes(units=frozenset(units), rooms=frozenset(rooms),
                        room_units=MappingProxyType(rooms))


class SmallCopyHere(SmallCopyProcess):
    """Pictures shrunk by the same code in this process, which is quick; videos as in Nora."""

    async def make(self, data: bytes, *, video: bool) -> MadeCopy:
        if video:
            return await super().make(data, video=video)
        try:
            copy, small, size = shrink(data, long_side=LONG_SIDE, most_pixels=MOST_PIXELS)
        except RefusedError as refused:
            raise CannotBeMadeError(refused.size) from refused
        return MadeCopy(copy, *small, *size)


class _References:
    """The world's references as they are asked for, with the standings a test may set."""

    def __init__(self, world: GalleryWorld) -> None:
        self._world = world

    def __getattr__(self, name: str) -> Any:
        return self._world._standings if name == "standings" else getattr(
            self._world.world.references, name)


class GalleryWorld:
    def __init__(self, world: World) -> None:
        self.world = world
        self.engine, self.blobs = world.engine, world.blobs
        self.bindings, self.access = managed_member_access(world.persons)
        self.registry = self.access._registry
        for person in PEOPLE[:4]:
            self.bindings.people[person] = replace(
                self.bindings.people[person], display_name=f"Name of {person}")
        self.bindings.people["eve"] = ManagedPerson("eve", PersonLifecycle.ACTIVE)
        self.scopes = {person: scopes(*(u for u, people in MEMBERS.items() if person in people))
                       for person in PEOPLE}
        self.asked = 0
        #: Run at each question about access, given how many were asked before it.
        self.on_ask: Any = None
        self.recognition = True
        #: The connections beside the requests' own, as the public door opens one.
        self.writes: Any = None
        #: Who may see what was sent in a room; None where only posts are in the gallery.
        self.rooms: Any = None
        #: Who is in the pictures of group rooms; None while nobody is named in them.
        self.faces: Any = None
        self.client: Any = None
        self._posts = 0

    async def start(self, aiohttp_client: Any) -> None:
        for person in PEOPLE:
            await self.registry.ensure_identity(external_id=person, traits={"social": True})
        async with self.engine.begin() as conn:
            for unit in MEMBERS:  # A recorded line is what tells a shared room from a direct one.
                key, at = f"line:{unit}", self.world.now - timedelta(days=400)
                await conn.execute(sa.insert(REGISTRY).values(id=key, unit=unit, kind="item"))
                await conn.execute(sa.insert(MESSAGES).values(
                    graph_id=key, unit=unit, platform="signal", conversation_id=f"room-{unit}",
                    conversation_type="group", origin_room=f"signal:room-{unit}", sender_id=key,
                    ts=int(at.timestamp() * 1000), occurred_at=at, asserted_at=at, valid_from=at,
                    person_id="ada", identities=["ada"], body="hello", created_at=at.isoformat()))
        self.sessions = FakeSessionAuthority()
        now = datetime.now(UTC)
        for person in PEOPLE:
            self.sessions.mint(f"token-{person}", PersonSession(
                session_id=f"sess-{person}", external_id=person, authenticated_at=now,
                expires_at=now + timedelta(days=1), methods=("code",)))
        self.client = aiohttp_client
        await self.door()

    async def door(self) -> None:
        """(Re)open the door, as a deployment with recognition on or off builds it."""
        lineage = LineagePolicy.from_policy(self.world.policy, access=self.access)
        self.graph = wire.graph_query_engine(
            self.engine, self.access, lineage, viewer_access=self.ask)
        self.gallery = gallery = media_wire.gallery(
            self.engine, blobs=self.blobs, social_off=self.access.social_off_ids,
            screen=lambda text: "refused" if "unsayable" in text else None,
            names_person=wire.names_person, finder=self.world.finder,
            references=_References(self) if self.recognition else None,
            told=wire.told_sightings(
                self.engine, self.engine.get_execution_options()["item_registration"],
                self.world.policy, self.access),
            writes=self.writes, rooms=self.rooms, faces=self.faces,
            posts=MemberPosts(
                graph=self.graph, viewer_access=self.ask, bindings=self.bindings,
                screen=lambda text: None,
                standings=self._standings if self.recognition else None))
        self.routes = gallery_routes(gallery)
        self.http = await self.client(build_public_door(
            routes=self.routes, blobs=self.blob_routes(media_blob_route(gallery.reads)),
            operations=public_operations(gallery=gallery),
            metrics=self.world.metrics, bindings=self.bindings, sessions=self.sessions))

    def blob_routes(self, media: Any) -> tuple[Any, ...]:
        return (media,)

    async def _standings(self, unit: str, people: Any) -> Any:
        return await self.world.references.standings(unit, people)

    async def ask(self, viewer: str) -> Any:
        if self.on_ask is not None:
            await self.on_ask(self.asked)
        self.asked += 1
        return self.scopes[viewer]

    # -- what is held ---------------------------------------------------------------------

    async def post(
        self, item: str, poster: str = "ada", *media: bytes, ago: float = 1, kind: str = "post",
        shows: Iterable[str] = (), unit: str = FRIENDS,
    ) -> str:
        """A held post of generated pictures, in each unit of its poster, naming `shows` in
        `unit`; its first picture's hash."""
        self._posts += 1
        media = media or (still(colour=(self._posts * 9 % 256, 40, self._posts % 9 * 25)),)
        sha = await self.world.post(item, poster, *media, ago=timedelta(hours=ago), kind=kind)
        async with self.engine.begin() as conn:
            await conn.execute(sa.text(
                "UPDATE social_item SET caption = :caption WHERE item_id = :item"),
                {"caption": CAPTION, "item": item})
        for person in shows:
            await self.name(item, person, unit)
        return sha

    async def video(self, item: str, data: bytes, **post: Any) -> str:
        self.world.frames.frames[data] = ()
        return await self.post(item, "ada", data, **post)

    async def name(self, item: str, person: str, unit: str = FRIENDS) -> None:
        """Nora recognised `person` in the post, near a reference she holds of them."""
        picture = f"{PEOPLE.index(person) + 1:064x}"
        await self.learn(person, picture, unit=unit)
        assert await self.world.sightings.record(unit, [Sighting(
            await self.world.graph_id(item, unit), person, picture, "generated")]) == 1

    async def learn(
        self, person: str, *pictures: str, unit: str = FRIENDS,
        vector: tuple[float, ...] | None = None, matcher: str = FakeFaceFinder.fingerprint,
    ) -> None:
        """Nora holds a reference of `person` from each of `pictures`, the newest first."""
        await self.world.references.replace(unit, person, [LearnedFace(
            vector=vector or axis(PEOPLE.index(person)), matcher=matcher, picture_sha256=picture,
            source="old", source_at=self.world.now - timedelta(days=n), quality={"width": 96},
        ) for n, picture in enumerate(pictures)])

    def pictured(
        self, *faces: tuple[tuple[int, int, int, int], tuple[float, ...]],
        size: tuple[int, int] = (1000, 800), **saved: Any,
    ) -> bytes:
        """A new generated picture in which exactly these faces, each a box and its numbers, are
        found. It is `size` upright."""
        self._posts += 1
        data = still(*(saved.pop("stored", size)), colour=(self._posts * 9 % 256, 90, 10), **saved)
        self.world.finder.faces[data] = tuple(FoundFace(
            box=box, score=0.95, size=min(box[2:]), sharpness=100.0, turn=0.0, vector=vector)
            for box, vector in faces)
        self.world.finder.sizes[data] = size
        return data

    async def copies(self, *, times: int = 1, **changes: Any) -> SmallCopies:
        """Nora's own process makes and deletes what is due."""
        loop = SmallCopies(**{
            "store": SqlSmallCopies(self.engine, social_off=self.access.social_off_ids),
            "maker": SmallCopyHere(), "blobs": self.blobs,
            "metrics": self.world.metrics, "making": True, **changes})
        for _ in range(times):
            await loop.tick()
        return loop

    async def cleaned(self, *, times: int = 1, **changes: Any) -> None:
        """The same for the clean films."""
        loop = SmallCopies(**{
            "store": SqlCleanFilms(self.engine), "maker": CleanFilmProcess(), "blobs": self.blobs,
            "metrics": self.world.metrics, "making": True, "counted": "nora_clean_films_total",
            **changes})
        for _ in range(times):
            await loop.tick()

    async def films(self) -> dict[str, Any]:
        async with self.engine.connect() as conn:
            return {r.original_sha256: r for r in await conn.execute(sa.select(CLEAN_FILM))}

    async def small(self) -> dict[str, Any]:
        async with self.engine.connect() as conn:
            return {r.original_sha256: r for r in await conn.execute(sa.select(SMALL_COPY))}

    async def hours_later(self, hours: float = 2) -> None:
        """Let the time a copy or a failure must rest go by."""
        async with self.engine.begin() as conn:
            for table in (SMALL_COPY, CLEAN_FILM):
                await conn.execute(sa.update(table).values(
                    tried_at=table.c.tried_at - timedelta(hours=hours)))
        for key in self.blobs.put_at:
            self.blobs.put_at[key] -= hours * 3600

    async def sighting(self, person: str = "bea") -> str:
        async with self.engine.connect() as conn:
            return (await conn.execute(sa.select(CLAIM.c.id).where(
                CLAIM.c.part == "sighting", sa.any_(CLAIM.c.identities) == person))).scalar_one()

    # -- what a member reads --------------------------------------------------------------

    def _as(self, viewer: str) -> dict[str, Any]:
        return {"headers": {"Authorization": f"Bearer token-{viewer}"}}

    async def list(self, viewer: str = "cy", unit: str = FRIENDS, **query: Any) -> Any:
        response = await self.http.get(
            "/v1/files/media", params={"unit": unit, **query}, **self._as(viewer))
        return await response.json()

    async def search(self, viewer: str = "cy", **body: Any) -> Any:
        response = await self.http.post("/v1/files/queries", json={
            "collection": "media", "unit": FRIENDS, **body}, **self._as(viewer))
        return await response.json()

    async def items(self, viewer: str = "cy", unit: str = FRIENDS, **query: Any) -> list[Any]:
        body = await self.list(viewer, unit, **query)
        assert body["outcome"] == "ok", body
        return body["payload"]["items"]

    async def one(self, key: str, viewer: str = "cy") -> Any:
        return await (await self.http.get(f"/v1/files/media/{key}", **self._as(viewer))).json()

    async def marks(self, key: str, viewer: str = "cy") -> Any:
        return await (await self.http.get(
            f"/v1/files/media/{key}/marks", **self._as(viewer))).json()

    async def say(
        self, viewer: str, kind: str, subject: str, *, again: str | None = None,
    ) -> dict[str, Any]:
        """What a member says of their own face, under a new id or one used before."""
        response = await self.http.post("/v1/intake/operations", json={
            "id": again or str(uuid4()), "kind": kind, "subject": subject}, **self._as(viewer))
        return await response.json()

    async def said(self, viewer: str, operation: str) -> dict[str, Any]:
        return await (await self.http.get(
            f"/v1/intake/operations/{operation}", **self._as(viewer))).json()

    async def references(self, viewer: str = "cy", unit: str = FRIENDS) -> Any:
        return await (await self.http.get(
            "/v1/files/references", params={"unit": unit}, **self._as(viewer))).json()

    async def bytes(self, key: str, viewer: str = "cy") -> tuple[int, bytes, Any]:
        response = await self.http.get(f"/v1/files/blobs/{key}", **self._as(viewer))
        return response.status, await response.read(), response.headers


GalleryWorldT = TypeVar("GalleryWorldT", bound=GalleryWorld)


def told(body: Any) -> str:
    """The whole answer but when it was given and its trace."""
    return json.dumps({k: v for k, v in body.items() if k not in ("when", "trace")})


def logged(caplog: Any) -> str:
    """What Nora's own code logged. The server's access log is the test's, the door keeps none."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("nora"))


def names(item: Any) -> list[str]:
    return [person["name"] for person in item["people"]]


@asynccontextmanager
async def gallery_world(
    url: str, aiohttp_client: Any, kind: type[GalleryWorldT] = GalleryWorld,
) -> AsyncIterator[GalleryWorldT]:
    engine = create_sql_engine(url)
    try:
        world = kind(await World.agreed(engine))
        await world.start(aiohttp_client)
        yield world
    finally:
        await engine.dispose()
