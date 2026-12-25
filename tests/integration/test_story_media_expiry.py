"""A story frame's bytes deleted at their bound (`StoryMediaExpiry`), driven tick by tick against
Postgres with a `FakeBlobStore` and a movable clock.

«Not before the bound», «once» and «after a restart» are state carried between ticks. Production
has no per-medium embedding callback, so frames wait for the hard limit."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

import nora.app.composition_social as composition_social
from nora.app.social_expiry import EmbeddedFrames, StoryMediaExpiry
from nora.domain.social_stream import SocialItem
from nora.infra.embedder import fingerprint
from nora.infra.sql.audit import SqlRecordStore
from nora.infra.sql.cognitive_graph_schema import GRAPH_SEARCH, REGISTRY
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import (
    BLOB_TOMBSTONE,
    COMPUTE_JOBS,
    COMPUTER_EVENTS,
    COMPUTER_EXPORTS,
    DOCUMENT_REVISION,
    FETCHED_PAGES,
    MEDIA_OBJECTS,
    MESSAGES,
    REMINDERS,
    SOCIAL_ITEM,
    STICKER_INDEX,
)
from nora.infra.sql.schema_file_uploads import FILE_UPLOADS
from nora.infra.sql.schema_gallery import CLEAN_FILM, SMALL_COPY
from nora.infra.sql.schema_group_music import MUSIC_SONGS, MUSIC_SOUNDS
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.obs.metrics import Metrics
from nora.testing import FakeBlobStore
from tests.integration.test_snapshot_holds_what_was_held import APPEND, ROWS

ADA = "10000001"
KEEP, MAX = 7, 30


@pytest.fixture(scope="module")
def _db(pg_module_url: str) -> str:
    return pg_module_url


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 10, 1, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def days(self, n: float) -> None:
        self.now += timedelta(days=n)


@dataclass
class World:
    store: SqlSocialStreamStore
    engine: Any
    clock: Clock = field(default_factory=Clock)
    metrics: Metrics = field(default_factory=Metrics)
    #: Run inside each `delete`, before its check: a writer racing the pass.
    racing: Callable[[str], Awaitable[None]] | None = None
    #: The graph index's answer, when the pass is given one.
    embedded: EmbeddedFrames | None = None
    blobs: FakeBlobStore = field(init=False)

    def __post_init__(self) -> None:
        self.blobs = FakeBlobStore(
            clock=lambda: self.clock.now.timestamp(), before_delete=self._race,
        )

    async def _race(self, key: str) -> None:
        if self.racing is not None:
            await self.racing(key)

    def expiry(self) -> StoryMediaExpiry:
        """A new pass over the same rows and bytes: what a restart builds."""
        return StoryMediaExpiry(
            store=self.store, blobs=self.blobs, keep_days=KEEP, max_days=MAX,
            tick_seconds=600, metrics=self.metrics, clock=self.clock,
            embedded=self.embedded,
        )

    async def seed(
        self, item_id: str, *, kind: str = "story_frame", data: bytes | None = None,
        perceived: bool = False, expires: bool | None = None, caption: str | None = None,
    ) -> str:
        """One item recorded now with its bytes in custody, the way the poller
        leaves it; a story frame expires a day after it was posted, and so does
        any item given `expires`. Answers its content address."""
        sha = await self.blobs.put(
            data=data if data is not None else f"bytes of {item_id}".encode(),
        )
        taken = self.clock.now
        await self.store.insert_item(
            SocialItem(
                network="instagram", item_id=item_id, account=ADA, kind=kind,  # type: ignore[arg-type]
                taken_at=taken,
                expires_at=taken + timedelta(days=1)
                if (kind == "story_frame" if expires is None else expires) else None,
                caption=caption, alt_text=None, media=(),
            ),
            person="ada", origin="poll", seen_at=self.clock.now, media_ref=sha,
        )
        if perceived:
            await self.store.record_perception(
                network="instagram", item_id=item_id, person="ada", units=("friends",),
                origin="poll", outcome="ok", calls=1, at=self.clock.now,
            )
        return sha

    async def tombstones(self) -> list[tuple[str, str, str]]:
        t = BLOB_TOMBSTONE
        async with self.engine.connect() as conn:
            return [
                (r.sha256, r.kind, r.reason)
                for r in await conn.execute(sa.select(t).order_by(t.c.recorded_at))
            ]

    def held(self, sha: str) -> bool:
        return sha in self.blobs.blobs

    def deleted(self, reason: str) -> int:
        return int(self.metrics.get("nora_social_story_bytes_deleted_total", reason=reason))

    def unembedded(self) -> int:
        return int(self.metrics.get("nora_social_story_unembedded_total"))


@pytest.fixture
async def world(_db: str) -> AsyncIterator[World]:
    engine = create_sql_engine(_db)
    try:
        yield World(store=SqlSocialStreamStore(engine), engine=engine)
    finally:
        async with engine.begin() as conn:
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
            await conn.execute(sa.text(
                "truncate social_item, social_perception, blob_tombstone, media_objects, "
                "messages, sticker_index, computer_events, computer_exports, "
                "document_revision, compute_jobs, reminders cascade",
            ))
            await conn.execute(sa.delete(GRAPH_SEARCH))
            await conn.execute(sa.delete(REGISTRY))
        await engine.dispose()


# ---- the bounds -----------------------------------------------------------------


async def test_nothing_is_deleted_before_the_first_bound(world) -> None:
    sha = await world.seed("s1", perceived=True)
    expiry = world.expiry()

    for _ in range(KEEP + 1):  # it expires a day in, and its bound is KEEP days past that
        await expiry.tick()
        world.clock.days(1)

    assert world.held(sha)
    assert await world.tombstones() == []


async def test_at_the_first_bound_a_frame_without_an_embedding_keeps_its_bytes(world) -> None:
    perceived = await world.seed("s1", perceived=True)
    unperceived = await world.seed("s2")
    expiry = world.expiry()

    world.clock.days(1 + KEEP)
    for _ in range(MAX - KEEP - 1):
        await expiry.tick()
        world.clock.days(1)

    assert world.held(perceived), "perceived but not embedded: kept to the hard limit"
    assert world.held(unperceived)
    assert await world.tombstones() == []
    assert world.blobs.deletes == 0


async def test_at_the_first_bound_a_perceived_and_embedded_frame_loses_its_bytes(world) -> None:
    asked: list[list[tuple[str, str]]] = []

    async def index(frames: Sequence[tuple[str, str]]) -> set[tuple[str, str]]:
        asked.append(list(frames))
        return {("instagram", "both"), ("instagram", "unperceived")}

    world.embedded = index
    both = await world.seed("both", perceived=True)
    unperceived = await world.seed("unperceived")
    unembedded = await world.seed("unembedded", perceived=True)
    expiry = world.expiry()

    world.clock.days(1 + KEEP)
    await expiry.tick()

    assert not world.held(both)
    assert world.held(unperceived), "embedded but never perceived: kept to the hard limit"
    assert world.held(unembedded)
    assert [r for _, _, r in await world.tombstones()] == ["embedded"]
    assert world.deleted("embedded") == 1
    assert all(("instagram", "unperceived") not in a for a in asked)


def _production_embedded(world: World) -> EmbeddedFrames | None:
    """The embedding collaborator the production composition wires today."""
    cfg = SimpleNamespace(
        memory=SimpleNamespace(index=SimpleNamespace(embedder_model="a-model")),
        social=SimpleNamespace(
            story_expiry_enabled=True,
            story_media_keep_days=KEEP,
            story_media_keep_max_days=MAX,
            poll=SimpleNamespace(tick_seconds=600),
        ),
    )
    wired = composition_social.expiry(
        blobs=world.blobs, cfg=cfg, engine=world.engine, metrics=world.metrics,
    ).story_expiry
    assert wired is not None
    return wired._embedded


async def _graph_row(
    world: World, item_id: str, *, embedded: bool = False, attempts: int = 0,
    error: str | None = None,
) -> None:
    """The frame's registered searchable row; unembedded by default."""
    graph_id = f"item:generated-{item_id}"
    unit = "friends"
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(id=graph_id, unit=unit, kind="item"))
        changed = await conn.execute(sa.update(SOCIAL_ITEM).where(
            SOCIAL_ITEM.c.network == "instagram", SOCIAL_ITEM.c.item_id == item_id,
        ).values(graph_id=graph_id, unit=unit, caption="a durable caption"))
        assert changed.rowcount == 1
        values = {
            "embedded_at": 1, "embed_attempts": attempts, "embed_error": error,
            "embed_input": "text" if attempts or error or embedded else None,
        }
        if embedded:
            values.update({
                "embedding": [1.0] + [0.0] * 2047,
                "embedding_model": fingerprint("a-model"),
            })
        await conn.execute(sa.update(GRAPH_SEARCH).where(
            GRAPH_SEARCH.c.graph_id == graph_id, GRAPH_SEARCH.c.unit == unit,
        ).values(**values))


