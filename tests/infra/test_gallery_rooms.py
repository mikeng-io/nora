"""What people sent in rooms, in the gallery beside the posts, on real Postgres and through the
public door: who is shown which, on one page with the posts, and that what somebody may not see
answers like what was never sent. Every picture is generated."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from io import BytesIO
from typing import Any

import pytest
import sqlalchemy as sa
from PIL import Image, PngImagePlugin

from nora.domain.acquaintances import AcquaintanceLink
from nora.domain.api import ContractName, decode_cursor, encode_cursor
from nora.domain.asker import asker_is_there
from nora.domain.changes import Change, ChangeKind, media_lost
from nora.domain.lineage import ROW, Lineage
from nora.domain.lineage import message as from_room
from nora.domain.media import MediaBlob
from nora.infra.sql.changes import publish
from nora.infra.sql.schema import MESSAGES
from tests.infra.gallery_rooms_world import DIRECT, FILM, ROOM, RoomsWorld
from tests.infra.gallery_world import CAPTION, FAMILY, FRIENDS, gallery_world, scopes, still, told
from tests.infra.test_gallery_names import _Heard
from tests.infra.test_gallery_names import heard as heard

DISCORD = ("discord", f"room-{FRIENDS}")
WHATSAPP = ("whatsapp", f"room-{FRIENDS}")


@pytest.fixture
async def world(clean_pg_url: str, aiohttp_client: Any) -> AsyncIterator[RoomsWorld]:
    async with gallery_world(clean_pg_url, aiohttp_client, RoomsWorld) as found:
        yield found


async def _walk(world: RoomsWorld, limit: int, viewer: str = "cy", **query: Any) -> list[str]:
    """Every id of the walk in pages of `limit`; each page but the last is full."""
    ids: list[str] = []
    cursor: dict[str, str] = {}
    for _ in range(20):
        payload = (await world.list(viewer, limit=limit, **query, **cursor))["payload"]
        ids += [item["id"] for item in payload["items"]]
        if payload["next_cursor"] is None:
            return ids
        assert len(payload["items"]) == limit
        cursor = {"cursor": payload["next_cursor"]}
    raise AssertionError("the walk never ends")


async def _keys(world: RoomsWorld, viewer: str = "cy") -> dict[str, str]:
    """The keys of the one thing the viewer is shown, which can be read."""
    [item] = await world.items(viewer)
    detail = (await world.one(item["id"], viewer))["payload"]
    keys = {"id": item["id"], "small": item["small"]["key"], "full": detail["full"]["key"]}
    for size in ("small", "full"):
        assert (await world.bytes(keys[size], viewer))[0] == 200
    return keys


async def _nowhere(world: RoomsWorld, keys: dict[str, str], viewer: str = "cy") -> None:
    """The item, its marks and both blobs answer exactly as those of a picture nobody sent."""
    def never(key: str) -> str:
        data = decode_cursor(key)
        return encode_cursor({**data, "a" if "a" in data else "l": "0" * 64})

    found = await world.one(keys["id"], viewer)
    assert told(found) == told(await world.one(never(keys["id"]), viewer))
    assert found["outcome"] == (await world.marks(keys["id"], viewer))["outcome"] == "nothing_found"
    for size in ("small", "full"):
        (status, body, _), (missing, other, _) = [
            await world.bytes(key, viewer) for key in (keys[size], never(keys[size]))]
        assert status == missing == 404
        assert told(json.loads(body)) == told(json.loads(other))


async def test_a_picture_sent_in_a_room_is_shown_with_its_room_and_nobodys_name(
    world: RoomsWorld,
) -> None:
    data = still(900, 600)
    await world.send(data, reading="a generated harbour")
    await world.copies()
    [item] = await world.items()
    assert item["source"] == {"kind": "room", "room": {
        "id": item["source"]["room"]["id"], "name": f"Name of {ROOM[1]}"}}
    assert item["kind"] == "picture" and item["people"] == []
    assert (item["width"], item["height"], item["small"]["width"]) == (900, 600, 640)
    detail = (await world.one(item["id"]))["payload"]
    assert (detail["reading"], detail["caption"]) == ("a generated harbour", None)
    assert (await world.bytes(detail["full"]["key"]))[1] == data
    status, small, headers = await world.bytes(item["small"]["key"])
    assert (status, headers["Content-Type"]) == (200, "image/webp") and small != data
    # Nobody looked for faces, which is not that nobody is there.
    marks = await world.marks(item["id"])
    assert marks["outcome"] == "ok"
    assert (marks["payload"]["items"], marks["payload"]["complete"]) == ([], False)
    assert detail["faces_sought"] is False, "which is by design, not for want of an answer"
    await world.post("dinner", ago=0.5)
    [post, _] = await world.items()
    assert (await world.one(post["id"]))["payload"]["faces_sought"] is True


async def test_whoever_joined_a_room_later_sees_what_was_sent_before(world: RoomsWorld) -> None:
    world.scopes["dee"] = scopes(FAMILY)
    await world.send(ago=24 * 300)
    assert (await world.list("dee"))["outcome"] == "nothing_found"
    world.scopes["dee"] = scopes(FAMILY, FRIENDS)
    [item] = await world.items("dee")
    assert (await world.one(item["id"], "dee"))["outcome"] == "ok"


async def test_each_unit_shows_its_own_rooms_alone(world: RoomsWorld) -> None:
    world.scopes["dee"] = scopes(FAMILY, FRIENDS)
    await world.send()
    assert await world.items("dee", FAMILY) == []
    [item] = await world.items("dee", FRIENDS)
    room = item["source"]["room"]["id"]
    assert (await world.list("dee", FAMILY, room=room))["outcome"] == "nothing_found"


@pytest.mark.parametrize("limit", [1, 2, 3, 20])
async def test_posts_and_rooms_are_one_walk_newest_first(world: RoomsWorld, limit: int) -> None:
    # Two of each at one moment, which stand as the posts and then the messages.
    for hours in (1, 3, 3, 6):
        await world.send(ago=hours)
    for n, hours in enumerate((2, 3, 3, 4, 7)):
        await world.post(f"post-{n}", "ada", ago=hours)
    everything = await world.items(limit=50)
    assert [i["shared_at"] for i in everything] == sorted(
        (i["shared_at"] for i in everything), reverse=True)
    assert [i["source"]["kind"] for i in everything] == [
        "room", "post", "post", "post", "room", "room", "post", "room", "post"]
    assert await _walk(world, limit) == [i["id"] for i in everything]


async def test_the_pictures_of_one_message_keep_its_order_across_pages(world: RoomsWorld) -> None:
    more = []
    for colour in ("red", "blue"):
        data = still(colour=colour)
        more.append(MediaBlob(await world.blobs.put(data=data), "image/jpeg", len(data)))
    await world.send(more=tuple(more))
    walked = await _walk(world, 1)
    assert [decode_cursor(key)["n"] for key in walked] == [1, 2, 3]


async def test_a_list_is_narrowed_by_time_room_person_and_words(world: RoomsWorld) -> None:
    await world.post("shown", "ada", ago=2, shows=["bea"])
    await world.send(ago=1, reading="a generated harbour at night")
    await world.send(ago=3, reading="a generated unsayable harbour")
    [new, post, old] = await world.items()
    assert [i["id"] for i in await world.items(since=new["shared_at"])] == [new["id"]]
    assert [i["id"] for i in await world.items(until=new["shared_at"])] == [post["id"], old["id"]]
    assert [i["id"] for i in await world.items(person="bea")] == [post["id"]]
    room = new["source"]["room"]["id"]
    assert [i["id"] for i in await world.items(room=room)] == [new["id"], old["id"]]
    assert await world.items(room=room, person="bea") == []
    assert told(await world.list(room="room:unknown")) == told(await world.list(
        room="room:unknown", unit=FRIENDS))
    assert (await world.list(room="room:unknown"))["outcome"] == "nothing_found"
    # What a reading may not say is not found by its words either.
    found = (await world.search(words="Harbour generated"))["payload"]["items"]
    assert [i["id"] for i in found] == [new["id"]]
    found = (await world.search(words=CAPTION))["payload"]["items"]
    assert [i["id"] for i in found] == [post["id"]]


async def test_a_direct_rooms_picture_is_its_holders_alone(world: RoomsWorld) -> None:
    empty = {viewer: told(await world.list(viewer)) for viewer in ("ada", "bea")}
    data = still(300, 200)
    message = await world.send(data, by="cy", room=DIRECT["cy"])
    await world.copies()
    keys = await _keys(world)
    [item] = await world.items()
    assert item["source"] == {"kind": "direct"}
    assert DIRECT["cy"][1] not in json.dumps(await world.list())
    assert (await world.bytes(keys["full"]))[1] == data
    # Opened by its line alone, as every file of a direct room is.
    line = decode_cursor(keys["id"])
    own = encode_cursor({**line, "s": "full"})
    assert (await world.bytes(own))[0] == 404
    for viewer in ("ada", "bea"):
        assert told(await world.list(viewer)) == empty[viewer]
        await _nowhere(world, keys, viewer)
    # What the conversation does not show of the line is not here either, and said to be missing.
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == message).values(
            body="unsayable words"))
    payload = (await world.list())["payload"]
    assert (payload["items"], payload["complete"]) == ([], False)
    await _nowhere(world, keys)


async def test_a_picture_whose_line_rests_on_a_closed_room_gets_what_was_never_sent(
    world: RoomsWorld,
) -> None:
    said = await world.send()
    await world.copies()
    keys = await _keys(world)
    rests = Lineage.of({ROW: (from_room(":".join(ROOM)), from_room("signal:not-theirs"))})
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == said).values(
            lineage=rests.to_json()))
    assert await world.items() == []
    await _nowhere(world, keys)


async def test_a_film_in_a_direct_room_is_its_holders_to_play(world: RoomsWorld) -> None:
    await world.send(FILM, by="cy", room=DIRECT["cy"], kind="video/mp4")
    [item] = await world.items()
    full = (await world.one(item["id"]))["payload"]["full"]
    assert (await world.bytes(full["key"]))[:2] == (200, FILM)


async def test_somebody_who_views_no_group_room_sees_none_of_its_pictures(
    world: RoomsWorld,
) -> None:
    await world.post("dinner")
    await world.send()
    await world.send(by="cy", room=DIRECT["cy"], ago=2)
    world.scopes["cy"] = replace(
        scopes(), units=frozenset({FRIENDS}), direct_units=frozenset({FRIENDS}))
    # A post is told to those of the unit's rooms, and is no secret from anybody in one.
    assert [i["source"]["kind"] for i in await world.items()] == ["direct"]


async def test_who_may_not_view_the_room_gets_what_was_never_sent(world: RoomsWorld) -> None:
    await world.send()
    await world.copies()
    keys = await _keys(world)
    # In the unit, but not in that room; then in no room of the unit at all.
    elsewhere = replace(scopes(), units=frozenset({FRIENDS}), rooms=frozenset({("signal", "x")}))
    for lost in (elsewhere, scopes(FAMILY)):
        world.scopes["cy"] = lost
        await _nowhere(world, keys)
    assert told(await world.list()) == told(await world.list(unit="unknown"))


async def test_a_picture_said_of_somebody_before_they_joined_is_closed_to_them(
    world: RoomsWorld,
) -> None:
    said = await world.send(reading="a generated harbour")
    await world.copies()
    keys, others = await _keys(world), await _keys(world, "ada")
    async with world.engine.connect() as conn:
        record = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == said))

    async def links(unit: str) -> tuple[AcquaintanceLink, ...]:
        return (AcquaintanceLink("entity:cy", frozenset({"cy"}), records=frozenset({record})),
                ) if unit == FRIENDS else ()

    world.access.acquaintance_links = links
    await _nowhere(world, keys)
    assert await world.items() == []
    assert await _keys(world, "ada") == others
    await world.send(ago=2)
    assert len(await world.items()) == 1, "what nobody said of them is shown"

    async def down(_: str) -> tuple[AcquaintanceLink, ...]:
        raise OSError("down")

    world.access.acquaintance_links = down
    assert (await world.list())["outcome"] == "unavailable"
    assert (await world.one(keys["id"]))["outcome"] == "unavailable"


async def test_a_room_lost_while_it_was_read_gives_nothing(world: RoomsWorld) -> None:
    await world.send()
    await world.copies()
    keys = await _keys(world)

    last = 0

    async def lose(asked: int) -> None:
        if asked == last:  # The last question of the read, before its answer is released.
            world.scopes["cy"] = scopes(FAMILY)

    # The list asks about the posts in between, twice as well.
    for path, last in (("media?unit=friends", 3), (f"media/{keys['id']}", 1),
                       (f"media/{keys['id']}/marks", 1), (f"blobs/{keys['small']}", 1),
                       (f"blobs/{keys['full']}", 1)):
        world.scopes["cy"], world.asked, world.on_ask = scopes(FRIENDS), 0, lose
        response = await world.http.get(f"/v1/files/{path}", **world._as("cy"))
        body = await response.json()
        assert (response.status, body["outcome"], body["payload"]) == (503, "unavailable", None)
        assert world.asked == last + 1


ENDS = ("removed", "hidden", "forgotten", "expired", "revoked")


@pytest.mark.parametrize("end", ENDS)
async def test_a_picture_that_goes_answers_like_one_never_sent_and_loses_its_copy(
    world: RoomsWorld, end: str,
) -> None:
    empty = told(await world.list())
    message = await world.send()
    await world.copies()
    keys = await _keys(world)
    [copy] = (await world.small()).values()
    await getattr(world, end)(message)
    assert told(await world.list()) == empty
    await _nowhere(world, keys)
    await world.copies()
    await world.hours_later()
    await world.copies()
    assert await world.small() == {}
    assert await world.blobs.get(key=copy.small_sha256) is None


@pytest.mark.parametrize(("room", "raw"), [
    (ROOM, {"dataMessage": {"expiresInSeconds": 60}}), (ROOM, {"dataMessage": {"viewOnce": True}}),
    (WHATSAPP, {"disappearing": True, "view_once": False}),
    (WHATSAPP, {"disappearing": False, "view_once": True}),
    (WHATSAPP, {"id": "from before the bridge said so"}),
    (("instagram", ROOM[1]), {"media": [{"one_time": True}]}),
])
async def test_what_was_meant_to_vanish_is_in_nobodys_gallery(
    world: RoomsWorld, room: tuple[str, str], raw: dict[str, Any],
) -> None:
    _view(world, room)
    await world.send(room=room, raw=raw)
    await world.copies()
    assert await world.items() == [] and await world.small() == {}
    await world.send(room=room, raw={"view_once": False})
    assert len(await world.items()) == 1


def _view(world: RoomsWorld, room: tuple[str, str]) -> None:
    """The viewer's unit holds `room` too."""
    seen = dict(scopes(FRIENDS).room_units) | {room: FRIENDS}
    world.scopes["cy"] = replace(world.scopes["cy"], rooms=frozenset(seen), room_units=seen)


