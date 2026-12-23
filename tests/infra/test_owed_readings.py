"""A reading is owed from before the message is recorded until it is stored or given up, whichever
process gets to it."""

from __future__ import annotations

import asyncio
import hashlib

import pytest
import sqlalchemy as sa

from nora.domain.media import MediaObject, MediaRef
from nora.domain.models import NormalizedMessage
from nora.infra.sql import create_sql_engine
from nora.infra.sql.media_descriptions import SqlMediaDescriptionStore
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.owed_readings import SqlOwedReadings
from nora.ingest.comprehension import MOST_TRIES, MediaComprehension
from nora.ingest.stages import media as media_stage
from nora.ingest.stickers import StickerReader
from nora.obs.metrics import Metrics
from nora.platform.registry import MediaSourceRegistry
from nora.testing import FakeBlobStore, FakeMediaInterpreter, FakeMediaSource, FakeTranscriber

PICTURE = b"\xff\xd8\xff generated picture"
VOICE = b"generated voice"
STICKER = b"\x89PNG\r\n\x1a\n generated sticker"
START = 1_767_312_000.0
HOUR = 3_600
IMAGE = MediaRef(platform_id="picture", media_type="image/jpeg")
STICKER_REF = MediaRef(platform_id="", media_type="image/png", sticker=True,
                       fetch_token="sticker:p:1")  # noqa: S106 - a generated sticker id
SENT = {"picture": PICTURE, "voice": VOICE, "sticker:p:1": STICKER}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _Slow(FakeMediaInterpreter):
    """A describer that is asked and does not answer until released."""

    def __init__(self) -> None:
        super().__init__()
        self.asked = asyncio.Event()
        self.release = asyncio.Event()

    async def describe(self, **asked):
        answer = await super().describe(**asked)
        self.asked.set()
        await self.release.wait()
        return answer


class _World:
    """One database, one custody and one clock, shared by every process of a test."""

    def __init__(self, engine) -> None:
        self.engine = engine
        self.blobs = FakeBlobStore()
        self.store = SqlMediaObjectStore(engine)
        self.owed = SqlOwedReadings(engine)
        self.now = START

    def process(self, interpreter=None, **settings) -> _Process:
        return _Process(self, interpreter or FakeMediaInterpreter(), settings)

    async def held(self, data: bytes = PICTURE) -> MediaObject:
        held = await self.store.get(sha256=_sha(data))
        assert held is not None
        return held

    async def mark(self, data: bytes = PICTURE) -> dict | None:
        return (await self.held(data)).provenance.get("reading")


class _Process:
    """One running Nora: what it spawned is lost with it."""

    def __init__(self, world: _World, interpreter, settings: dict) -> None:
        self.world = world
        self.model = interpreter
        self.spawned: list = []
        self.reader = MediaComprehension(
            blobs=world.blobs, store=world.store, interpreter=interpreter, metrics=Metrics(),
            spawn=self.spawned.append, owed=world.owed, clock=lambda: world.now,
            **settings,
        )

    async def receive(self, ref: MediaRef = IMAGE) -> None:
        """Take one message through the media stage, up to where its row would be written."""
        await media_stage.run(
            message=NormalizedMessage(
                "signal", "room", "group", "+10000000001", "Someone",
                int(self.world.now * 1000), "[media]", {}, media=(ref,),
            ),
            sources=MediaSourceRegistry([FakeMediaSource(SENT)]), blobs=self.world.blobs,
            media_store=self.world.store, metrics=Metrics(), transcriber=FakeTranscriber(),
            stickers=StickerReader(
                blobs=self.world.blobs, metrics=Metrics(),
                descriptions=SqlMediaDescriptionStore(self.world.engine),
            ),
            comprehension=self.reader,
        )

    async def work(self) -> None:
        while self.spawned:
            await self.spawned.pop()

    def stop(self) -> None:
        while self.spawned:
            self.spawned.pop().close()