async def test_an_absent_graph_row_keeps_the_bytes(world) -> None:
    """No graph row can settle the frame's medium; the hard-limit control proves the sweep ran."""
    world.embedded = _production_embedded(world)
    control = await world.seed("control", perceived=True)
    world.clock.days(20)
    sha = await world.seed("s1", perceived=True)
    expiry = world.expiry()

    world.clock.days(11)
    await expiry.tick()

    assert world.held(sha)
    assert not world.held(control), "the positive control: the hard limit still deletes"
    assert await world.tombstones() == [(control, "story_frame", "hard_limit")]


async def test_a_queued_graph_row_keeps_the_bytes(world) -> None:
    """A retryable caption-row failure is not the medium's settlement; bytes wait."""
    world.embedded = _production_embedded(world)
    control = await world.seed("control", perceived=True)
    world.clock.days(20)
    queued = await world.seed("queued", perceived=True)
    await _graph_row(world, "queued", attempts=1, error="rejected:generated")
    expiry = world.expiry()

    world.clock.days(11)
    await expiry.tick()

    assert world.held(queued), "a failure still queued for retry is not embedded"
    assert not world.held(control), "the positive control: the hard limit still deletes"
    assert await world.tombstones() == [(control, "story_frame", "hard_limit")]


async def test_a_caption_embedding_does_not_settle_a_pending_medium(world) -> None:
    """The caption row can hold a vector while the medium's embedding is still
    pending; the graph records no per-medium state, so that vector is not the
    medium's settlement and the bytes survive the early sweep."""
    world.embedded = _production_embedded(world)
    control = await world.seed("control", perceived=True)
    world.clock.days(20)
    captioned = await world.seed("captioned", perceived=True)
    await _graph_row(world, "captioned", embedded=True)
    expiry = world.expiry()

    world.clock.days(11)
    await expiry.tick()

    assert world.held(captioned), "the caption's vector is not the medium's embedding"
    assert not world.held(control), "the positive control: the hard limit still deletes"
    assert await world.tombstones() == [(control, "story_frame", "hard_limit")]


