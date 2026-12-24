"""Pictures sent in group rooms: who is named in one, where that is read, what takes a name away,
and what is never looked at. Every face is generated."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.composition_recognition import recognition_erasers
from nora.domain.media import MediaBlob, MediaObject
from nora.domain.media_join import JoinPath, MediaJoin
from nora.domain.models import DeliveryStatus, NormalizedMessage, TranscriptRow
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import CLAIM, EDGE, MEDIA_ITEM
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import FACE_REFERENCE, FACE_WEIGHED, MESSAGES
from nora.media.adapters.room_pictures import SqlRoomPictures
from nora.media.app.face_look import IN_A_ROW
from nora.media.app.room_naming import PER_TICK, RoomNaming
from nora.memory import wire
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import ReadingRoom, RetrievalAnchors
from nora.testing.memory_index import FakeQueryEmbedder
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
        return RoomNaming(units=w.items.units, pictures=SqlRoomPictures(w.engine),
                          naming=w.naming, turns=w.turns, metrics=w.metrics, clock=lambda: w.now)

    async def item(self, message: int) -> str:
        async with self.world.engine.connect() as conn:
            return await conn.scalar(sa.select(MEDIA_ITEM.c.graph_id).where(
                MEDIA_ITEM.c.message_id == message))

    async def said(self, message: int, path: JoinPath = "tag") -> str:
        """The message as a transcript shows it."""
        async def name_of(person: str) -> str | None:
            return person.title()

        sha = self.sent[message][1]
        join = MediaJoin(
            store=self.world.media_objects, screen=lambda _: None, metrics=self.world.metrics,
            names=wire.SqlRoomPictureNames(self.world.engine, name_of))
        [row] = await join.enrich([TranscriptRow(
            message, "sender", None, 1, "look", False, DeliveryStatus.SENT, None,
            media_json=json.dumps([{"sha256": sha, "media_type": JPEG, "size": 9}]),
        )], path=path)
        return (row.body or "").replace(sha[:6], "handle")

    async def opened(self, message: int, room: ReadingRoom | None = None) -> dict[str, Any] | None:
        """The picture as memory opens it by its id for whoever is in `room`."""
        w = self.world
        found = await wire.retrieval(
            w.engine, w.access, w.lineage(), FakeQueryEmbedder(), None,
        ).retrieve(room or w.reading(), RetrievalAnchors(graph_ids=(await self.item(message),)),
                   declaration("wake").bounds(await w.clock()))
        rows = [row for row in found.rows if row.source == "media_item"]
        return dict(rows[0].content) if rows else None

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
    assert await rooms.said(message) == "look [image handle: four people around a hotpot]"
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


async def test_only_who_may_see_the_picture_is_told_who_is_in_it(rooms: Rooms) -> None:
    message = await rooms.send(rooms.world.picture("bea"))
    await rooms.loop.tick()
    assert ((await rooms.opened(message)) or {})["sighted"] == ("bea",)
    elsewhere = rooms.world.reading(FAMILY)
    assert await rooms.opened(message, elsewhere) is None
    found = await wire.retrieval(
        rooms.world.engine, rooms.world.access, rooms.world.lineage(), FakeQueryEmbedder(), None,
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
    await wire.memory_intake(rooms.world.engine).forget(
        unit=FRIENDS, author="bea", targets=(await rooms.claim(message),),
        at=await rooms.world.clock())


async def _forgotten(rooms: Rooms, message: int) -> None:
    async with rooms.world.engine.connect() as conn:
        graph_id = await conn.scalar(
            sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == message))
    await wire.memory_intake(rooms.world.engine).forget(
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
