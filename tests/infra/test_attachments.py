"""The files people sent, on real Postgres and through the public door: who is shown which, and
that what somebody may not see answers like what was never sent, in the list, the item and the
bytes. Messages are recorded by the store that ingest writes through; every value is generated."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door
from nora.app.documents_service import primary_room, room_label
from nora.domain.api import ContractName, NamedRoom, decode_cursor, encode_cursor
from nora.domain.authentication import PersonSession
from nora.domain.blobs import PIECE_BYTES
from nora.domain.changes import Change, ChangeKind, export_change, media_lost
from nora.domain.computer_exports import ComputerExport
from nora.domain.managed import PersonLifecycle, check_unavailable
from nora.domain.media import MediaBlob
from nora.domain.models import DeliveryStatus, NormalizedMessage
from nora.infra.sql.changes import publish
from nora.infra.sql.computer_exports import SqlComputerExportStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.schema import MESSAGES
from nora.media import attachment_blob_route, attachments_route, attachments_view
from nora.media import wire as media_wire
from nora.media.app.attachment_notices import AttachmentsView
from nora.memory import ReleaseGuard, wire
from nora.memory.domain.holding_notices import HoldingsView
from nora.memory.domain.member_scope import MemberScope
from nora.obs.metrics import Metrics
from nora.people import ViewerScopes
from nora.testing import FakeBlobStore
from nora.testing.session_authority import FakeSessionAuthority
from tests.infra.managed_member_access import managed_member_access
from tests.infra.test_direct_transcript import file_world, record_store
from tests.infra.test_gallery_names import _Heard
from tests.infra.test_gallery_names import heard as heard

PDF = b"%PDF-1.7\n" + b"generated " * 9
HTML = b"<!doctype html><script>alert('generated')</script>"
SVG = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
JPEG = b"\xff\xd8\xff\xe1" + b"generated" * 5
OPAQUE = "application/octet-stream"
#: One id on two platforms, and a room with a second address.
SIGNAL, TELEGRAM = ("signal", "SAME"), ("telegram", "SAME")
MOVED, MOVED_NOW = ("telegram", "-100"), ("telegram", "-200")
ELSEWHERE = ("signal", "ELSEWHERE")
DISCORD, WHATSAPP, INSTAGRAM = (("discord", "7/8"), ("whatsapp", "8@g.us"), ("instagram", "9"))
ADA_DIRECT, BEN_DIRECT = ("signal", "+85200000001"), ("signal", "+85200000002")

POLICY = """
default = "deny"
[dm]
persons = ["p1", "p2"]
[units.u1]
workspace = "default"
primary = true
[units.u2]
workspace = "default"
""" + "".join(f"""
[[conversations]]
platform = "{platform}"
id = "{room}"
also_ids = {json.dumps(also)}
label = "{label}"
persons = ["p1", "p2"]
unit = "{unit}"
""" for (platform, room), also, label, unit in (
    (SIGNAL, [], "On Signal", "u1"), (TELEGRAM, [], "On Telegram", "u1"),
    (MOVED, [MOVED_NOW[1]], "Moved", "u1"), (ELSEWHERE, [], "Elsewhere", "u2"),
    (DISCORD, [], "On Discord", "u1"), (WHATSAPP, [], "On WhatsApp", "u1"),
    (INSTAGRAM, [], "On Instagram", "u1"),
))
IDENTITY = """
[persons.p1]
name = "Ada"
[[persons.p1.signal]]
phone = "+85200000001"
[persons.p2]
name = "Ben"
[[persons.p2.signal]]
phone = "+85200000002"
"""


def scopes(*rooms: tuple[str, str], direct: tuple[str, ...] = ("u1",)) -> ViewerScopes:
    units = {room: "u2" if room == ELSEWHERE else "u1" for room in rooms}
    return ViewerScopes(
        units=frozenset({*units.values(), *direct}), rooms=frozenset(rooms),
        direct_units=frozenset(direct), room_units=MappingProxyType(units))


@dataclass
class World:
    engine: Any
    records: Any
    bindings: Any
    rooms: Callable[[str, str], str]
    unowned: Any = None
    blobs: FakeBlobStore = field(default_factory=FakeBlobStore)
    scopes: dict[str, Any] = field(default_factory=dict)
    #: Run at each question about access, given how many were asked before it.
    on_ask: Any = None
    asked: int = 0
    http: Any = None
    now: datetime = field(default_factory=lambda: datetime.now(UTC).replace(microsecond=0))

    async def ask(self, viewer: str) -> Any:
        if self.on_ask is not None:
            await self.on_ask(self.asked)
        self.asked += 1
        return self.scopes[viewer]

    async def send(
        self, room: tuple[str, str], data: bytes = PDF, *, name: str | None = "plan.pdf",
        kind: str = "application/pdf", by: str | None = "p2", ago: float = 60,
        dm: bool = False, records: Any = None, nora: bool = False, more: tuple[Any, ...] = (),
        raw: dict[str, Any] | None = None,
    ) -> int:
        """Record a message that carries a file, as ingest does; its id."""
        sha = await self.blobs.put(data=data)
        at = self.now - timedelta(seconds=ago)
        return await (records or self.records).append(
            message=NormalizedMessage(
                room[0], room[1], "dm" if dm else "group", room[1] if dm else f"sender-{by}",
                None, int(at.timestamp() * 1000), "[document]", raw or {},
                admitted_unit="u1" if dm else None,  # Admission places a direct line.
                media_blobs=(MediaBlob(sha, kind, len(data), name), *more)),
            person_id=by, is_nora=nora, delivery_status=DeliveryStatus.SENT)

    async def edit(
        self, message: int, raw: dict[str, Any], room: tuple[str, str] = SIGNAL,
    ) -> None:
        await self.records.append_edit(message_id=message, message=NormalizedMessage(
            *room, "group", "sender-p2", None, int(self.now.timestamp() * 1000), "new words",
            raw))

    async def store(self, message: int, **columns: Any) -> None:
        """What an older version, or a fault, may have left in a row."""
        async with self.engine.begin() as conn:
            await conn.execute(sa.update(MESSAGES).where(MESSAGES.c.id == message).values(columns))

    async def get(self, path: str, viewer: str) -> Any:
        return await self.http.get(path, headers={"Authorization": f"Bearer token-{viewer}"})

    async def list(self, viewer: str = "p1", unit: str = "u1", **query: Any) -> Any:
        response = await self.http.get(
            "/v1/files/attachments", params={"unit": unit, **query},
            headers={"Authorization": f"Bearer token-{viewer}"})
        return await response.json()

    async def items(self, viewer: str = "p1", unit: str = "u1", **query: Any) -> list[Any]:
        body = await self.list(viewer, unit, **query)
        assert body["outcome"] == "ok", body
        return body["payload"]["items"]

    async def one(self, key: str, viewer: str = "p1") -> Any:
        return await (await self.get(f"/v1/files/attachments/{key}", viewer)).json()

    async def bytes(self, key: str, viewer: str = "p1") -> tuple[int, bytes, Any]:
        response = await self.get(f"/v1/files/blobs/{key}", viewer)
        return response.status, await response.read(), response.headers

    async def keys(self, viewer: str = "p1", **query: Any) -> tuple[str, str]:
        """The id and the blob key of the one file the viewer is shown, which can be read."""
        [item] = await self.items(viewer, **query)
        assert (await self.one(item["id"], viewer))["payload"] == item
        assert (await self.bytes(item["blob"]["key"], viewer))[0] == 200
        return item["id"], item["blob"]["key"]

    async def nowhere(self, keys: tuple[str, str], viewer: str = "p1") -> None:
        """The item and its bytes answer exactly as those of a file nobody ever sent."""
        never = [encode_cursor({**decode_cursor(key), "a": "0" * 64}) for key in keys]
        found, none = await self.one(keys[0], viewer), await self.one(never[0], viewer)
        assert told(found) == told(none) and found["outcome"] == "nothing_found"
        (status, body, _), (missing, other, _) = [
            await self.bytes(key, viewer) for key in (keys[1], never[1])]
        assert status == missing == 404
        assert told(json.loads(body)) == told(json.loads(other))


def told(body: Any) -> str:
    """The whole answer but when it was given and its trace."""
    return json.dumps({k: v for k, v in body.items() if k not in ("when", "trace")})


@pytest.fixture
async def world(clean_pg_url: str, tmp_path: Path, aiohttp_client: Any) -> AsyncIterator[World]:
    engine = create_sql_engine(clean_pg_url)
    policy, access = file_world(tmp_path, POLICY, IDENTITY)
    bindings, managed = managed_member_access(access.persons_view())
    for person, name in (("p1", "Ada"), ("p2", "Ben")):
        bindings.people[person] = replace(bindings.people[person], display_name=name)
    found = World(engine, record_store(engine, (policy, access)), bindings,
                  lambda *room: NamedRoom.of(room, None, partial(primary_room, policy)).id)
    found.unowned = record_store(engine, (policy, access), owned=False)
    found.scopes = {person: scopes(SIGNAL, TELEGRAM, MOVED, MOVED_NOW) for person in ("p1", "p2")}
    reads = media_wire.attachments(
        engine, rooms=found.ask, ids=managed.identity_ids, blobs=found.blobs,
        people=ReleaseGuard(source="files.attachments", bindings=bindings,
                            screen=lambda text: None).active_people,
        primary_room=partial(primary_room, policy), room_label=partial(room_label, policy),
        screen=lambda text: "refused" if "unsayable" in text else None)
    sessions = FakeSessionAuthority()
    now = datetime.now(UTC)
    for person in ("p1", "p2"):
        sessions.mint(f"token-{person}", PersonSession(
            session_id=f"sess-{person}", external_id=person, authenticated_at=now,
            expires_at=now + timedelta(days=1), methods=("code",)))
    found.http = await aiohttp_client(build_public_door(
        routes=(attachments_route(reads),), blobs=(attachment_blob_route(reads),),
        metrics=Metrics(), bindings=bindings, sessions=sessions))
    try:
        yield found
    finally:
        await engine.dispose()


async def test_a_sent_file_is_listed_opened_and_downloaded_a_part_at_a_time(world: World) -> None:
    await world.send(SIGNAL)
    [item] = await world.items()
    assert item == {
        "id": item["id"], "name": "plan.pdf",
        "blob": {"key": item["blob"]["key"], "hash": hashlib.sha256(PDF).hexdigest(),
                 "media_type": "application/pdf", "size": len(PDF)},
        "sent_at": (world.now - timedelta(seconds=60)).isoformat().replace("+00:00", "Z"),
        "sent_by": {"id": "p2", "name": "Ben"},
        "source": {"kind": "room", "room": {"id": world.rooms(*SIGNAL), "name": "On Signal"}},
    }
    assert (await world.one(item["id"]))["payload"] == item
    status, body, headers = await world.bytes(item["blob"]["key"])
    assert (status, body, headers["Content-Type"]) == (200, PDF, "application/pdf")
    assert headers["Content-Disposition"] == 'attachment; filename="plan.pdf"'
    part = await world.http.get(
        f"/v1/files/blobs/{item['blob']['key']}",
        headers={"Authorization": "Bearer token-p1", "Range": "bytes=0-3"})
    assert (part.status, await part.read()) == (206, PDF[:4])


async def test_two_rooms_with_one_id_on_two_platforms_are_told_apart(world: World) -> None:
    await world.send(SIGNAL, name="signal.pdf")
    await world.send(TELEGRAM, PDF + b"t", name="telegram.pdf")
    assert {i["name"] for i in await world.items()} == {"signal.pdf", "telegram.pdf"}
    for room, name in ((SIGNAL, "signal.pdf"), (TELEGRAM, "telegram.pdf")):
        assert [i["name"] for i in await world.items(room=world.rooms(*room))] == [name]

    keys = await world.keys(room=world.rooms(*TELEGRAM))
    world.scopes["p1"] = scopes(SIGNAL)
    assert [i["name"] for i in await world.items()] == ["signal.pdf"]
    await world.nowhere(keys)


async def test_a_room_with_a_second_address_is_one_room(world: World) -> None:
    await world.send(MOVED, name="before.pdf", ago=90)
    await world.send(MOVED_NOW, PDF + b"2", name="after.pdf")
    assert world.rooms(*MOVED) == world.rooms(*MOVED_NOW)
    found = await world.items(room=world.rooms(*MOVED))
    assert [i["name"] for i in found] == ["after.pdf", "before.pdf"]


async def test_a_direct_rooms_file_is_its_holders_alone(world: World) -> None:
    empty = told(await world.list("p2"))
    await world.send(ADA_DIRECT, by="p1", dm=True)
    keys = await world.keys("p1")
    [item] = await world.items("p1")
    assert item["source"] == {"kind": "direct"}
    assert ADA_DIRECT[1] not in json.dumps(await world.list("p1"))
    assert told(await world.list("p2")) == empty
    await world.nowhere(keys, "p2")

    # Even somebody whose access wrongly names the direct room as a group room.
    world.scopes["p2"] = scopes(SIGNAL, ADA_DIRECT)
    assert told(await world.list("p2")) == empty
    await world.nowhere(keys, "p2")

    # The holder, once they may no longer talk with her directly.
    world.scopes["p1"] = scopes(SIGNAL, direct=())
    assert await world.items("p1") == []
    await world.nowhere(keys, "p1")


async def test_a_direct_file_nobody_is_recorded_to_hold_is_missing_and_said_to_be(
    world: World,
) -> None:
    await world.send(ADA_DIRECT, by="p1", dm=True, records=world.unowned)
    for viewer, whole in (("p1", False), ("p2", True)):
        page = (await world.list(viewer))["payload"]
        assert (page["items"], page["complete"]) == ([], whole)


async def test_another_unit_is_apart_and_one_the_viewer_does_not_read_does_not_exist(
    world: World,
) -> None:
    await world.send(ELSEWHERE)
    assert told(await world.list(unit="u2")) == told(await world.list(unit="unknown"))
    assert (await world.list(unit="u2"))["outcome"] == "nothing_found"
    world.scopes["p2"] = scopes(SIGNAL, ELSEWHERE)
    [item] = await world.items("p2", "u2")
    assert await world.items("p2", "u1") == []
    # A room of the other unit is not one of this unit, whoever may view it.
    room = item["source"]["room"]["id"]
    assert (await world.list("p2", "u1", room=room))["outcome"] == "nothing_found"


async def test_a_room_lost_a_moment_ago_answers_like_one_that_does_not_exist(world: World) -> None:
    await world.send(SIGNAL)
    room = world.rooms(*SIGNAL)
    keys = await world.keys(room=room)
    world.scopes["p1"] = scopes(TELEGRAM)
    assert told(await world.list(room=room)) == told(await world.list(room="room:unknown"))
    assert (await world.list(room=room))["outcome"] == "nothing_found"
    assert await world.items() == []
    await world.nowhere(keys)


async def test_a_room_lost_while_it_was_read_gives_nothing(world: World) -> None:
    await world.send(SIGNAL)
    item, blob = await world.keys()

    async def lose(asked: int) -> None:
        if asked % 2:  # The second question of each read, before its answer is released.
            world.scopes["p1"] = scopes(TELEGRAM)

    for path in (f"attachments?unit=u1&room={world.rooms(*SIGNAL)}", "attachments?unit=u1",
                 f"attachments/{item}", f"blobs/{blob}"):
        world.scopes["p1"], world.asked, world.on_ask = scopes(SIGNAL, TELEGRAM), 0, lose
        response = await world.get(f"/v1/files/{path}", "p1")
        body = await response.json()
        assert (response.status, body["outcome"], body["payload"]) == (503, "unavailable", None)
        assert world.asked == 2, "access is asked once before and once after"


async def test_access_that_cannot_be_read_is_unavailable_and_never_empty(world: World) -> None:
    await world.send(SIGNAL)
    item, blob = await world.keys()
    world.scopes["p1"] = check_unavailable("generated")
    for path in ("attachments?unit=u1", f"attachments/{item}", f"blobs/{blob}"):
        response = await world.get(f"/v1/files/{path}", "p1")
        assert (response.status, (await response.json())["outcome"]) == (503, "unavailable")


async def _removed(world: World, message: int) -> None:
    await world.records.append_delete(message_id=message, person_id="p2", message=NormalizedMessage(
        *SIGNAL, "group", "sender-p2", None, int(world.now.timestamp() * 1000), "", {}))


async def _hidden(world: World, message: int) -> None:
    assert await world.records.hide_message(
        message_id=message, now_ms=int(world.now.timestamp() * 1000))


async def _forgotten(world: World, message: int) -> None:
    async with world.engine.connect() as conn:
        graph_id = await conn.scalar(sa.select(MESSAGES.c.graph_id).where(MESSAGES.c.id == message))
    await wire.memory_intake(world.engine, world.records._registration).forget(
        unit="u1", author="p2", targets=(graph_id,), at=datetime.now(UTC))


async def _expired(world: World, message: int) -> None:
    async with world.engine.begin() as conn:
        assert len(await tombstone_items(conn, MESSAGES, MESSAGES.c.id == message)) == 1


async def _revoked(world: World, message: int) -> None:
    [sha] = world.blobs.blobs
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id) "
            "VALUES ('u1', :sha, 'hide', '1')"), {"sha": sha})


@pytest.mark.parametrize("end", [_removed, _hidden, _forgotten, _expired, _revoked])
async def test_a_file_that_was_removed_or_expired_answers_like_one_never_sent(
    world: World, end: Callable[[World, int], Awaitable[None]],
) -> None:
    empty = told(await world.list())
    message = await world.send(SIGNAL)
    keys = await world.keys()
    await end(world, message)
    assert told(await world.list()) == empty
    await world.nowhere(keys)


async def test_a_file_removed_while_its_bytes_were_checked_is_not_sent(world: World) -> None:
    message = await world.send(SIGNAL)
    _, key = await world.keys()
    opened = world.blobs.open

    async def slow(*, key: str) -> Any:
        blob = await opened(key=key)
        await _hidden(world, message)
        return blob

    world.blobs.open = slow
    assert (await world.bytes(key))[0] == 404


async def test_bytes_that_are_gone_or_not_the_ones_named_are_not_sent(world: World) -> None:
    await world.send(SIGNAL)
    _, key = await world.keys()
    other = encode_cursor({**decode_cursor(key), "h": "0" * 64})
    assert (await world.bytes(other))[0] == 404
    world.blobs.blobs.clear()
    assert (await world.bytes(key))[0] == 404


@pytest.mark.parametrize(("data", "name", "kind"), [
    (HTML, "page.html", "text/html"), (SVG, "drawing.svg", "image/svg+xml"),
    (HTML, "looks-safe.pdf", "application/pdf"), (SVG, "looks-safe.png.txt", "text/plain"),
])
async def test_a_page_or_an_svg_only_leaves_as_a_download_without_a_type(
    world: World, data: bytes, name: str, kind: str,
) -> None:
    await world.send(SIGNAL, data, name=name, kind=kind)
    [item] = await world.items()
    assert (item["name"], item["blob"]["media_type"]) == (name, kind)
    status, body, headers = await world.bytes(item["blob"]["key"])
    assert (status, body, headers["Content-Type"]) == (200, data, OPAQUE)
    assert headers["Content-Disposition"] == f'attachment; filename="{name}"'
    assert headers["X-Content-Type-Options"] == "nosniff"


async def test_pictures_and_videos_are_left_out_and_a_disguised_one_is_not_sent(
    world: World,
) -> None:
    for data, name, kind in ((JPEG, "a.jpg", "image/jpeg"), (JPEG + b"1", None, "video/mp4"),
                             (JPEG + b"2", "B.HEIC", OPAQUE), (JPEG + b"3", "c.mov", "")):
        await world.send(SIGNAL, data, name=name, kind=kind)
    assert await world.items() == []
    await world.send(SIGNAL, JPEG + b"4", name="scan", kind=OPAQUE)
    [item] = await world.items()
    assert (await world.bytes(item["blob"]["key"]))[0] == 404


async def test_what_nora_sent_is_not_a_file_somebody_sent(world: World) -> None:
    await world.send(SIGNAL, nora=True, by=None)
    assert await world.items() == []


@pytest.mark.parametrize(("name", "shown"), [
    ("+852 0000 0009.vcf", None), ("unsayable.pdf", None), (None, None),
    ("+852_0000_0009.vcf", None), ("+852/00000009.vcf", None), ("+852\\0000 0009.vcf", None),
    ("+852 0000 0009/plan.pdf", None), ("2025.12.報告", "2025.12.報告"),
    ("../../etc/plan.pdf", "plan.pdf"), ("a\u202efdp.exe", "afdp.exe"), ("計劃.pdf", "計劃.pdf"),
])
async def test_a_name_is_shown_as_plain_text_and_never_with_a_number(
    world: World, name: str | None, shown: str | None,
) -> None:
    await world.send(SIGNAL, name=name)
    assert [i["name"] for i in await world.items()] == [shown]
    _, key = await world.keys()
    saved = (await world.bytes(key))[2]["Content-Disposition"]
    assert "0009" not in saved and "unsayable" not in saved
    # RFC 6266: the name in its own script, beside a plain one for who cannot read it.
    own = "; filename*=UTF-8''%E8%A8%88%E5%8A%83.pdf"
    assert (own in saved) is (shown == "計劃.pdf"), saved


@pytest.mark.parametrize(("kind", "shown"), [
    ("Text/Plain; charset=utf-8", "text/plain"), ("image/svg+xml", "image/svg+xml"),
    ("text/+852 0000 0009 \u202e", ""), ("text/x+85200000009", ""), ("words", ""),
    ("text/" + "x" * 200, ""), ("", ""),
])
async def test_the_declared_type_is_a_plain_type_or_nothing(
    world: World, kind: str, shown: str,
) -> None:
    await world.send(SIGNAL, kind=kind)
    assert [i["blob"]["media_type"] for i in await world.items()] == [shown]


def _signal(kind: str = "dataMessage", **data: Any) -> dict[str, Any]:
    """An envelope as signal-cli gives it over its socket."""
    sent: dict[str, Any] = {"timestamp": 1, "expiresInSeconds": 0, **data}
    return {"method": "receive", "params": {"envelope": {
        "source": "generated",
        kind: sent if kind == "dataMessage" else {"dataMessage": sent}}}}


@pytest.mark.parametrize("raw", [
    _signal(expiresInSeconds=3600), _signal(viewOnce=True), {"disappearing": True},
    {"view_once": True}, {"media": {"kind": "one_time", "one_time": True}},
])
async def test_a_file_its_sender_meant_to_vanish_is_not_shown_and_nobody_is_told(
    world: World, heard: _Heard, raw: dict[str, Any],
) -> None:
    message = await world.send(SIGNAL)
    keys = await world.keys()
    empty = told(await world.list("p1", room=world.rooms(*TELEGRAM)))
    await world.store(message, raw_json=json.dumps(raw))
    assert told(await world.list("p1", room=world.rooms(*SIGNAL))) == empty
    await world.nowhere(keys)
    await _published(world, heard)
    await world.send(SIGNAL, PDF + b"2", raw=raw)
    assert await world.items() == [] and await _published(world, heard) == []


@pytest.mark.parametrize("raw", [
    _signal(viewOnce=False), {"disappearing": False, "view_once": False},
    {"type": "message", "media": []},  # The WhatsApp bridge's, from before it said.
])
async def test_a_file_of_a_message_that_stays_is_shown(world: World, raw: dict[str, Any]) -> None:
    await world.send(SIGNAL, raw=raw)
    await world.keys()


def _ids(*ids: int) -> dict[str, Any]:
    return {"attachment_ids": list(ids), "sticker_ids": []}


@pytest.mark.parametrize(("sent", "edited", "left", "complete"), [
    (_ids(1, 2), _ids(1, 2), ["first", "second"], True),
    (_ids(1, 2), _ids(2), ["second"], True),
    (_ids(1, 2), _ids(2, 3), ["second"], True),
    (_ids(1, 2), _ids(), [], True),
    ({}, _ids(), [], True),
    (_ids(1, 2, 3), _ids(1, 2), [], False),  # One was never held: nobody knows which.
    ({}, _ids(1), [], False),
    (_ids(1, 2), {}, [], False),
])
async def test_a_file_its_sender_took_off_by_an_edit_is_gone(
    world: World, heard: _Heard, sent: dict[str, Any], edited: dict[str, Any], left: list[str],
    complete: bool,
) -> None:
    second = MediaBlob(await world.blobs.put(data=b"second"), "text/plain", 6, "second")
    world.scopes["p1"] = scopes(DISCORD)
    message = await world.send(DISCORD, name="first", more=(second,), raw=sent)
    before = {i["name"]: (i["id"], i["blob"]["key"]) for i in await world.items()}
    await _published(world, heard)
    await world.edit(message, _ids(), DISCORD)  # Only the newest edit counts.
    await world.edit(message, edited, DISCORD)
    page = (await world.list())["payload"]
    assert ([i["name"] for i in page["items"]], page["complete"]) == (left, complete)
    for name in set(before) - set(left):
        await world.nowhere(before[name])
    assert set(await _published(world, heard)) == {_change("u1", *DISCORD, lost=True)}


@pytest.mark.parametrize(("room", "sent", "edited"), [
    (SIGNAL, _signal(attachments=[{"id": "a"}]), _signal("editMessage")),
    (SIGNAL, _signal(attachments=[{"id": "a"}]), _signal("editMessage", attachments=[{"id": "b"}])),
    (WHATSAPP, {"media": [{"kind": "document"}]}, {"edit_of": "M1", "media": []}),
    (INSTAGRAM, {"media": {"kind": "file"}}, {"kind": "edit", "text": "new words"}),
])
async def test_an_edit_of_the_words_alone_leaves_the_file_where_it_was(
    world: World, room: tuple[str, str], sent: dict[str, Any], edited: dict[str, Any],
) -> None:
    world.scopes["p1"] = scopes(room)
    message = await world.send(room, raw=sent)
    keys = await world.keys()
    await world.edit(message, edited, room)
    page = (await world.list())["payload"]
    assert ([i["name"] for i in page["items"]], page["complete"]) == (["plan.pdf"], True)
    assert await world.keys() == keys


@pytest.mark.parametrize(("name", "kind"), [
    ("a\x00b.pdf", "application/pdf"), ("a\ud800b.pdf", "application/pdf"), ("ab.pdf", "text/\x00"),
])
async def test_a_name_the_database_cannot_read_is_recorded_without_it(
    world: World, name: str, kind: str,
) -> None:
    await world.send(SIGNAL, name=name, kind=kind, raw={"name": "a\x00\x00b", "word": "\\u0000"})
    page = (await world.list())["payload"]
    assert ([i["name"] for i in page["items"]], page["complete"]) == (["ab.pdf"], True)
    async with world.engine.connect() as conn:
        raw = json.loads(await conn.scalar(sa.select(MESSAGES.c.raw_json)) or "")
    assert (raw["name"], raw["word"]) == ("ab", "\\u0000")


@pytest.mark.parametrize("columns", [
    {"media_json": '[{"sha256": "' + "0" * 64 + '", "size": 1, "filename": "a\\u0000"}]'},
    {"media_json": "not json"}, {"media_json": '{"sha256": 1}'}, {"media_json": "[7]"},
    {"media_json": '[{"sha256": "' + "0" * 64 + '", "size": "many"}]'},
    {"raw_json": '{"name": "a\\u0000"}'}, {"raw_json": None}, {"ts": 2**63 - 1},
])
async def test_a_row_that_cannot_be_read_is_said_to_be_missing_and_takes_nothing_with_it(
    world: World, columns: dict[str, Any],
) -> None:
    odd = await world.send(SIGNAL, name="odd.pdf", ago=60)
    [item] = await world.items()
    await world.store(odd, **columns)
    await world.send(TELEGRAM, PDF + b"2", name="fine.pdf", ago=90)
    pages, cursor = [], None
    while not pages or cursor:
        page = (await world.list(limit=1, **({"cursor": cursor} if cursor else {})))["payload"]
        pages.append(([i["name"] for i in page["items"]], page["complete"]))
        cursor = page["next_cursor"]
    assert pages == [([], False), (["fine.pdf"], True)]
    assert (await world.one(item["id"]))["outcome"] == "nothing_found"


async def test_no_id_tells_the_number_of_a_row_and_a_made_up_one_finds_nothing(
    world: World,
) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "SELECT setval(pg_get_serial_sequence('messages', 'id'), 700000)"))
    message = await world.send(SIGNAL, name="1", ago=10)
    assert message > 700_000
    await world.send(SIGNAL, PDF + b"2", name="2", ago=20)
    page = (await world.list(limit=1))["payload"]
    [item] = page["items"]
    for key in (item["id"], item["blob"]["key"], page["next_cursor"]):
        assert str(message) not in json.dumps(decode_cursor(key))
    assert len(item["id"]) <= 128
    for made_up in ({"a": 2**62}, {"a": 1}, {"a": "x"}, {"n": 2**31}, {"n": 2**80}, {"n": 0}):
        for path in ("attachments", "blobs"):
            key = item["id"] if path == "attachments" else item["blob"]["key"]
            made = encode_cursor({**decode_cursor(key), **made_up})
            answer = await (await world.get(f"/v1/files/{path}/{made}", "p1")).json()
            assert answer["outcome"] == "nothing_found", (made_up, path)


async def test_a_message_is_recorded_though_nobody_could_be_told(
    world: World, heard: _Heard, monkeypatch: pytest.MonkeyPatch, caplog: Any,
) -> None:
    async def broken(conn: Any, _change: Any) -> None:
        await conn.execute(sa.text("SELECT 'generated words' / 0"))

    monkeypatch.setattr("nora.infra.sql.attachment_notices.publish", broken)
    message = await world.send(SIGNAL)
    assert [i["name"] for i in await world.items()] == ["plan.pdf"]
    await world.edit(message, {})
    await _removed(world, message)
    assert await world.items() == []
    assert "no word of a changed file" in caplog.text and "generated words" not in caplog.text


@pytest.mark.parametrize(("tracks", "status"), [((b"soun",), 200), ((b"soun", b"vide"), 404)])
async def test_a_film_called_sound_is_not_sent_and_a_recording_is(
    world: World, tracks: tuple[bytes, ...], status: int,
) -> None:
    data = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 12 + b"".join(
        b"\x00\x00\x00\x21hdlr" + b"\x00" * 8 + kind + b"\x00" * 13 for kind in tracks)
    # The last track's mark lies across the end of the first piece that is read.
    data = data[:24] + b"\x01" * (PIECE_BYTES - len(data) + 14) + data[24:]
    await world.send(SIGNAL, data, name="voice.m4a", kind="audio/mp4")
    [item] = await world.items()
    assert (await world.bytes(item["blob"]["key"]))[0] == status


async def test_a_sender_who_may_not_be_named_is_nobody(world: World) -> None:
    await world.send(SIGNAL, name="known.pdf", ago=30)
    await world.send(SIGNAL, PDF + b"2", name="unknown.pdf", by=None)
    world.bindings.people["p2"] = replace(
        world.bindings.people["p2"], lifecycle=PersonLifecycle.SUSPENDED)
    assert [i["sent_by"] for i in await world.items()] == [None, None]


async def test_a_walk_gives_every_file_once_newest_first(world: World) -> None:
    second = await world.blobs.put(data=b"second")
    await world.send(SIGNAL, name="1", ago=10)
    await world.send(TELEGRAM, name="2", ago=20,
                     more=(MediaBlob(second, "text/plain", 6, "3"),))
    await world.send(MOVED, name="4", ago=20)  # The same millisecond as the one before.
    await world.send(SIGNAL, name="5", ago=30)
    seen, cursor = [], None
    for _ in range(9):
        page = (await world.list(limit=1, **({"cursor": cursor} if cursor else {})))["payload"]
        assert (page["order"], page["complete"]) == ("sent_at desc,id", True)
        seen += [i["name"] for i in page["items"]]
        if (cursor := page["next_cursor"]) is None:
            break
    # One message's files stay together, whichever of the two messages comes first.
    assert seen in (["1", "2", "3", "4", "5"], ["1", "4", "2", "3", "5"])
    first = (await world.list(limit=1))["payload"]["next_cursor"]
    refused = await world.get(f"/v1/files/attachments?unit=u2&cursor={first}", "p1")
    assert refused.status == 400


async def test_each_read_is_planned_for_its_own_reader(world: World) -> None:
    """A plan for any reader reads every message, and Postgres would turn to one by itself."""
    await world.send(SIGNAL)
    item, _ = await world.keys()
    modes: list[str] = []

    def before(conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if "jsonb_array_elements" in statement:
            modes.append(conn.exec_driver_sql("SHOW plan_cache_mode").scalar())

    sa.event.listen(world.engine.sync_engine, "before_cursor_execute", before)
    await world.items()
    await world.one(item)
    assert modes and set(modes) == {"force_custom_plan"}
    async with world.engine.connect() as conn:
        assert await conn.scalar(sa.text("SHOW plan_cache_mode")) == "auto"


# -- who is told ------------------------------------------------------------------------------


async def _published(
    world: World, heard: _Heard, collection: str = "attachments",
) -> list[Change]:
    """What was published of `collection` up to now; Postgres keeps commit order."""
    marker = media_lost("marker")
    async with world.engine.begin() as conn:
        await publish(conn, marker)
    seen = []
    while (change := await asyncio.wait_for(heard.changes.get(), 15)) != marker:
        seen.append(change)
    return [change for change in seen if change.collections == (collection,)]


def _change(*scope: str, lost: bool = False) -> Change:
    return Change(ContractName.FILES, ("attachments",), scope,
                  ChangeKind.ACCESS_CHANGED if lost else ChangeKind.CONTENT_CHANGED)


async def test_a_new_file_tells_its_room_or_its_holder_and_never_an_address(
    world: World, heard: _Heard,
) -> None:
    await world.send(SIGNAL)
    await world.send(ADA_DIRECT, by="p1", dm=True)
    assert await _published(world, heard) == [_change("u1", *SIGNAL), _change("u1", "p1")]
    await world.send(SIGNAL, JPEG, name="a.jpg", kind="image/jpeg")
    await world.send(SIGNAL, nora=True, by=None)
    await world.send(ADA_DIRECT, by="p1", dm=True, records=world.unowned)
    assert await _published(world, heard) == []


@pytest.mark.parametrize("end", [_removed, _hidden, _forgotten, _expired])
async def test_a_file_that_goes_tells_its_room_that_access_changed(
    world: World, heard: _Heard, end: Callable[[World, int], Awaitable[None]],
) -> None:
    message = await world.send(SIGNAL)
    await _published(world, heard)
    await end(world, message)
    assert set(await _published(world, heard)) == {_change("u1", *SIGNAL, lost=True)}


async def test_a_file_nora_made_tells_its_room_and_one_she_keeps_tells_nobody(
    world: World, heard: _Heard,
) -> None:
    exports = SqlComputerExportStore(world.engine)
    for destination in ("keep", "chat"):
        await exports.record(ComputerExport(
            id=uuid4(), created_at=world.now, platform=SIGNAL[0], conversation_id=SIGNAL[1],
            scope="ab" * 16, path="out/f.pdf", destination=destination, sha256="0" * 64,
            size_bytes=1, media_type="application/pdf", title="f", tag_id="t",
            operation_id=uuid4(), blob_key="0" * 64))
        assert await _published(world, heard, "exports") == (
            [export_change(*SIGNAL)] if destination == "chat" else [])


def test_only_who_may_see_a_room_or_holds_a_direct_one_is_told() -> None:
    def view(rooms: set[str], *, direct: bool, unit: str = "u1") -> AttachmentsView:
        return attachments_view(HoldingsView({unit: MemberScope(
            unit=unit, viewer="p1", viewer_ids=frozenset({"p1", "p1-before"}),
            rooms=frozenset(rooms), direct=direct,
            known={"telegram:-100": "telegram:-100", "telegram:-200": "telegram:-100",
                   "signal:SAME": "signal:SAME", "telegram:SAME": "telegram:SAME"})}))

    seen = view({"telegram:-100", "signal:SAME"}, direct=True)
    assert all(map(seen.sees, (
        _change("u1", *MOVED), _change("u1", *MOVED_NOW), _change("u1", *SIGNAL),
        _change("u1", "p1"), _change("u1", "p1-before"))))
    assert not any(map(seen.sees, (
        _change("u1", *TELEGRAM), _change("u2", *SIGNAL), _change("u1", "p2"),
        _change("u2", "p1"))))
    assert not view(set(), direct=False).sees(_change("u1", "p1"))
    for less in (view({"signal:SAME"}, direct=True),
                 view({"telegram:-100", "signal:SAME"}, direct=False)):
        assert less.lost_since(seen) and seen.gained_since(less)
        assert not seen.lost_since(less) and not less.gained_since(seen)
