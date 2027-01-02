"""Generated members, posts and faces over the real social, media, people and memory stores."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.access import IdentityAccess
from nora.agent.egress import LeakGuard
from nora.agent.lineage import LineagePolicy
from nora.app.composition_recognition import with_member_lists
from nora.app.social_perception import SocialPerception
from nora.doctrine.loader import Doctrine
from nora.domain.faces import FoundFace
from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.lineage import LiveRoom
from nora.domain.media import SOCIAL_MEDIA_SOURCE, MediaObject
from nora.domain.models import PersonRef
from nora.domain.social_stream import SocialItem
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, GRAPH_STIMULUS
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.recognition_lock import lock_people
from nora.infra.sql.schema import FACE_REFERENCE, SOCIAL_ITEM, SOCIAL_PERCEPTION
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.ingest.comprehension import MediaComprehension
from nora.media import SqlFaceReferences
from nora.media.adapters.held_items import SqlHeldItems
from nora.media.app.face_learning_run import LearningRun, RunLimits
from nora.media.app.face_look import FaceLook
from nora.media.app.face_naming import FaceNaming, Turns
from nora.media.domain.face_learning import learn
from nora.media.domain.faces import Learning
from nora.memory import wire
from nora.memory.domain.pass_inputs import PassScope, WakeInput
from nora.memory.domain.retrieval import ReadingRoom
from nora.obs.metrics import Metrics
from nora.people import SqlRecognitionChoice
from nora.persons import Persons
from nora.policy import Conversation, Policy
from nora.testing import FakeBlobStore
from nora.testing.faces import FakeFaceFinder
from nora.testing.media import FakeMediaInterpreter
from nora.testing.query_embedder import FakeQueryEmbedder
from nora.testing.records import FakeRosterSource
from nora.testing.room_slots import FakeRoomSlots
from tests.builders import HONG_KONG
from tests.unit.face_fixtures import Album

FRIENDS, FAMILY = "friends", "family"
#: Who each unit's one room lists.
MEMBERS = {FRIENDS: ("ada", "bea", "cy"), FAMILY: ("ada", "dee")}
READING = "four people around a hotpot"


class _Revisions:
    def current(self) -> dict[str, str]:
        return {f"rev_{key}": f"test-{key}" for key in ("code", "config", "policy", "identity")}


class _NoAccount:
    """Scaffolding: Nora holds no account in the generated chats."""

    def self_aliases(self) -> frozenset[str]:
        return frozenset()


class _Frames:
    """Scaffolding: a video's bytes are `video:` and the frames it is cut into."""

    def __init__(self) -> None:
        self.frames: dict[bytes, tuple[bytes, ...] | None] = {}

    async def sample(self, video: bytes) -> tuple[bytes, ...] | None:
        return self.frames[video]


async def learn_here(faces: Sequence[Any], settings: Any, **evidence: Any) -> Learning:
    return learn(faces, settings, **evidence)


def policy_of(members: Mapping[str, Sequence[str]]) -> Policy:
    rooms = tuple(
        Conversation("signal", frozenset({f"room-{unit}"}), frozenset(people), unit=unit,
                     primary_id=f"room-{unit}")
        for unit, people in members.items()
    )
    return Policy(rooms, _by_id={("signal", room.primary_id): room for room in rooms})


async def refuse(references: SqlFaceReferences, person: str, sha256: str) -> None:
    """*Not me*, at the store."""
    ids = await references.identity_ids(person)
    assert ids
    async with references._engine.begin() as conn:
        await lock_people(conn, ids)
        await references.refuse(conn, ids, sha256)


async def matched(references: SqlFaceReferences, unit: str) -> list[Any]:
    """The unit's references that naming may compare a face with."""
    held = await references.held(unit)
    people = await references.standings(unit, {ref.person_id for ref in held})
    return [ref for ref in held if people[ref.person_id].standing == "nameable"]


async def remove(references: SqlFaceReferences, person: str, reference: UUID) -> Any:
    """The person removes a reference, at the store."""
    ids = await references.identity_ids(person)
    assert ids
    async with references._engine.begin() as conn:
        await lock_people(conn, ids)
        return await references.remove(conn, ids, reference)


async def _units_of(person: str) -> tuple[str, ...]:
    return tuple(unit for unit, people in MEMBERS.items() if person in people)


