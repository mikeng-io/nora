"""Pictures sent in group rooms: who is named in one, where that is read, what takes a name away,
and what is never looked at. Every face is generated."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.access import IdentityAccess
from nora.app.composition_recognition import recognition_erasers
from nora.domain.access_contract import ANYONE, Action, Effect, Statement
from nora.domain.managed import room_scope_id
from nora.domain.management import Scope, ScopeKind
from nora.domain.media import MediaBlob, MediaObject
from nora.domain.media_join import JoinPath, MediaJoin
from nora.domain.models import DeliveryStatus, NormalizedMessage, TranscriptRow
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, MEDIA_ITEM
from nora.infra.sql.engine import bind_sql_clock, create_sql_engine
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.record_store import SqlRecordStore
from nora.infra.sql.room_pictures import TOO_OLD
from nora.infra.sql.schema import FACE_REFERENCE, FACE_WEIGHED, MESSAGES
from nora.media.adapters.room_pictures import SqlRoomPictures
from nora.media.app.face_look import IN_A_ROW
from nora.media.app.room_naming import PER_TICK, RoomNaming
from nora.memory import wire
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.people import AuthorityService
from nora.policy import Policy
from nora.testing.grant_store import fake_access
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.query_embedder import FakeQueryEmbedder
from tests.builders import HONG_KONG
from tests.infra.recognition_world import FAMILY, FRIENDS, World, refuse

JPEG = "image/jpeg"


@dataclass
class Rooms:
    """The generated members of `World`, who also send pictures in their rooms."""

    world: World
    sent: dict[int, tuple[str, str]] = field(default_factory=dict)

    @property
    def records(self) -> SqlRecordStore:
        registration = self.world.engine.get_execution_options()["item_registration"]
        return SqlRecordStore(self.world.engine, registration=registration)

    async def send(
        self, data: bytes, *, by: str = "ada", unit: str = FRIENDS, kind: str = JPEG,
        body: str = "look", raw: dict[str, Any] | None = None, role: str = "", dm: bool = False,
        nora: bool = False, ago: timedelta = timedelta(minutes=5),
    ) -> int:
        """Record a message that carries `data`, as ingest does; its id."""
        sha = await self.world.blobs.put(data=data)
        room = by if dm else f"room-{unit}"
        message = await self.records.append(
            message=NormalizedMessage(
                "signal", room, "dm" if dm else "group", by, None,
                int((self.world.now - ago).timestamp() * 1000), body.format(sha=sha[:6]),
                raw or {}, admitted_unit=unit if dm else None,
                media_blobs=(MediaBlob(sha, kind, len(data), None, role=role),)),
            person_id=by, is_nora=nora, delivery_status=DeliveryStatus.SENT)
        self.sent[message] = (room, sha)
        return message

    @property
    def loop(self) -> RoomNaming:
        w = self.world
        return RoomNaming(
            units=w.items.units, pictures=SqlRoomPictures(w.engine, w.access.rooms_naming),
            naming=w.naming, turns=w.turns, metrics=w.metrics, clock=lambda: w.now)

    async def item(self, message: int) -> str:
        async with self.world.engine.connect() as conn:
            return await conn.scalar(sa.select(MEDIA_ITEM.c.graph_id).where(
                MEDIA_ITEM.c.message_id == message))

    async def said(
        self, message: int, path: JoinPath = "tag", chat: tuple[str, str] | None = None,
    ) -> str:
        """The message as a transcript shows it in `chat`, or else in its own."""
        async def name_of(person: str) -> str | None:
            return person.title()

        sha = self.sent[message][1]
        join = MediaJoin(
            store=self.world.media_objects, screen=lambda _: None, metrics=self.world.metrics,
            names=wire.SqlRoomPictureNames(
                self.world.engine, name_of, rooms=self.world.access.rooms_naming,
                social_off=self.world.access.social_off_ids,
                tells=self.world.access.tells_faces))
        [row] = await join.enrich([TranscriptRow(
            message, "sender", None, 1, "look", False, DeliveryStatus.SENT, None,
            media_json=json.dumps([{"sha256": sha, "media_type": JPEG, "size": 9}]),
        )], path=path, chat=chat or ("signal", self.sent[message][0]))
        return (row.body or "").replace(sha[:6], "handle")

    async def opened(self, message: int, room: ReadingRoom | None = None) -> dict[str, Any] | None:
        """The picture as memory opens it by its id for whoever is in `room`."""
        w = self.world
        found = await wire.retrieval(
            w.engine, w.access, w.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG,
        ).retrieve(room or w.reading(), RetrievalAnchors(graph_ids=(await self.item(message),)),
                   declaration("wake").bounds(await w.clock()))
        rows = [row for row in found.rows if row.source == "media_item"]
        return dict(rows[0].content) if rows else None

    async def told(self, claim: str) -> tuple[Any, ...]:
        """What memory gives whoever is in the picture's room and asks for the name itself."""
        w = self.world
        return (await wire.retrieval(
            w.engine, w.access, w.lineage(), FakeQueryEmbedder(), None, zone=HONG_KONG,
        ).retrieve(w.reading(), RetrievalAnchors(graph_ids=(claim,)),
                   declaration("wake").bounds(await w.clock()))).rows

    async def claim(self, message: int) -> str:
        async with self.world.engine.connect() as conn:
            return await conn.scalar(sa.select(CLAIM.c.id).join_from(CLAIM, EDGE, sa.and_(
                EDGE.c.src_id == CLAIM.c.id, EDGE.c.type == "cites")).where(
                CLAIM.c.part == "sighting", EDGE.c.dst_id == await self.item(message)))

    async def readings(self, message: int) -> None:
        sha = self.sent[message][1]
        await self.world.media_objects.save(obj=MediaObject(
            sha256=sha, size=9, source="inbound", description="four people around a hotpot",
            media_type=JPEG, provenance={}, created_at_ms=1))


