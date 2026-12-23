"""Files in the portal's chat, through the real door and a real portal turn on real Postgres with a
scripted model (docs/design/web/chat.md «Pictures, files and voice»): sent in, taken by one
message, read by Nora as from any chat, and given back to the room's holder alone. Generated
placeholders."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from dataclasses import dataclass
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from PIL import Image

from nora.app.api import build_public_door, public_blobs, public_operations, public_routes
from nora.app.bridge_obligations import enqueue_portal_turn
from nora.conversation import LineFileReads, SqlOwedTurns, SqlPortalLines, holds_direct
from nora.conversation.adapters.tools import replies
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.ports import OutboundAttachment
from nora.infra.sql.schema import BRIDGE_WORK, MESSAGES
from nora.infra.sql.schema_file_uploads import FILE_UPLOADS
from nora.infra.sql.transcript_history import SqlTranscriptHistory
from nora.media.adapters.place_free import PlaceFreeBlobs
from nora.media.wire import lapsed_files, uploads
from nora.obs.metrics import Metrics
from nora.people import AuthorityService
from nora.testing import FakeBlobStore, FakeTranscriber
from nora.testing.documents import FakeDocumentStore
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.integration.portal_world import (
    OTHER,
    PERSON,
    UNIT,
    Custody,
    Echo,
    World,
    died,
    policy,
    portal_lines,
    process,
    turn_row,
)
from tests.integration.test_portal_reply import world as world
from tests.integration.test_portal_turn import GIF
from tests.web.test_intake_operations_v1 import _person

pytestmark = pytest.mark.integration

ORIGIN = "https://portal.example"
TOKENS = {who: f"synthetic-file-token-{n}" for n, who in enumerate((PERSON, OTHER))}
LIMIT = 40_000
WORDS = "Fixture words of a voice note"
CAMERA = b"FixtureCamera"
VOICE = b"OggS\x00\x02" + b"\x00" * 22 + b"OpusHead" + b"\x01" * 40
PAGE = b"<!DOCTYPE html><html><script>fixture()</script></html>"


def photo(colour: str = "red", *, size: tuple[int, int] = (40, 30)) -> bytes:
    """A photo that says which camera took it, as a phone's says where."""
    image, out = Image.new("RGB", size, colour), BytesIO()
    exif = Image.Exif()
    exif[0x010F] = CAMERA.decode()
    image.save(out, "JPEG", exif=exif)
    return out.getvalue()


def digest(data: bytes) -> str:
    return f"sha-256=:{base64.b64encode(hashlib.sha256(data).digest()).decode()}:"


@dataclass
class Door:
    world: World
    client: Any
    blobs: FakeBlobStore
    custody: Custody
    access: Any

    async def upload(self, data: Any, *, who: str = PERSON, key: str | None = None,
                     **headers: str) -> tuple[int, dict[str, Any], str]:
        key = key or str(uuid4())
        resp = await self.client.put(f"/v1/files/blobs/{key}", data=data, headers={
            "Authorization": f"Bearer {TOKENS[who]}",
            "Content-Digest": digest(data) if isinstance(data, bytes) else "", **headers})
        return resp.status, dict(await resp.json()), key

    async def held(self, data: bytes, who: str = PERSON) -> str:
        """The key of a file that was sent in."""
        status, body, key = await self.upload(data, who=who)
        assert (status, body["outcome"]) == (200, "ok"), body
        return key

    async def send(self, *files: dict[str, Any], text: str = "", who: str = PERSON,
                   op_id: str | None = None) -> tuple[int, dict[str, Any]]:
        body = {"id": op_id or str(uuid4()), "kind": "message", "text": text,
                "attachments": list(files)}
        resp = await self.client.post("/v1/intake/operations", data=json.dumps(body), headers={
            "Authorization": f"Bearer {TOKENS[who]}", "Content-Type": "application/json"})
        return resp.status, dict(await resp.json())

    async def lines(self, who: str = PERSON) -> list[dict[str, Any]]:
        """The person's portal lines, oldest first."""
        resp = await self.client.get("/v1/graph/messages?room=portal",
                                     headers={"Authorization": f"Bearer {TOKENS[who]}"})
        body = await resp.json()
        assert resp.status == 200, body
        return list(reversed(body["payload"]["items"]))

    async def fetch(self, key: str, who: str = PERSON) -> tuple[int, bytes, Any]:
        resp = await self.client.get(f"/v1/files/blobs/{key}",
                                     headers={"Authorization": f"Bearer {TOKENS[who]}"})
        return resp.status, await resp.read(), resp.headers

    async def count(self, table: sa.Table) -> int:
        async with self.world.engine.connect() as conn:
            return int(await conn.scalar(sa.select(sa.func.count()).select_from(table)))

    async def answered(self, model: Echo | None = None) -> Echo:
        """One Nora runs the next turn, and what she spawned to read is finished."""
        model = model or Echo(texts=("Fixture answer",))
        nora = process(self.world, model, custody=self.custody)
        try:
            assert await nora.run_next() is not None
            await settled(nora)
        finally:
            await nora.close()
        return model