async def test_at_the_hard_limit_the_bytes_go_tombstoned_and_counted_unembedded(world) -> None:
    sha = await world.seed("s1", perceived=True)
    other = await world.seed("s2")
    expiry = world.expiry()

    world.clock.days(1 + MAX - 0.01)
    await expiry.tick()
    assert world.held(sha), "a moment before the hard limit"

    world.clock.days(0.01)
    await expiry.tick()
    await expiry.tick()

    assert not world.held(sha) and not world.held(other)
    assert sorted(await world.tombstones()) == sorted([
        (sha, "story_frame", "hard_limit"), (other, "story_frame", "hard_limit"),
    ])
    assert world.blobs.deletes == 2, "deleted once each, however many ticks"
    assert world.deleted("hard_limit") == 2
    assert world.deleted("embedded") == 0
    assert world.unembedded() == 2


async def test_the_rows_and_the_description_stay_when_the_bytes_go(world) -> None:
    sha = await world.seed("s1", perceived=True)
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256=sha, media_type="image/jpeg", size=1, source="social",
            description="friends at dinner", created_at_ms=0,
        ))
    world.clock.days(1 + MAX)
    await world.expiry().tick()

    assert not world.held(sha)
    async with world.engine.connect() as conn:
        assert (await conn.execute(
            sa.select(MEDIA_OBJECTS.c.description).where(MEDIA_OBJECTS.c.sha256 == sha),
        )).scalar_one() == "friends at dinner"
        assert (await conn.execute(sa.text("select count(*) from social_item"))).scalar_one() == 1