@pytest.fixture
async def rooms(clean_pg_url: str) -> AsyncIterator[Rooms]:
    engine = create_sql_engine(clean_pg_url)
    try:
        world = await World.agreed(engine)
        world.access.names_in_rooms = True
        await world.learned("ada", "bea")
        yield Rooms(world)
    finally:
        await engine.dispose()


async def test_a_picture_sent_in_a_group_room_names_its_sure_members_beside_its_reading(
    rooms: Rooms,
) -> None:
    world = rooms.world
    before = (await world.held(), len(await world.stimuli()))
    message = await rooms.send(world.picture("ada", "bea", "stranger"), by="cy")
    await rooms.readings(message)
    waits = "Nora has not looked for people she knows in it yet"
    assert await rooms.said(message) == (
        f"look [image handle: four people around a hotpot. {waits}]")
    assert ((await rooms.opened(message)) or {})["faces"] == "waiting"
    raised = len(await world.stimuli())

    await rooms.loop.tick()

    beside = "Nora recognised Ada and Bea in this picture"
    assert await rooms.said(message) == (
        f"look [image handle: four people around a hotpot. {beside}]")
    assert beside not in await rooms.said(message, "wake"), "who is in it wakes nobody"
    assert ((await rooms.opened(message)) or {})["sighted"] == ("ada", "bea")
    assert (await world.held(), before[0]) == (before[0], before[0]), "nobody is learned from it"
    assert len(await world.stimuli()) == raised, "and it raises nothing by itself"
    looks = len(world.finder.calls)
    await rooms.loop.tick()
    assert len(world.finder.calls) == looks, "each picture is looked at once"