@pytest.mark.parametrize("sent", [
    {"body": "[sticker {handle}]", "kind": "image/webp"}, {"role": "cover"},
    {"nora": True}, {"kind": "application/octet-stream"}, {"kind": "image/svg+xml"},
    {"kind": "application/octet-stream", "name": "a.jpg"},
], ids=["sticker", "cover", "hers", "untyped", "svg", "named-only"])
async def test_what_is_no_picture_somebody_sent_is_not_among_them(
    world: RoomsWorld, sent: dict[str, Any],
) -> None:
    await world.send(**sent)
    await world.copies()
    assert await world.items() == [] and await world.small() == {}


async def test_a_picture_taken_off_by_an_edit_is_gone_with_its_copy(world: RoomsWorld) -> None:
    _view(world, DISCORD)
    second = still(colour="navy")
    blob = MediaBlob(await world.blobs.put(data=second), "image/jpeg", len(second))
    message = await world.send(room=DISCORD, raw={"attachment_ids": ["1", "2"]}, more=(blob,))
    await world.copies()
    [_, kept] = await world.items()
    assert len(await world.small()) == 2
    await world.edit(message, {"attachment_ids": ["2"]}, DISCORD)
    assert [i["id"] for i in await world.items()] == [kept["id"]]
    await world.copies()
    await world.hours_later()
    await world.copies()
    assert list(await world.small()) == [blob.sha256]