async def settled(nora: Any) -> None:
    """What the process spawned has run to its end."""
    while pending := [task for task in nora.background._tasks if not task.done()]:
        await asyncio.wait(pending, timeout=5)


@pytest.fixture
async def door(world: World, aiohttp_client: Any) -> Door:
    bindings, sessions = FakeBindingStore(), FakeSessionAuthority()
    for who, token in TOKENS.items():
        await _person(bindings, sessions, who, token)
    blobs = FakeBlobStore()
    transcript = SqlTranscriptHistory(world.engine)
    built = Door(world, None, blobs, Custody(
        PlaceFreeBlobs(blobs), transcriber=FakeTranscriber(WORDS)), world.access())

    async def may_send(person: str) -> bool:
        return await holds_direct(built.access, UNIT, person)

    async def owe_turn(conn: Any, message: Any, row_id: int) -> None:
        await enqueue_portal_turn(conn, message, row_id, store=world.bridge)

    class Asked:
        """Access as it stands now: a test may take `direct` away."""

        def __getattr__(self, name: str) -> Any:
            return getattr(built.access, name)

    taken = uploads(world.engine, blobs=blobs, may_send=may_send, max_bytes=LIMIT)
    people = {"direct_access": Asked(), "primary_unit": lambda: UNIT, "transcript": transcript,
              "screen": lambda _text: None}
    topology = FakeTopologySource()
    app = build_public_door(
        routes=public_routes(bindings=bindings, sessions=sessions,
                             owed_turns=SqlOwedTurns(world.engine), **people),
        operations=public_operations(
            portal_lines=SqlPortalLines(records=world.record_store(), owe_turn=owe_turn,
                                        take_files=taken.take),
            portal_answered=True, sent_files=taken.sent, **people),
        blobs=public_blobs(
            bindings=bindings, documents=FakeDocumentStore(), topology=topology,
            authority=AuthorityService(bindings, FakeStatementRecord(), FakeGrantStore(),
                                       topology),
            blobs=blobs, uploads=taken, line_files=LineFileReads(
                access=Asked(), primary_unit=lambda: UNIT, rows=transcript,
                screen=lambda _text: None, blobs=blobs)),
        metrics=Metrics(), bindings=bindings, sessions=sessions, portal_origin=ORIGIN,
    )
    built.client = await aiohttp_client(app)
    return built


# --- sent in, sent, read and given back --------------------------------------