async def test_posts_and_reels_are_never_deleted(world) -> None:
    """Even one carrying an expiry: the kind is what keeps a post's bytes."""
    post = await world.seed("p1", kind="post", expires=True)
    reel = await world.seed("r1", kind="reel")
    expiry = world.expiry()

    for _ in range(4):
        world.clock.days(MAX)
        await expiry.tick()

    assert world.held(post) and world.held(reel)
    assert await world.tombstones() == []


# ---- shared bytes ----------------------------------------------------------------


async def _message_naming(world: World, sha: str) -> int:
    async with world.engine.begin() as conn:
        return (await conn.execute(sa.insert(MESSAGES).values(
            platform="signal", conversation_id="room", conversation_type="group",
            sender_id="u1", ts=0, body="[image]",
            media_json=json.dumps([{"sha256": sha, "media_type": "image/jpeg", "size": 1}]),
        ).returning(MESSAGES.c.id))).scalar_one()


async def _generated_first(world: World, sha: str) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256=sha, media_type="image/png", size=1, source="generated", created_at_ms=0,
        ))


async def _a_post_repeats_it(world: World, sha: str) -> None:
    await world.seed("p1", kind="post", data=b"shared bytes")


@pytest.mark.parametrize("holder", [_message_naming, _generated_first, _a_post_repeats_it])
async def test_bytes_another_row_names_are_never_deleted(world, holder) -> None:
    sha = await world.seed("s1", data=b"shared bytes")
    await holder(world, sha)
    alone = await world.seed("s2")

    world.clock.days(1 + MAX)
    await world.expiry().tick()

    assert world.held(sha), "another row still names these bytes"
    assert not world.held(alone), "the control: bytes only the frame names go"
    assert [t[0] for t in await world.tombstones()] == [alone]


async def test_hidden_message_holds_story_bytes_until_its_physical_reference_is_removed(world):
    sha = await world.seed("shared-story")
    message_id = await _message_naming(world, sha)
    record = SqlRecordStore(world.engine)
    assert await record.hide_message(message_id=message_id, now_ms=1)
    assert await record.recent(conversation_id="room", limit=1) == []

    world.clock.days(1 + MAX)
    await world.expiry().tick()
    assert world.held(sha)
    assert await world.tombstones() == []

    async with world.engine.begin() as conn:
        await conn.execute(sa.delete(MESSAGES).where(MESSAGES.c.id == message_id))
    await world.expiry().tick()
    assert not world.held(sha)
    assert await world.tombstones() == [(sha, "story_frame", "hard_limit")]


async def test_bytes_shared_with_a_frame_not_yet_due_wait_for_it(world) -> None:
    sha = await world.seed("s1", data=b"one picture, twice")
    expiry = world.expiry()
    world.clock.days(10)
    await world.seed("s2", data=b"one picture, twice")

    world.clock.days(MAX - 9)
    await expiry.tick()
    assert world.held(sha), "s1 is past its hard limit, s2 is not"

    world.clock.days(10)
    await expiry.tick()
    assert not world.held(sha), "both past: nothing else names them"
    assert await world.tombstones() == [(sha, "story_frame", "hard_limit")]
    assert world.deleted("hard_limit") == 1