async def test_whether_a_picture_still_waits_is_asked_of_the_clock_of_the_read(
    rooms: Rooms,
) -> None:
    waits, asked = "Nora has not looked for people she knows in it yet", []
    message = await rooms.send(rooms.world.picture("bea"), ago=TOO_OLD + timedelta(minutes=1))
    await rooms.readings(message)

    async def read() -> tuple[bool, Any]:
        opened = await rooms.opened(message) or {}
        return waits in await rooms.said(message), opened.get("faces")

    @sa.event.listens_for(rooms.world.engine.sync_engine, "before_cursor_execute")
    def _sent(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if "face_weighed" in statement:
            asked.append("> now() - " in statement)

    assert await read() == (False, None)
    assert asked == [True, True], "a live read asks the database's own time"
    bind_sql_clock(rooms.world.engine, lambda: rooms.world.now - timedelta(days=1))
    assert await read() == (True, "waiting")
    assert asked == [True, True, False, False]


async def test_only_who_may_see_the_picture_is_told_who_is_in_it(rooms: Rooms) -> None:
    message = await rooms.send(rooms.world.picture("bea"))
    await rooms.loop.tick()
    assert ((await rooms.opened(message)) or {})["sighted"] == ("bea",)
    elsewhere = rooms.world.reading(FAMILY)
    assert await rooms.opened(message, elsewhere) is None
    found = await wire.retrieval(
        rooms.world.engine, rooms.world.access, rooms.world.lineage(), FakeQueryEmbedder(), None,
        zone=HONG_KONG,
    ).retrieve(elsewhere, RetrievalAnchors(graph_ids=(await rooms.claim(message),)),
               declaration("wake").bounds(await rooms.world.clock()))
    assert found.rows == ()


async def test_what_is_no_picture_of_a_group_room_is_never_looked_at(rooms: Rooms) -> None:
    refused: tuple[dict[str, Any], ...] = (
        {"dm": True}, {"nora": True}, {"role": "cover"}, {"kind": "image/svg+xml"},
        {"kind": "video/mp4"}, {"body": "[sticker {sha}]"},
        {"raw": {"dataMessage": {"viewOnce": True}}},
        {"raw": {"dataMessage": {"expiresInSeconds": 60}}}, {"ago": timedelta(days=4)},
    )
    pictures = {rooms.world.picture("bea"): how for how in refused}
    sent = [await rooms.send(picture, **how) for picture, how in pictures.items()]
    await rooms.send(rooms.world.picture("bea"))
    before = len(rooms.world.finder.calls)
    await rooms.loop.tick()
    looked = [pictures.get(data) for data in rooms.world.finder.calls[before:]]
    assert looked == [None], "only the one that somebody sent for everybody to keep"
    for message, how in zip(sent, refused, strict=True):
        assert "recognised" not in await rooms.said(message), how


async def _edit(rooms: Rooms, message: int) -> None:
    async with rooms.world.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO message_edit (message_id, ts, body) VALUES (:message, 2, 'other')"),
            {"message": message})


async def _off(rooms: Rooms, message: int) -> None:
    await rooms.world.choices.turn_off(("bea",), set_by="bea", erasers=recognition_erasers())


async def _left(rooms: Rooms, message: int) -> None:
    async with rooms.world.engine.begin() as conn:
        for eraser in recognition_erasers():
            await eraser.erase(conn, ("bea",), unit=FRIENDS)


async def _not_me(rooms: Rooms, message: int) -> None:
    await refuse(rooms.world.references, "bea", rooms.sent[message][1])


async def _disputed(rooms: Rooms, message: int) -> None:
    await wire.memory_intake(rooms.world.engine, zone=HONG_KONG).forget(
        unit=FRIENDS, author="bea", targets=(await rooms.claim(message),),
        at=await rooms.world.clock())


async def _forgotten(rooms: Rooms, message: int) -> None:
    async with rooms.world.engine.connect() as conn:
        graph_id = await conn.scalar(
            sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == message))
    await wire.memory_intake(rooms.world.engine, zone=HONG_KONG).forget(
        unit=FRIENDS, author="ada", targets=(graph_id,), at=await rooms.world.clock())


async def _hidden(rooms: Rooms, message: int) -> None:
    assert await rooms.records.hide_message(
        message_id=message, now_ms=int(rooms.world.now.timestamp() * 1000))


async def _revoked(rooms: Rooms, message: int) -> None:
    """The picture itself, not its message."""
    async with rooms.world.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id) "
            "VALUES (:unit, :sha, 'hide', '1')"),
            {"unit": FRIENDS, "sha": rooms.sent[message][1]})


async def _deleted(rooms: Rooms, message: int) -> None:
    async with rooms.world.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO message_delete (message_id, sender_id, person_id, ts) "
            "VALUES (:message, 'ada', 'ada', 2)"), {"message": message})