async def test_a_picture_is_sent_read_by_nora_and_given_back_whole(door: Door) -> None:
    data = photo()
    status, body, key = await door.upload(data)
    assert (status, body["payload"]) == (200, {
        "key": key, "hash": hashlib.sha256(data).hexdigest(), "media_type": "image/jpeg",
        "size": len(data), "width": 40, "height": 30})
    taken = body["payload"]

    status, body = await door.send({"key": key, "name": "fixture.jpg"}, text="Fixture look")
    assert (status, body["outcome"]) == (200, "complete"), body
    model = await door.answered()

    [line, hers] = await door.lines()
    assert (line["text"], hers["text"]) == ("Fixture look", "Fixture answer")
    [shown] = line["attachments"]
    assert (shown["kind"], shown["name"]) == ("image", "fixture.jpg")
    assert {**shown["blob"], "key": key} == taken
    # Nora read it as any chat's picture: the same reader, once, and her turn names it.
    assert door.custody.eyes.labels == ["image"]
    assert f"[image {shown['blob']['hash'][:6]}" in model.shown[0]["prompt"]
    # The original goes back to its sender with what the camera wrote; Nora's own view has none.
    status, got, headers = await door.fetch(shown["blob"]["key"])
    assert (status, got, headers["Content-Type"]) == (200, data, "image/jpeg")
    assert CAMERA in got
    assert CAMERA not in (await door.custody.blobs.get(key=shown["blob"]["hash"]) or CAMERA)


async def test_files_come_back_in_the_order_they_were_sent_with_no_words(door: Door) -> None:
    keys = [await door.held(photo(c)) for c in ("red", "green", "blue")]
    status, body = await door.send(*({"key": k, "name": f"{n}.jpg"} for n, k in enumerate(keys)))
    assert (status, body["outcome"]) == (200, "complete"), body
    [line] = await door.lines()
    assert line["text"] is None
    assert [a["name"] for a in line["attachments"]] == ["0.jpg", "1.jpg", "2.jpg"]


# --- done when: two people's keys, and somebody else's direct room ------------


async def test_a_key_somebody_else_sent_is_an_unknown_key(door: Door) -> None:
    theirs = await door.held(photo(), who=OTHER)
    refused = await door.send({"key": theirs, "name": "a.jpg"})
    unknown = await door.send({"key": str(uuid4()), "name": "a.jpg"})
    assert refused[1]["outcome"] == unknown[1]["outcome"] == "rejected"
    assert (await door.count(MESSAGES), await door.count(BRIDGE_WORK)) == (0, 0)
    # The same key in two hands is two files, and the other's is still theirs to send.
    mine = photo("green")
    assert (await door.upload(mine, key=theirs))[0] == 200
    assert (await door.send({"key": theirs, "name": "b.jpg"}))[1]["outcome"] == "complete"
    assert (await door.send({"key": theirs, "name": "c.jpg"}, who=OTHER))[1][
        "outcome"] == "complete"
    [shown] = (await door.lines())[0]["attachments"]
    assert shown["blob"]["hash"] == hashlib.sha256(mine).hexdigest()


async def test_a_file_of_somebody_elses_direct_room_does_not_exist(door: Door) -> None:
    await door.send({"key": await door.held(photo()), "name": "a.jpg"})
    [line] = await door.lines()
    key = line["attachments"][0]["blob"]["key"]
    assert await door.lines(OTHER) == []
    theirs, never = await door.fetch(key, OTHER), await door.fetch("e30", OTHER)
    assert (theirs[0], never[0]) == (404, 404)
    assert json.loads(theirs[1])["outcome"] == json.loads(never[1])["outcome"] == "nothing_found"
    assert (await door.fetch(key))[0] == 200


async def test_a_holder_who_lost_direct_reads_and_sends_no_file(door: Door) -> None:
    await door.send({"key": await door.held(photo()), "name": "a.jpg"})
    key = (await door.lines())[0]["attachments"][0]["blob"]["key"]
    door.world.policy = policy(direct=frozenset({OTHER}))
    door.access = door.world.access()
    assert (await door.fetch(key))[0] == 404
    status, body, _ = await door.upload(photo("blue"))
    assert (status, body["outcome"]) == (404, "nothing_found")
    assert len(door.blobs.blobs) == 1