# ---- a restart -------------------------------------------------------------------


async def test_a_restart_neither_deletes_twice_nor_misses_a_frame(world) -> None:
    first = await world.seed("s1")
    world.clock.days(1 + MAX)
    await world.expiry().tick()
    assert world.blobs.deletes == 1

    # Down for a while: another frame's bound passes, and the new pass is a
    # new object over the same rows.
    world.clock.days(-MAX)
    second = await world.seed("s2")
    world.clock.days(2 * MAX)
    restarted = world.expiry()
    await restarted.tick()
    await restarted.tick()

    assert not world.held(first) and not world.held(second)
    assert world.blobs.deletes == 2, "the first frame's bytes are not deleted again"
    assert [t[0] for t in await world.tombstones()] == [first, second]


async def test_bytes_deleted_before_their_tombstone_was_written_are_tombstoned_next(world) -> None:
    """A crash between the delete and the tombstone: the next tick finds the
    frame again, its delete answers False, and it writes the tombstone."""
    sha = await world.seed("s1")
    await world.blobs.delete(key=sha, idle_seconds=0)
    world.clock.days(1 + MAX)

    await world.expiry().tick()

    assert await world.tombstones() == [(sha, "story_frame", "hard_limit")]
    assert world.deleted("hard_limit") == 1


# ---- every holder the reference check reads --------------------------------------


def _row(table: str, n: int = 1) -> dict[str, Any]:
    return {**(ROWS.get(table) or APPEND[table])(n)}


async def _insert(world: World, table: sa.Table, row: dict[str, Any]) -> None:
    async with world.engine.begin() as conn:
        await conn.execute(sa.insert(table).values(row))


def _export_by_key(sha: str) -> dict[str, Any]:
    return {**_row("computer_exports"), "destination": "keep", "artifact_id": None,
            "url": None, "sha256": "0" * 64, "blob_key": sha}


def _sound(sha: str, **over: str) -> dict[str, Any]:
    return {"song": uuid4(), "blob_key": "another", "sha256": "0" * 64, "size": 1, "levels": b"",
            "sounds_from": 0.0, "sounds_to": 1.0, **over}