async def test_a_film_in_a_shared_room_shows_no_bytes_of_its_own(world: RoomsWorld) -> None:
    # Also one its sender's app called a picture.
    for kind in ("video/mp4", "image/jpeg"):
        await world.send(FILM + kind.encode(), kind=kind)
    items = await world.items()
    assert {item["kind"] for item in items} == {"video", "picture"}
    for item in items:
        detail = (await world.one(item["id"]))["payload"]
        assert (detail["full"], detail["withheld"]) == (None, "may_tell_where")
        built = encode_cursor({**decode_cursor(item["id"]), "s": "full"})
        assert (await world.bytes(built))[0] == 404


def _noted(kind: str) -> bytes:
    out, image, exif = BytesIO(), Image.new("RGB", (40, 30), "olive"), Image.Exif()
    exif[0x010F] = "Generated Camera"
    exif.get_ifd(0x8825).update({1: "N", 2: (1.0, 2.0, 3.0)})
    if kind == "PNG-TEXT":  # As ImageMagick writes them, in the open.
        text = PngImagePlugin.PngInfo()
        text.add_text("exif:GPSLatitude", "1/1, 2/1, 3/1")
        image.save(out, format="PNG", pnginfo=text)
    elif kind == "PNG-XMP":
        text = PngImagePlugin.PngInfo()
        text.add_itxt("XML:com.adobe.xmp", "<generated/>")
        image.save(out, format="PNG", pnginfo=text)
    else:
        image.save(out, format=kind, exif=exif)
    return out.getvalue()


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "WEBP", "PNG-XMP", "PNG-TEXT"])
async def test_a_picture_that_still_says_where_it_was_taken_is_not_sent_whole(
    world: RoomsWorld, kind: str,
) -> None:
    media_type = f"image/{kind.split('-')[0].lower()}"
    await world.send(_noted(kind), kind=media_type, ago=1)
    await world.send(still(kind=kind.split("-")[0]), kind=media_type, ago=2)
    await world.copies()
    for item, noted in zip(await world.items(), (True, False), strict=True):
        detail = (await world.one(item["id"]))["payload"]
        assert (detail["full"] is None, detail["withheld"]) == (
            noted, "may_tell_where" if noted else None)
        # The key is not offered, and is refused when somebody builds it.
        built = encode_cursor({**decode_cursor(item["id"]), "s": "full"})
        assert (await world.bytes(built))[0] == (404 if noted else 200)
        assert (await world.bytes(item["small"]["key"]))[0] == 200