async def _edited_off(rooms: Rooms, message: int) -> None:
    async with rooms.world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == message).values(
            platform="discord"))
    await _edit(rooms, message)


async def _expired(rooms: Rooms, message: int) -> None:
    async with rooms.world.engine.begin() as conn:
        assert len(await tombstone_items(conn, MESSAGES, MESSAGES.c.id == message)) == 1


async def _named(rooms: Rooms, message: int) -> bool:
    """Whether a name stands beside the picture; a transcript and memory agree."""
    said = "Nora recognised Bea" in await rooms.said(message)
    assert said == bool(((await rooms.opened(message)) or {}).get("sighted"))
    return said


async def _as_if_never_looked_at(rooms: Rooms) -> None:
    async with rooms.world.engine.begin() as conn:
        await conn.execute(sa.delete(FACE_WEIGHED))
    await rooms.loop.tick()


async def test_a_name_goes_with_its_picture_or_a_refusal_and_from_no_other_picture(
    rooms: Rooms,
) -> None:
    endings = (_not_me, _disputed, _forgotten, _hidden, _deleted, _revoked, _edited_off, _expired)
    standing = [await rooms.send(rooms.world.picture("bea")) for _ in range(len(endings) + 1)]
    ended: list[int] = []
    await rooms.loop.tick()
    for ending in endings:
        await ending(rooms, standing[0])
        ended.append(standing.pop(0))
        assert not await _named(rooms, ended[-1]), ending.__name__
        assert [await _named(rooms, message) for message in standing] == [True] * len(standing), (
            f"{ending.__name__} took the name off another picture")
    await _as_if_never_looked_at(rooms)
    assert [await _named(rooms, message) for message in ended] == [False] * len(ended)


@pytest.mark.parametrize("ending", [_off, _left])
async def test_somebody_who_turns_it_off_or_leaves_is_named_in_no_picture_again(
    rooms: Rooms, ending: Callable[[Rooms, int], Awaitable[None]],
) -> None:
    message = await rooms.send(rooms.world.picture("ada", "bea"))
    await rooms.loop.tick()
    assert "Nora recognised Ada and Bea" in await rooms.said(message)
    await ending(rooms, message)
    assert "Nora recognised Ada in" in await rooms.said(message)
    await _as_if_never_looked_at(rooms)
    assert "Nora recognised Ada in" in await rooms.said(message)


async def test_new_words_beside_a_picture_leave_its_name(rooms: Rooms) -> None:
    """On Signal an edit changes the words alone."""
    message = await rooms.send(rooms.world.picture("bea"))
    await rooms.loop.tick()
    await _edit(rooms, message)
    assert "Nora recognised Bea" in await rooms.said(message)


async def test_a_picture_nobody_could_look_at_is_said_to_be_that_and_tried_again(
    rooms: Rooms,
) -> None:
    world = rooms.world
    shown = [await rooms.send(world.picture("bea")) for _ in range(6)]
    world.finder.down = True
    before = len(world.finder.calls)
    await rooms.loop.tick()
    missed = "Nora could not check all of it for people she knows"
    for message in shown:
        assert missed in await rooms.said(message)
        assert ((await rooms.opened(message)) or {})["faces"] == "unavailable"
    looks = len(world.finder.calls)
    assert len(set(world.finder.calls[before:])) == IN_A_ROW, "the rest is left alone meanwhile"

    world.finder.down = False
    await rooms.loop.tick()
    assert len(world.finder.calls) == looks, "not again at once"
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(FACE_WEIGHED).where(FACE_WEIGHED.c.known == "").values(
            weighed_at=world.now - timedelta(minutes=11)))
    await rooms.loop.tick()
    for message in shown:
        assert "Nora recognised Bea" in await rooms.said(message)
        assert missed not in await rooms.said(message)


async def test_a_picture_that_cannot_be_read_says_so_and_is_not_tried_for_ever(
    rooms: Rooms,
) -> None:
    message = await rooms.send(b"not a picture")
    await rooms.loop.tick()
    assert "Nora could not check all of it" in await rooms.said(message)
    looks = len(rooms.world.finder.calls)
    async with rooms.world.engine.begin() as conn:
        await conn.execute(sa.update(FACE_WEIGHED).values(
            weighed_at=rooms.world.now - timedelta(hours=1)))
    await rooms.loop.tick()
    assert len(rooms.world.finder.calls) == looks