#: One row per column `held_elsewhere` reads, each naming the key `sha`.
HOLDERS: dict[str, Callable[[str], tuple[sa.Table, dict[str, Any]]]] = {
    "messages.media_json": lambda sha: (MESSAGES, {
        **_row("messages"), "media_json": json.dumps([{"sha256": sha}]),
    }),
    "sticker_index.sha256": lambda sha: (STICKER_INDEX, {**_row("sticker_index"), "sha256": sha}),
    "computer_events.request": lambda sha: (COMPUTER_EVENTS, {
        **_row("computer_events"), "request": {"key": sha},
    }),
    "computer_events.result": lambda sha: (COMPUTER_EVENTS, {
        **_row("computer_events"), "result": {"sha256": sha},
    }),
    "computer_events.output_ref": lambda sha: (COMPUTER_EVENTS, {
        **_row("computer_events"), "output_ref": {"stdout": {"key": sha}},
    }),
    "computer_exports.sha256": lambda sha: (COMPUTER_EXPORTS, {
        **_row("computer_exports"), "sha256": sha,
    }),
    "computer_exports.blob_key": lambda sha: (COMPUTER_EXPORTS, _export_by_key(sha)),
    "document_revision.media": lambda sha: (DOCUMENT_REVISION, {
        **_row("document_revision"), "media": [sha],
    }),
    "media_objects.sha256 (another source first)": lambda sha: (MEDIA_OBJECTS, {
        **_row("media_objects"), "sha256": sha, "source": "generated",
    }),
    "social_item.media_ref (a post)": lambda sha: (SOCIAL_ITEM, {
        **_row("social_item"), "media_ref": sha,
    }),
    "compute_jobs.payload": lambda sha: (COMPUTE_JOBS, {
        **_row("compute_jobs"), "payload": {"image": sha},
    }),
    # A NOT_RESTORED table: no fixture builder, the row is literal here.
    "fetched_pages.blob_key": lambda sha: (FETCHED_PAGES, {
        "conversation_id": "g1", "url": "https://example.invalid/p",
        "blob_key": sha, "fetched_at": datetime.now(UTC),
        "expires_at": datetime.now(UTC) + timedelta(days=1), "provenance": {},
    }),
    "music_sounds.blob_key": lambda sha: (MUSIC_SOUNDS, _sound(sha, blob_key=sha)),
    "music_sounds.sha256": lambda sha: (MUSIC_SOUNDS, _sound(sha, sha256=sha)),
    "file_uploads.sha256": lambda sha: (FILE_UPLOADS, {
        "person_id": "p1", "key": uuid4(), "sha256": sha,
    }),
    "file_uploads.read_sha256": lambda sha: (FILE_UPLOADS, {
        "person_id": "p1", "key": uuid4(), "sha256": "0" * 64, "media_type": "image/png",
        "size": 1, "read_sha256": sha, "read_size": 1,
    }),
    "messages.raw_json": lambda sha: (MESSAGES, {
        **_row("messages"), "platform": "portal",
        "raw_json": json.dumps({"files": [{"sha256": sha}]}),
    }),
    "small_copy.small_sha256": lambda sha: (SMALL_COPY, {
        "original_sha256": "0" * 64, "state": "kept", "small_sha256": sha,
        "width": 1, "height": 1, "original_width": 1, "original_height": 1,
    }),
    "clean_film.film_sha256": lambda sha: (CLEAN_FILM, {
        "original_sha256": "0" * 64, "state": "kept", "film_sha256": sha, "size": 1,
        "width": 1, "height": 1, "seconds": 1.0, "codecs": "avc1.42E01E",
    }),
}


@pytest.mark.parametrize("holder", sorted(HOLDERS))
async def test_every_column_the_check_reads_holds_the_bytes(world, holder) -> None:
    sha = await world.seed("s1", data=b"held bytes")
    table, row = HOLDERS[holder](sha)
    if table is MUSIC_SOUNDS:
        await _insert(world, MUSIC_SONGS, {"id": row["song"], "unit": "family", "seconds": 9,
                                           "locator": str(row["song"]), "title": "S"})
    await _insert(world, table, row)
    alone = await world.seed("s2")

    world.clock.days(1 + MAX)
    await world.expiry().tick()

    assert world.held(sha), f"{holder} names these bytes"
    assert not world.held(alone), "the control: bytes only the frame names go"


@pytest.mark.parametrize("state", ["pending", "done"])
async def test_an_old_reminder_holds_no_bytes(world, state) -> None:
    sha = await world.seed("s1")
    await _insert(world, REMINDERS, {
        **_row("reminders"), "state": state, "payload": {"media": sha}})
    both = await world.seed("s2", data=b"a room shows these as well")
    await _insert(world, REMINDERS, {
        **_row("reminders", 2), "state": state, "payload": {"media": both}})
    await _insert(world, *HOLDERS["messages.media_json"](both))

    world.clock.days(1 + MAX)
    await world.expiry().tick()

    assert not world.held(sha)
    assert world.held(both), "a live message still names these"


def test_the_holder_test_covers_every_column_the_check_reads() -> None:
    from nora.infra.sql.blob_refs import BLOB_KEY_COLUMNS

    named = {tuple(h.split(" ")[0].split(".")) for h in HOLDERS}
    assert named == set(BLOB_KEY_COLUMNS)


# ---- a writer racing the pass ------------------------------------------------------