async def test_a_store_that_is_down_leaves_what_is_known_of_a_picture(
    world: RoomsWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await world.send(_noted("JPEG"), reading="A generated square.")
    [item] = await world.items()

    async def down(*, key: str) -> Any:
        raise OSError

    monkeypatch.setattr(world.blobs, "open", down)
    found = await world.one(item["id"])
    detail = found["payload"]
    assert (found["from"]["complete"], detail["reading"]) == (False, "A generated square.")
    # Nobody could look for notes, so nothing is said of them, and no byte is given either.
    assert detail["withheld"] is None
    assert (await world.bytes(detail["full"]["key"]))[0] == 503


async def test_the_store_is_told_when_whoever_opened_a_picture_moved_on(
    world: RoomsWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    await world.send()
    [item] = await world.items()
    asked, ended, there = asyncio.Event(), asyncio.Event(), []

    async def slow(*, key: str) -> Any:
        is_there = asker_is_there.get()
        there.append(is_there())
        asked.set()
        try:
            await asyncio.Event().wait()
        finally:
            there.append(is_there())
            ended.set()

    monkeypatch.setattr(world.blobs, "open", slow)
    opening = asyncio.create_task(world.one(item["id"]))
    async with asyncio.timeout(10):  # a guard against a hang, not a bar
        await asked.wait()
        opening.cancel()
        await ended.wait()
    assert there == [True, False]


async def test_a_copy_stays_while_a_post_or_a_room_still_shows_the_picture(
    world: RoomsWorld,
) -> None:
    data = still(colour="purple")
    await world.post("dinner", "bea", data, ago=2)
    messages = [await world.send(data, ago=ago) for ago in (1, 3)]
    await world.copies()
    assert len(await world.items()) == 3 and len(await world.small()) == 1
    for message in messages:
        await world.expired(message)
        await world.copies()
        assert all(item["small"] for item in await world.items())
    await world.world.store.record_state(
        network="instagram", item_id="dinner", state="gone", reason="generated")
    await world.copies()
    [copy] = (await world.small()).values()
    assert await world.items() == [] and copy.state == "going"


async def _published(world: RoomsWorld, heard: _Heard) -> list[Change]:
    marker = media_lost("marker")
    async with world.engine.begin() as conn:
        await publish(conn, marker)
    seen = []
    while (change := await asyncio.wait_for(heard.changes.get(), 15)) != marker:
        seen.append(change)
    return [change for change in seen if "media" in change.collections]


def _told(*scope: str, lost: bool = False) -> Change:
    return Change(ContractName.FILES, ("media",), scope,
                  ChangeKind.ACCESS_CHANGED if lost else ChangeKind.CONTENT_CHANGED)


async def test_a_picture_tells_its_room_or_its_holder_and_no_unit(
    world: RoomsWorld, heard: _Heard,
) -> None:
    message = await world.send()
    await world.send(by="cy", room=DIRECT["cy"])
    assert await _published(world, heard) == [_told(FRIENDS, *ROOM), _told(FRIENDS, "cy")]
    await world.copies()
    assert await _published(world, heard) == [_told(FRIENDS, "cy"), _told(FRIENDS, *ROOM)]
    await world.hidden(message)
    assert await _published(world, heard) == [_told(FRIENDS, *ROOM, lost=True)]
    for quiet in ({"nora": True}, {"role": "cover"}, {"body": "[sticker {handle}]"}):
        await world.send(**quiet)
    assert await _published(world, heard) == []


async def test_one_odd_row_takes_nothing_else_away(world: RoomsWorld) -> None:
    odd, _ = await world.send(ago=1), await world.send(ago=2)
    async with world.engine.begin() as conn:
        await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == odd).values(
            media_json='[{"sha256": "none", "media_type": "image/jpeg", "size": "many"}]'))
    payload = (await world.list())["payload"]
    assert (len(payload["items"]), payload["complete"]) == (1, False)
    await world.copies()
    assert len(await world.small()) == 1