@dataclass
class World:
    engine: AsyncEngine
    access: IdentityAccess = field(default_factory=lambda: IdentityAccess(
        file_persons=Persons({p: PersonRef(p, p.title()) for p in ("ada", "bea", "cy", "dee")},
                             {("signal", p): p for p in ("ada", "bea", "cy", "dee")}),
        file_policy=policy_of(MEMBERS)))
    album: Album = field(default_factory=Album)
    finder: FakeFaceFinder = field(default_factory=FakeFaceFinder)
    blobs: FakeBlobStore = field(default_factory=FakeBlobStore)
    frames: _Frames = field(default_factory=_Frames)
    metrics: Metrics = field(default_factory=Metrics)
    turns: Turns = field(default_factory=Turns)
    now: datetime = field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))
    limits: RunLimits = field(default_factory=RunLimits)
    find_seconds: float = 30.0
    #: Who counts as yes until they say no; None asks everybody first.
    included: Any = None

    def __post_init__(self) -> None:
        self.policy = policy_of(MEMBERS)
        self.persons = self.access.persons_view()
        #: Who is in each unit's chat now, by account: at first exactly whom its room lists.
        self.lists = FakeRosterSource(groups={
            f"room-{unit}": tuple(frozenset({p}) for p in people)
            for unit, people in MEMBERS.items()})
        with_member_lists(self.access, {"signal": self.lists}, _NoAccount())
        registration = SqlItemRegistration(
            RegistrationScope(self.policy, self.persons), _Revisions())
        self.engine = self.engine.execution_options(item_registration=registration)
        self.store = SqlSocialStreamStore(self.engine, registration=registration)
        self.media_objects = SqlMediaObjectStore(self.engine, metrics=self.metrics)
        self.items = SqlHeldItems(self.engine, opted_out=frozenset())
        self.choices = SqlRecognitionChoice(self.engine)

    @classmethod
    async def agreed(cls, engine: AsyncEngine, *people: str) -> World:
        """A world in which `people`, or else everybody, said yes to being recognised."""
        world = cls(engine)
        for person in people or sorted({p for who in MEMBERS.values() for p in who}):
            await world.choices.turn_on((person,), set_by=person)
        return world

    # -- what the areas are wired with ------------------------------------------------------

    @property
    def references(self) -> SqlFaceReferences:
        return SqlFaceReferences(
            self.engine, choices=self.choices,
            identity_ids=self.access.identity_ids, member_units=self.access.member_units,
            sightings=wire.SightingErasure(), included=self.included,
            rooms=self.access.rooms_naming,
        )

    @property
    def sightings(self) -> Any:
        return self.book(self.references)

    def book(self, consent: Any) -> Any:
        """Memory's sightings, asking `consent` who may be named."""
        guard = LeakGuard(Doctrine((), "", "", "fixture-sha", "", 0), "fixture-canary")
        return wire.sightings(self.engine, wire.admission(
            self.engine, self.persons, self.policy, guard, access=self.access,
            room_slots=FakeRoomSlots({}), content_checks=False, metrics=self.metrics,
            consent=consent, zone=HONG_KONG,
        ))

    @property
    def look(self) -> FaceLook:
        return FaceLook(finder=self.finder, blobs=self.blobs, frames=self.frames)

    @property
    def naming(self) -> FaceNaming:
        return FaceNaming(
            look=self.look, items=self.items, references=self.references,
            sightings=self.sightings, metrics=self.metrics, turns=self.turns,
            find_seconds=self.find_seconds, write_seconds=120,
        )

    def learning(self, learner: Any = learn_here) -> LearningRun:
        return LearningRun(
            look=self.look, items=self.items, references=self.references,
            sightings=self.sightings, naming=self.naming, learner=learner,
            metrics=self.metrics, turns=self.turns, limits=self.limits,
        )

    def perception(self, *, naming: bool = True) -> SocialPerception:
        def spawn(coro: Any) -> None:
            raise AssertionError("the perception pass awaits its reads; nothing is spawned")

        return SocialPerception(
            store=self.store, media_objects=self.media_objects,
            comprehension=MediaComprehension(
                blobs=self.blobs, store=self.media_objects, metrics=self.metrics, spawn=spawn,
                interpreter=FakeMediaInterpreter(READING)),
            units_of=_units_of,
            daily_cap=10_000, tz=ZoneInfo("Asia/Hong_Kong"), chunk_seconds=90, chunk_max=10,
            tick_seconds=600, metrics=self.metrics, naming=self.naming if naming else None,
            batch=500, clock=lambda: self.now,
        )

    # -- the generated world ---------------------------------------------------------------

    def picture(self, *who: str) -> bytes:
        """A generated still showing the identities `who`, each as a new photo of theirs."""
        return self.still(*(self.album.photo(name) for name in who))

    def still(self, *vectors: tuple[float, ...]) -> bytes:
        """A generated still in which exactly these faces are found."""
        data = b"\xff\xd8\xff" + f"still {len(self.finder.faces)}".encode()
        self.finder.faces[data] = tuple(
            FoundFace(box=(0, 0, 90, 90), score=0.95, size=120, sharpness=100.0, turn=0.0,
                      vector=vector) for vector in vectors)
        return data

    def video(self, *frames: bytes) -> bytes:
        data = f"video {len(self.frames.frames)}".encode()
        self.frames.frames[data] = frames
        return data

    async def post(
        self, item_id: str, poster: str, *media: bytes, kind: str = "post",
        ago: timedelta = timedelta(hours=1),
    ) -> str:
        """One recorded item with its media held, as the poller leaves it."""
        shas = []
        for data in media:
            shas.append(await self.blobs.put(data=data))
            await self.media_objects.save(obj=MediaObject(
                sha256=shas[-1], size=len(data), source=SOCIAL_MEDIA_SOURCE, description="",
                media_type="video/mp4" if data in self.frames.frames else "image/jpeg",
                provenance={}, created_at_ms=0))
        taken = self.now - ago
        await self.store.insert_item(SocialItem(
            network="instagram", item_id=item_id, account=f"account-{poster}", kind=kind,  # type: ignore[arg-type]
            taken_at=taken, expires_at=taken + timedelta(days=1) if kind == "story_frame" else None,
            caption=None, alt_text=None, media=(), collab=False,
        ), person=poster, origin="poll", seen_at=self.now, media_ref=",".join(shas))
        return shas[0]

    async def history(self, *people: str, posts: int = 14) -> None:
        """Each person's own earlier posts, each a picture of them alone and read before."""
        for person in people:
            for n in range(posts):
                await self.post(f"old-{person}-{n}", person, self.picture(person),
                                ago=timedelta(days=2 + n))
                await self.store.record_perception(
                    network="instagram", item_id=f"old-{person}-{n}", person=person, units=(),
                    origin="poll", outcome="nothing_found", calls=0, at=self.now)

    async def learned(self, *people: str, units: Sequence[str] = (FRIENDS,)) -> None:
        await self.history(*people)
        for unit in units:
            assert await self.learning().run(unit) == "complete"

    # -- what was recorded -----------------------------------------------------------------

    async def graph_id(self, item_id: str, unit: str = FRIENDS) -> str:
        async with self.engine.connect() as conn:
            return await conn.scalar(sa.select(SOCIAL_ITEM.c.graph_id).where(
                SOCIAL_ITEM.c.item_id == item_id, SOCIAL_ITEM.c.unit == unit))

    async def sighted(
        self, item_id: str, unit: str = FRIENDS, *, state: str = "live",
    ) -> list[str]:
        """Whom the stored sightings of an item name, in `state`."""
        c, e = CLAIM.c, EDGE.c
        async with self.engine.connect() as conn:
            rows = await conn.scalars(sa.select(c.identities).join_from(CLAIM, EDGE, sa.and_(
                e.unit == c.unit, e.src_id == c.id, e.type == "cites",
            )).where(c.part == "sighting", c.state == state, c.unit == unit,
                     e.dst_id == await self.graph_id(item_id, unit)))
            return sorted(name for names in rows for name in names)

    async def held(self, unit: str = FRIENDS) -> dict[str, int]:
        """How many references each person has."""
        r = FACE_REFERENCE.c
        async with self.engine.connect() as conn:
            return dict((await conn.execute(sa.select(r.person_id, sa.func.count()).where(
                r.unit == unit).group_by(r.person_id))).tuples().all())

    async def looks(self, item_id: str) -> list[str | None]:
        p = SOCIAL_PERCEPTION.c
        async with self.engine.connect() as conn:
            return list(await conn.scalars(sa.select(p.faces).where(
                p.item_id == item_id).order_by(p.recorded_at)))

    async def stimuli(self, unit: str = FRIENDS) -> tuple[Any, ...]:
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                sa.select(GRAPH_STIMULUS).where(GRAPH_STIMULUS.c.unit == unit))
            return tuple(rows.mappings())

    async def clock(self) -> datetime:
        async with self.engine.connect() as conn:
            return await conn.scalar(sa.select(sa.func.clock_timestamp()))

    # -- what a pass reads -----------------------------------------------------------------

    def lineage(self) -> LineagePolicy:
        return LineagePolicy.from_policy(self.policy, access=self.access)

    def reading(self, unit: str = FRIENDS) -> ReadingRoom:
        return ReadingRoom("signal", f"room-{unit}", LiveRoom(frozenset(MEMBERS[unit])))

    async def wake_text(self, item_id: str, unit: str = FRIENDS) -> str:
        """The whole text the pass that looks at an item's reading receives."""
        graph_id = await self.graph_id(item_id, unit)
        [stimulus] = [s for s in await self._claimable(unit)
                      if s.graph_id == graph_id and s.occurrence == "media_reading"]
        assembler = wire.pass_assembler(
            self.engine, self.access, self.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG)
        assembled = await assembler.assemble(
            "wake", WakeInput((stimulus,)), (), PassScope(self.reading(unit), unit),
            await self.clock(),
        )
        assert assembled.status in ("ok", "partial"), assembled.cause
        return assembled.render()

    async def item_line(self, item_id: str, unit: str = FRIENDS) -> str:
        """The one line of that text that shows the item."""
        text = await self.wake_text(item_id, unit)
        changes = text[text.index("<changes"):text.index("</changes>")]
        [line] = [line for line in changes.splitlines() if "Social" in line]
        return line

    async def _claimable(self, unit: str) -> tuple[Any, ...]:
        names = GraphStimulus.__dataclass_fields__.keys() - {"coverage", "dependents", "cues"}
        return tuple(
            GraphStimulus(**{name: row[name] for name in names if name in row})
            for row in await self.stimuli(unit))