@pytest.fixture
async def world(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        yield _World(engine)
    finally:
        await engine.dispose()


@pytest.mark.parametrize(("ref", "data"), [
    (IMAGE, PICTURE),
    (STICKER_REF, STICKER),
])
async def test_the_next_start_reads_what_a_stopped_process_never_began(world, ref, data):
    stopped = world.process()
    await stopped.receive(ref)
    stopped.stop()
    assert not (await world.held(data)).comprehended

    started = world.process()
    await started.reader.read_due()
    await started.reader.read_due()

    assert (await world.held(data)).description == "a cartoon cat"
    assert len(stopped.model.calls + started.model.calls) == 1
    assert await world.mark(data) is None, "a stored reading is no longer owed"


async def test_a_read_cut_off_by_a_stop_is_done_when_its_turn_runs_out(world):
    stopped = world.process(_Slow())
    await stopped.receive()
    reading = asyncio.create_task(stopped.spawned.pop())
    await asyncio.wait_for(stopped.model.asked.wait(), 20)
    reading.cancel()
    await asyncio.gather(reading, return_exceptions=True)

    started = world.process()
    await started.reader.read_due()
    assert started.model.calls == [], "the turn could still belong to a live reader"
    world.now += 601
    await started.reader.read_due()

    assert (await world.held()).description == "a cartoon cat"
    assert len(started.model.calls) == 1


async def test_a_picture_from_an_outage_is_read_once_when_the_model_is_back(world):
    nora = world.process(FakeMediaInterpreter(available=False, reason="timeout"))
    await nora.receive()
    await nora.work()
    await nora.reader.read_due()
    assert len(nora.model.calls) == 1, "a failed try waits before the next"
    assert not (await world.held()).reading_given_up

    nora.model.available = True
    for _ in range(3):
        world.now += HOUR
        await nora.reader.read_due()

    assert (await world.held()).description == "a cartoon cat"
    assert len(nora.model.calls) == 2


async def test_a_picture_that_always_fails_is_given_up_with_its_reason(world):
    nora = world.process(FakeMediaInterpreter(available=False, reason="timeout"))
    await nora.receive()
    await nora.work()
    for _ in range(MOST_TRIES + 3):
        world.now += 12 * HOUR
        await nora.reader.read_due()

    assert len(nora.model.calls) == MOST_TRIES
    assert (await world.held()).reading_given_up
    assert (await world.mark())["reason"] == "timeout"

    await nora.receive()
    await nora.work()
    world.now += 12 * HOUR
    await nora.reader.read_due()
    assert len(nora.model.calls) == MOST_TRIES + 1, "sending it again earns one try"
    assert (await world.held()).reading_given_up


async def test_bytes_that_can_never_be_read_are_given_up_at_once(world):
    nora = world.process(FakeMediaInterpreter(available=False, reason="too_large"))
    await nora.receive()
    await nora.work()
    assert (await world.held()).reading_given_up
    assert (await world.mark())["reason"] == "too_large"


async def test_a_voice_note_keeps_its_words_and_gets_its_summary_after_an_outage(world):
    nora = world.process(FakeMediaInterpreter(available=False))
    await nora.receive(MediaRef(platform_id="voice", media_type="audio/aac", voice_note=True))
    await nora.work()
    words = (await world.held(VOICE)).content
    assert words

    nora.model.available = True
    world.now += HOUR
    await nora.reader.read_due()

    held = await world.held(VOICE)
    assert (held.title, held.content) == ("a cat", words)
    assert nora.model.summarized == [words, words]


async def test_a_picture_owed_for_too_long_is_given_up_without_asking_the_model(world):
    stopped = world.process()
    await stopped.receive()
    stopped.stop()
    world.now += 4 * 24 * HOUR

    started = world.process()
    await started.reader.read_due()

    assert started.model.calls == []
    assert (await world.mark())["reason"] == "too_old"


async def test_an_owed_sticker_is_given_up_once_sticker_reading_is_turned_off(world):
    stopped = world.process()
    await stopped.receive(STICKER_REF)
    stopped.stop()

    started = world.process(stickers_enabled=False)
    await started.reader.read_due()

    assert started.model.calls == []
    assert (await world.mark(STICKER))["reason"] == "disabled"


async def test_two_processes_pay_for_one_reading(world):
    stopped = world.process()
    await stopped.receive()
    stopped.stop()

    first, second = world.process(_Slow()), world.process()
    reading = asyncio.create_task(first.reader.read_due())
    await asyncio.wait_for(first.model.asked.wait(), 20)
    await second.reader.read_due()
    await second.receive()
    await second.work()
    first.model.release.set()
    await reading

    assert len(first.model.calls + second.model.calls) == 1
    assert (await world.held()).comprehended


async def test_only_one_of_two_takes_at_the_same_moment_gets_the_turn(world):
    nora = world.process()
    await nora.receive()
    nora.stop()
    now_ms = int(world.now * 1000)
    turns = await asyncio.gather(*(
        world.owed.take_turn(sha256=_sha(PICTURE), now_ms=now_ms, until_ms=now_ms + 600_000)
        for _ in range(4)
    ))
    assert [turn.tries for turn in turns if turn is not None] == [1]


async def test_a_reader_whose_turn_ran_out_cannot_end_the_next_ones(world):
    nora = world.process()
    await nora.receive()
    nora.stop()
    now_ms = int(world.now * 1000)
    late = await world.owed.take_turn(sha256=_sha(PICTURE), now_ms=now_ms, until_ms=now_ms + 1)
    current = await world.owed.take_turn(
        sha256=_sha(PICTURE), now_ms=now_ms + 1, until_ms=now_ms + 9)
    await world.owed.put_back(
        sha256=_sha(PICTURE), tries=late.tries, reason="late", due_ms=None)
    assert (await world.mark())["state"] == "reading"
    await world.owed.put_back(
        sha256=_sha(PICTURE), tries=current.tries, reason="current", due_ms=None)
    assert (await world.mark())["reason"] == "current"


async def test_media_held_before_readings_were_owed_is_never_read_by_itself(world):
    sha256 = await world.blobs.put(data=PICTURE)
    await world.store.save(obj=MediaObject(
        sha256=sha256, media_type="image/jpeg", size=len(PICTURE), source="inbound",
        description="", provenance={"platform": "signal"}, created_at_ms=int(START * 1000)))
    assert await world.owed.due_readings(now_ms=int(world.now * 1000), limit=5) == ()
    nora = world.process()
    await nora.reader.read_due()
    assert nora.model.calls == []

    await nora.receive()
    assert len(await world.owed.due_readings(now_ms=int(world.now * 1000), limit=5)) == 1
    await nora.work()
    assert len(nora.model.calls) == 1, "the same picture sent now is read"


async def test_a_withdrawn_picture_is_not_read_later(world):
    stopped = world.process()
    await stopped.receive()
    stopped.stop()
    nora = world.process()
    async with world.engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id) "
            "VALUES ('unit', :sha256, 'hide', '1')"), {"sha256": _sha(PICTURE)})
    await nora.reader.read_due()
    assert nora.model.calls == []

    async with world.engine.begin() as conn:
        await conn.execute(sa.text("DELETE FROM graph_media_revocation"))
    await nora.reader.read_due()
    assert len(nora.model.calls) == 1