async def test_a_unit_that_knows_nobody_keeps_no_other_units_pictures_waiting(
    rooms: Rooms,
) -> None:
    message = await rooms.send(rooms.world.picture("bea"), ago=timedelta(hours=2))
    for _ in range(PER_TICK + 1):
        await rooms.send(rooms.world.picture("dee"), by="dee", unit=FAMILY)
    await rooms.loop.tick()
    assert "Nora recognised Bea" in await rooms.said(message)


async def _rested(rooms: Rooms) -> None:
    """As after ten minutes, when what was not finished may be tried again."""
    async with rooms.world.engine.begin() as conn:
        await conn.execute(sa.update(FACE_WEIGHED).values(
            weighed_at=FACE_WEIGHED.c.weighed_at - timedelta(minutes=11)))


@pytest.mark.parametrize("unread", [("dee",), ("ada", "dee")], ids=["one", "everybody"])
async def test_somebody_who_cannot_be_read_is_not_nobody_and_keeps_no_other_unit_waiting(
    rooms: Rooms, unread: tuple[str, ...],
) -> None:
    world = rooms.world
    await world.learned("dee", units=(FAMILY,))
    here = await rooms.send(world.picture("bea"))
    there = await rooms.send(world.picture("dee"), by="dee", unit=FAMILY)
    units = world.access.member_units

    async def _some_cannot_be_read(person_id: str) -> Any:
        if person_id in unread:
            raise ConnectionError
        return await units(person_id)

    world.access.member_units = _some_cannot_be_read  # type: ignore[method-assign]
    await rooms.loop.tick()
    if "ada" not in unread:
        assert "Nora recognised Bea" in await rooms.said(here)
    said = await rooms.said(there)
    assert "recognised" not in said and "Nora could not check all of it" in said
    assert ((await rooms.opened(there, world.reading(FAMILY))) or {})["faces"] == "unavailable"
    await _rested(rooms)
    looks = len(world.finder.calls)
    await rooms.loop.tick()
    assert len(world.finder.calls) == looks, "nothing else is known, so no look is spent"

    world.access.member_units = units  # type: ignore[method-assign]
    await rooms.loop.tick()
    if "ada" in unread:
        await _rested(rooms)
        await rooms.loop.tick()
    said = await rooms.said(there)
    assert "Nora recognised Dee" in said and "could not" not in said


async def test_a_face_somebody_only_claimed_names_them_in_no_picture_they_send(
    rooms: Rooms,
) -> None:
    """Nobody can check whose face was claimed, so sending somebody's picture proves nothing."""
    async with rooms.world.engine.begin() as conn:
        await conn.execute(sa.update(FACE_REFERENCE).where(
            FACE_REFERENCE.c.person_id == "bea").values(learned=False, confirmed=True))
    message = await rooms.send(rooms.world.picture("bea"), by="bea")
    await rooms.loop.tick()
    assert "recognised" not in await rooms.said(message)


async def _opened_to_anyone(rooms: Rooms, by: str) -> None:
    """From now on just anyone may see or speak in the unit's room, as each backend says it."""
    access = rooms.world.access
    if by == "file":
        room = replace(rooms.world.policy.conversations[0], persons=None)
        access._policy = Policy((room,), _by_id={("signal", room.primary_id): room})
        return
    scope = room_scope_id("signal", f"room-{FRIENDS}")
    topology = FakeTopologySource(
        rooms={scope: FRIENDS}, units={FRIENDS})
    bindings = FakeBindingStore()
    statements, grants = fake_access()
    address = await topology.address_of(Scope(ScopeKind.ROOM, scope))
    assert address is not None
    await statements.change(add=[
        Statement(ANYONE, Action(by), address, Effect.ALLOW)] if by in ("view", "speak") else [],
        operation_id="open")
    grants.down = by == "unread"
    managed = IdentityAccess(
        bindings=bindings, topology=topology,
        authority=AuthorityService(bindings, statements, grants, topology))
    managed.names_in_rooms = True
    access.rooms_naming = managed.rooms_naming  # type: ignore[method-assign]