async def test_bytes_a_writer_stores_again_during_the_pass_are_kept(world) -> None:
    """A room message carrying the frame's bytes: ingest `put`s them, then
    writes the row. A deletion between the two must not take them."""
    sha = await world.seed("s1", data=b"forwarded to a room")
    world.clock.days(1 + MAX)

    async def a_room_stores_them(key: str) -> None:
        if key == sha:
            await world.blobs.put(data=b"forwarded to a room")
    world.racing = a_room_stores_them
    await world.expiry().tick()
    world.racing = None

    assert world.held(sha)
    assert await world.tombstones() == [], "kept bytes leave no tombstone"
    await _insert(world, MESSAGES, HOLDERS["messages.media_json"](sha)[1])
    world.clock.days(1)
    await world.expiry().tick()
    assert world.held(sha), "the room's row now holds them"


async def test_references_are_checked_again_just_before_each_deletion(world) -> None:
    """A row naming the second frame's bytes lands while the first frame's are
    being deleted: a check made once for the batch would miss it."""
    first = await world.seed("s1")
    second = await world.seed("s2")
    world.clock.days(1 + MAX)

    async def a_document_names_the_other(key: str) -> None:
        world.racing = None
        other = second if key == first else first
        await _insert(world, DOCUMENT_REVISION, {**_row("document_revision"), "media": [other]})
    world.racing = a_document_names_the_other
    await world.expiry().tick()

    assert world.held(first) != world.held(second), "the second is now held by the document"
    assert len(await world.tombstones()) == 1


async def test_a_deletion_that_fails_writes_no_tombstone(world) -> None:
    sha = await world.seed("s1")
    world.clock.days(1 + MAX)

    async def the_store_fails(key: str) -> None:
        raise OSError("read-only file system")
    world.racing = the_store_fails
    await world.expiry().tick()

    assert world.held(sha)
    assert await world.tombstones() == []
    assert world.metrics.get("nora_errors_total", stage="social_story_expiry") == 1

    world.racing = None
    await world.expiry().tick()
    assert not world.held(sha), "tried again on the next tick"


# ---- bytes stored again after a deletion -----------------------------------------


async def test_a_later_frame_with_the_same_bytes_is_deleted_at_its_own_bound(world) -> None:
    sha = await world.seed("s1", data=b"one picture, twice")
    world.clock.days(1 + MAX)
    await world.expiry().tick()
    assert not world.held(sha)

    again = await world.seed("s2", data=b"one picture, twice")
    assert again == sha and world.held(sha), "posted again: the bytes are back"
    world.clock.days(1)
    await world.expiry().tick()
    assert world.held(sha), "the new frame's bound has not passed"

    world.clock.days(MAX)
    await world.expiry().tick()
    assert not world.held(sha), "the first frame no longer holds them; the second's bound passed"
    assert [t[0] for t in await world.tombstones()] == [sha, sha]


async def test_a_frame_recorded_between_a_deletion_and_its_tombstone_keeps_its_bytes(world) -> None:
    """The deletion is decided, the same bytes are posted again and their row
    lands, then the tombstone is written: the new frame is not gone, and the
    old frame does not hold the bytes for it either."""
    sha = await world.seed("s1", data=b"one picture, twice")
    deleted_at = await world.store.now()
    await world.seed("s2", data=b"one picture, twice")
    await world.store.record_tombstone(sha256=sha, reason="hard_limit", deleted_at=deleted_at)

    world.clock.days(1 + MAX)
    (frame,) = await world.store.frames_past_bound(before=world.clock.now)
    assert (frame.item_id, frame.media) == ("s2", (sha,))
    assert await world.store.held_elsewhere(shas=[sha], letting_go=[]) == {sha}, (
        "s2 stored the bytes again after the deletion was decided: it holds them"
    )
    assert await world.store.held_elsewhere(shas=[sha], letting_go=[("instagram", "s2")]) == set()