async def test_direct_lost_while_the_bytes_are_checked_gives_nothing_out(door: Door) -> None:
    await door.send({"key": await door.held(photo()), "name": "a.jpg"})
    key = (await door.lines())[0]["attachments"][0]["blob"]["key"]
    opened = door.blobs.open

    async def open_slowly(*, key: str) -> Any:
        door.world.policy = policy(direct=frozenset({OTHER}))
        door.access = door.world.access()
        return await opened(key=key)

    door.blobs.open = open_slowly  # type: ignore[method-assign]
    status, body, _ = await door.fetch(key)
    assert (status, json.loads(body)["outcome"]) == (404, "nothing_found")


# --- done when: cut short, too large, not what was promised ------------------


async def test_an_upload_cut_short_holds_nothing_and_can_be_sent_again(door: Door) -> None:
    data, key = photo(), str(uuid4())
    host, port = door.client.server.host, door.client.server.port
    reader, writer = await asyncio.open_connection(host, port)
    writer.write((f"PUT /v1/files/blobs/{key} HTTP/1.1\r\nHost: {host}\r\n"
                  f"Authorization: Bearer {TOKENS[PERSON]}\r\nContent-Digest: {digest(data)}\r\n"
                  f"Content-Length: {len(data)}\r\n\r\n").encode() + data[:len(data) // 2])
    await writer.drain()
    for _ in range(500):  # until the door is taking it
        if await door.count(FILE_UPLOADS):
            break
        await asyncio.sleep(0.01)
    writer.close()
    assert await reader.read() == b""
    assert door.blobs.blobs == {}
    assert (await door.send({"key": key, "name": "a.jpg"}))[1]["outcome"] == "rejected"
    assert (await door.upload(data, key=key))[0] == 200
    assert (await door.send({"key": key, "name": "a.jpg"}))[1]["outcome"] == "complete"


@pytest.mark.parametrize("chunked", [False, True])
async def test_a_file_too_large_is_refused_and_nothing_is_held(door: Door, chunked: bool) -> None:
    data = b"\x01" * (LIMIT + 1)

    async def pieces() -> Any:
        for at in range(0, len(data), 8_000):
            yield data[at:at + 8_000]

    status, body, key = await door.upload(
        pieces() if chunked else data, **{"Content-Digest": digest(data)})
    assert (status, body["error"]) == (413, "payload_too_large")
    assert door.blobs.blobs == {}
    assert (await door.send({"key": key, "name": "a.bin"}))[1]["outcome"] == "rejected"
    assert (await door.upload(b"\x01" * LIMIT))[0] == 200


async def test_other_bytes_than_the_digest_and_a_key_that_is_taken_are_refused(
    door: Door,
) -> None:
    status, body, _ = await door.upload(photo(), **{"Content-Digest": digest(b"other")})
    assert (status, body["error"]) == (400, "digest_mismatch")
    assert (await door.upload(photo(), **{"Content-Digest": "md5=:AA==:"}))[0] == 400
    assert door.blobs.blobs == {}
    key = await door.held(photo())
    assert (await door.upload(photo(), key=key))[0] == 200
    status, body, _ = await door.upload(photo("blue"), key=key)
    assert (status, body["error"]) == (409, "key_taken")


async def test_a_browser_session_uploads_from_the_portals_own_page_alone(door: Door) -> None:
    data = photo()

    async def put(**headers: str) -> int:
        resp = await door.client.put(f"/v1/files/blobs/{uuid4()}", data=data, headers={
            "Cookie": f"{SESSION_COOKIE_NAME}={TOKENS[PERSON]}", "Content-Digest": digest(data),
            **headers})
        return int(resp.status)

    assert await put() == 403
    assert await put(Origin="https://elsewhere.example") == 403
    assert door.blobs.blobs == {}
    assert await put(Origin=ORIGIN) == 200
    assert await put(Origin=ORIGIN, **{"Nora-Person": OTHER}) == 403


# --- done when: a repeated operation, and a turn another worker takes up ------


async def test_a_repeated_operation_is_one_line_and_its_file_goes_with_no_other(
    door: Door,
) -> None:
    file, op_id = {"key": await door.held(photo()), "name": "a.jpg"}, str(uuid4())
    first = (await door.send(file, op_id=op_id))[1]
    again = (await door.send(file, op_id=op_id))[1]
    assert first["payload"] == again["payload"] and again["outcome"] == "complete"
    assert (await door.send({**file, "name": "b.jpg"}, op_id=op_id))[1]["outcome"] == "rejected"
    assert (await door.send(file))[1]["outcome"] == "rejected"
    assert (await door.count(MESSAGES), await door.count(BRIDGE_WORK),
            await door.count(FILE_UPLOADS)) == (1, 1, 0)


async def test_two_messages_at_once_cannot_both_take_one_file(door: Door) -> None:
    file = {"key": await door.held(photo()), "name": "a.jpg"}
    answers = await asyncio.gather(*(door.send(file) for _ in range(4)))
    assert sorted(body["outcome"] for _, body in answers) == ["complete", *["rejected"] * 3]
    assert (await door.count(MESSAGES), await door.count(BRIDGE_WORK)) == (1, 1)


async def test_a_turn_taken_up_by_another_worker_reads_the_same_files_once(door: Door) -> None:
    await door.send({"key": await door.held(VOICE), "name": "note.ogg", "voice": True},
                    {"key": await door.held(photo()), "name": "a.jpg"}, text="Fixture hear")
    stuck = Echo(hold=asyncio.Event())
    dead = process(door.world, stuck, custody=door.custody)
    running = asyncio.create_task(dead.run_next())
    await asyncio.wait_for(stuck.entered.wait(), 10)
    async with door.world.engine.connect() as conn:
        work_id = int(await conn.scalar(sa.select(BRIDGE_WORK.c.id)))
    await settled_reads(door)
    await died(door.world, dead, work_id)
    model = await door.answered()
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)
    await dead.close()
    assert (await turn_row(door.world, work_id))["state"] == "done"
    assert WORDS in model.shown[0]["prompt"] and "[image " in model.shown[0]["prompt"]
    assert len(door.custody.transcriber.calls) == 1
    assert door.custody.eyes.labels == ["image"]
    assert [m["said_by"] for m in await door.lines()] == ["person", "nora"]


async def settled_reads(door: Door) -> None:
    for _ in range(500):
        if door.custody.eyes.labels:
            return
        await asyncio.sleep(0.01)


# --- done when: a voice note, and a file she cannot read ----------------------


async def test_a_voice_note_is_heard_before_her_turn_and_is_shown_as_one(door: Door) -> None:
    key = await door.held(VOICE)
    await door.send({"key": key, "name": "note.ogg", "voice": True})
    model = await door.answered()
    assert WORDS in model.shown[0]["prompt"]
    assert [call[0] for call in door.custody.transcriber.calls] == [VOICE]
    [shown] = (await door.lines())[0]["attachments"]
    assert (shown["kind"], shown["blob"]["media_type"]) == ("voice", "audio/ogg")


async def test_what_cannot_be_read_still_gets_its_answer_and_is_never_run(door: Door) -> None:
    door.custody.transcriber.available = False
    await door.send({"key": await door.held(VOICE), "name": "note.ogg", "voice": True},
                    {"key": await door.held(PAGE), "name": "fixture.jpg"},
                    {"key": await door.held(b"\x00\x01fixture" * 9), "name": "f.bin"})
    model = await door.answered()
    line, hers = await door.lines()
    assert hers["text"] == "Fixture answer"
    assert door.custody.eyes.calls == []  # no picture was made of any of them
    assert "[file " in model.shown[0]["prompt"]
    assert [a["kind"] for a in line["attachments"]] == ["voice", "file", "file"]
    # The type is told from the bytes: a page named as a picture is a download of no type.
    status, got, headers = await door.fetch(line["attachments"][1]["blob"]["key"])
    assert (status, got, headers["Content-Type"]) == (200, PAGE, "application/octet-stream")
    assert headers["Content-Disposition"].startswith("attachment")
    assert headers["X-Content-Type-Options"] == "nosniff"


async def test_a_store_that_is_down_leaves_the_turn_its_answer(door: Door) -> None:
    await door.send({"key": await door.held(VOICE), "name": "note.ogg", "voice": True})

    async def down(**_: Any) -> bytes:
        raise ConnectionError("store unreachable")

    door.blobs.get = down  # type: ignore[method-assign]
    await door.answered()
    assert (await door.lines())[1]["text"] == "Fixture answer"


# --- what she sends -----------------------------------------------------------


async def test_a_picture_she_sends_is_in_the_portal_for_its_holder_alone(
    door: Door, monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = BytesIO()
    Image.new("RGB", (24, 16), "green").save(out, "PNG")
    data = out.getvalue()
    # Named and typed as something else on its way out: the bytes decide.
    gif = SimpleNamespace(**{**vars(GIF), "attachment": OutboundAttachment(
        data, "image/gif", "fixture-made.gif")})

    def react(_deps: Any) -> Any:
        async def _react(_clean: str) -> Any:
            return gif, gif.attachment
        return _react

    monkeypatch.setattr(replies, "_make__react", react)
    await door.send(text="Fixture show me")
    await door.answered(Echo(texts=("Fixture here it is",)))
    line, hers = await door.lines()
    assert line["answer"]["state"] == "answered"
    # Her record names what it was; the person reads her words and sees the picture.
    assert "[GIF: " in (await portal_lines(door.world))[1]["body"]
    assert hers["text"] == "Fixture here it is"
    [shown] = hers["attachments"]
    assert (shown["kind"], shown["blob"]["media_type"], shown["blob"]["size"]) == (
        "image", "image/png", len(data))
    assert (await door.fetch(shown["blob"]["key"]))[:2] == (200, data)
    assert (await door.fetch(shown["blob"]["key"], OTHER))[0] == 404


async def test_a_picture_of_hers_that_cannot_be_kept_leaves_her_words_alone(
    door: Door, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def react(_deps: Any) -> Any:
        async def _react(_clean: str) -> Any:
            return GIF, GIF.attachment
        return _react

    monkeypatch.setattr(replies, "_make__react", react)
    await door.send(text="Fixture show me")
    door.blobs.fail_on_put = True
    await door.answered(Echo(texts=("Fixture here it is",)))
    _, hers = await door.lines()
    assert (hers["text"], hers["attachments"]) == ("Fixture here it is", [])


# --- files no message took ----------------------------------------------------


async def test_what_nobody_sends_is_let_go_and_what_was_sent_stays(door: Door) -> None:
    sent, left = photo("red"), photo("blue")
    await door.send({"key": await door.held(sent), "name": "a.jpg"})
    waiting, twice = await door.held(left), await door.held(sent)
    cleaning = lapsed_files(door.world.engine, blobs=door.blobs)
    assert await cleaning.prune_all() == 0
    assert await door.count(FILE_UPLOADS) == 2
    async with door.world.engine.begin() as conn:
        await conn.execute(sa.update(FILE_UPLOADS).values(
            begun_at=sa.func.now() - sa.text("interval '25 hours'")))
    door.blobs.put_at = dict.fromkeys(door.blobs.put_at, 0.0)
    assert (await door.send({"key": waiting, "name": "b.jpg"}))[1]["outcome"] == "rejected"
    assert (await door.send({"key": twice, "name": "b.jpg"}))[1]["outcome"] == "rejected"
    assert await cleaning.prune_all() == 1
    assert set(door.blobs.blobs) == {hashlib.sha256(sent).hexdigest()}
    assert await door.count(FILE_UPLOADS) == 0