OPEN = pytest.mark.parametrize("by", ["file", "view", "speak"])


async def _tells(rooms: Rooms, message: int) -> tuple[str, Any, Any]:
    """What a transcript says of a picture, and what memory does."""
    row = (await rooms.opened(message)) or {}
    return await rooms.said(message), row.get("sighted"), row.get("faces")


@OPEN
async def test_a_picture_from_a_room_open_to_anyone_is_never_looked_at(
    rooms: Rooms, by: str,
) -> None:
    """Else a stranger learns who a member is by sending a photo of them."""
    await _opened_to_anyone(rooms, by)
    message = await rooms.send(rooms.world.picture("bea"), by="stranger")
    before = len(rooms.world.finder.calls)
    await rooms.loop.tick()
    assert len(rooms.world.finder.calls) == before
    assert await _tells(rooms, message) == ("look", None, None)


@OPEN
async def test_a_room_opened_during_the_look_gets_no_name_written(rooms: Rooms, by: str) -> None:
    message = await rooms.send(rooms.world.picture("bea"))
    [item] = await SqlRoomPictures(
        rooms.world.engine, rooms.world.access.rooms_naming,
    ).waiting({FRIENDS: "known"}, now=rooms.world.now, limit=9)
    await _opened_to_anyone(rooms, by)
    await rooms.world.naming.name(item)
    assert await rooms.claim(message) is None


@OPEN
async def test_a_room_opened_later_tells_no_name_in_any_read(rooms: Rooms, by: str) -> None:
    message = await rooms.send(rooms.world.picture("bea"))
    await rooms.loop.tick()
    claim = await rooms.claim(message)
    assert "Nora recognised Bea" in await rooms.said(message)
    await _opened_to_anyone(rooms, by)
    assert await _tells(rooms, message) == ("look", None, None)
    assert await rooms.told(claim) == ()


async def test_who_may_see_a_room_that_cannot_be_read_tells_no_name_and_is_not_nobody(
    rooms: Rooms,
) -> None:
    message = await rooms.send(rooms.world.picture("bea"))
    nobody = await rooms.send(rooms.world.picture("stranger"))
    await rooms.readings(message)
    await rooms.loop.tick()
    assert await _tells(rooms, nobody) == ("look", None, None)
    await _opened_to_anyone(rooms, "unread")
    said, sighted, faces = await _tells(rooms, message)
    assert "Nora could not check all of it" in said and "Bea" not in said
    assert (sighted, faces) == (None, "unavailable")
    assert ((await rooms.opened(nobody)) or {})["faces"] == "unavailable"


async def test_switched_off_no_read_tells_the_names_that_were_written(rooms: Rooms) -> None:
    message = await rooms.send(rooms.world.picture("bea"))
    await rooms.loop.tick()
    claim = await rooms.claim(message)
    rooms.world.access.names_in_rooms = False
    assert ((await rooms.opened(message)) or {}).get("sighted") is None
    assert await rooms.told(claim) == ()


@pytest.mark.parametrize("unread", [False, True])
async def test_turning_social_reading_off_takes_the_name_away_at_once(
    rooms: Rooms, unread: bool,
) -> None:
    message = await rooms.send(rooms.world.picture("ada", "bea"))
    await rooms.loop.tick()

    async def _bea_is_off(among: Any = None) -> frozenset[str]:
        if unread and "bea" in among:
            raise ConnectionError
        return frozenset({"bea"}) & frozenset(among)

    rooms.world.access.social_off_ids = _bea_is_off  # type: ignore[method-assign]
    said, sighted, faces = await _tells(rooms, message)
    assert "Nora recognised Ada in" in said and "Bea" not in said
    assert ("could not check" in said, faces) == (unread, "unavailable" if unread else None)
    assert sighted == ("ada",)


async def test_where_nobody_is_known_a_picture_is_not_said_to_wait_for_a_look(
    rooms: Rooms,
) -> None:
    message = await rooms.send(rooms.world.picture("dee"), by="dee", unit=FAMILY)
    assert await rooms.said(message) == "look"
