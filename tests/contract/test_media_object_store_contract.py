"""`MediaObjectStore` has two implementations — `SqlMediaObjectStore` and
`nora.testing.FakeMediaObjectStore` — so it gets one suite both pass
(CLAUDE.md), and the reason the fake cannot quietly drift from Postgres.

Why this suite exists at all (R-C): without one shared fake, each test file
writes its own, and the tools built on the port (`media_search`, `media_send`)
are green against whichever semantics their file invents. The properties below
are the ones those tools rely on, pinned against the real
`ilike`-over-`provenance::text` query.

Database scoped to the MODULE, truncated between tests (CLAUDE.md's
contract-suite rule): the isolation this needs is «no rows from the last
test», not «no schema from the last test».
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.media import MediaObject
from nora.domain.ports import MediaObjectStore
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.testing import FakeMediaObjectStore

CAT = "aabbcc" + "0" * 58
CAT_TWIN = "aabbcc" + "f" * 58          # shares the 6-hex handle with CAT
DOG = "112233" + "0" * 58
PHOTO = "ddeeff" + "0" * 58
ROOM, OTHER_ROOM = "signal:g1", "signal:g2"


def _obj(
    sha256: str = CAT, *, prompt: str = "a cat on a sofa", source: str = "generated",
    description: str | None = None, created_at_ms: int = 1_700_000_000_000,
) -> MediaObject:
    return MediaObject(
        sha256=sha256, media_type="image/png", size=4, source=source,
        description=prompt if description is None else description,
        provenance={"prompt": prompt, "title": prompt[:80], "platform": "signal",
                    "conversation_id": "g1"},
        created_at_ms=created_at_ms,
    )


async def _search(store: MediaObjectStore, query: str, **more: Any) -> tuple[MediaObject, ...]:
    """What a search within the room of `_obj` finds, from an index that could be read."""
    found = await store.lookup_search(query=query, rooms=(ROOM,), **more)
    assert found.available
    return tuple(found.objects.values())


async def _prefix(store: MediaObjectStore, handle: str, **more: Any) -> list[str]:
    found = await store.lookup_prefix(handle=handle, rooms=(ROOM,), **more)
    assert found.available
    return list(found.objects)


@pytest.fixture(scope="module")
def _media_db(pg_module_url: str) -> str:
    return pg_module_url


@pytest.fixture(params=["fake", "sql"])
async def store(request: Any) -> AsyncIterator[MediaObjectStore]:
    if request.param == "fake":
        yield FakeMediaObjectStore()
        return
    engine = create_sql_engine(request.getfixturevalue("_media_db"))
    try:
        yield SqlMediaObjectStore(engine)
    finally:
        async with engine.begin() as conn:
            # A reset, not a write: TRUNCATE is refused unless capture is off
            # (migration 0068, nora.infra.sql.history.CAPTURE_SETTING).
            await conn.execute(sa.text("SET LOCAL nora.row_history = 'off'"))
            await conn.execute(sa.text("truncate media_objects"))
        await engine.dispose()


@pytest.fixture(params=["fake", "sql"])
async def broken(request: Any) -> AsyncIterator[MediaObjectStore]:
    """A store whose database is unreachable — the fake's `fail` switch, and the
    SQL store pointed at a port nothing listens on."""
    if request.param == "fake":
        yield FakeMediaObjectStore(fail=True)
        return
    engine = create_sql_engine("postgresql+asyncpg://u:p@127.0.0.1:1/dead")
    try:
        yield SqlMediaObjectStore(engine)
    finally:
        await engine.dispose()


def test_both_implementations_satisfy_the_port() -> None:
    assert isinstance(FakeMediaObjectStore(), MediaObjectStore)
    assert isinstance(
        SqlMediaObjectStore(create_sql_engine("postgresql+asyncpg://u:p@127.0.0.1:1/x")),
        MediaObjectStore,
    )


async def test_an_unknown_object_is_a_miss_on_every_read(store):
    assert await store.get(sha256=CAT) is None
    assert await _prefix(store, "aabbcc") == []
    assert await _search(store, "cat") == ()
    assert await _search(store, "") == ()


async def test_a_saved_object_reads_back_whole(store):
    obj = _obj()
    assert await store.save(obj=obj) is True
    assert await store.get(sha256=CAT) == obj


async def test_save_is_first_source_wins_and_still_answers_true(store):
    """`on_conflict_do_nothing` on `sha256`: the bytes' birth record is written
    once. A second writer — the same photo forwarded into another room, a
    describer re-seeing it — must neither overwrite nor be told it failed
    (a False would make custody count a healthy write as an error)."""
    first = _obj(source="inbound", prompt="", description="")
    second = _obj(source="generated", prompt="a cat on a sofa")
    assert await store.save(obj=first) is True
    assert await store.save(obj=second) is True
    got = await store.get(sha256=CAT)
    assert got is not None
    assert got.source == "inbound"
    assert got.description == ""


async def test_search_matches_a_word_in_the_description_case_insensitively(store):
    await store.save(obj=_obj(CAT, prompt="A Cat on a sofa"))
    await store.save(obj=_obj(DOG, prompt="a dog in the park"))
    hits = await _search(store, "cat")
    assert [h.sha256 for h in hits] == [CAT]


async def test_search_matches_a_word_carried_only_by_the_provenance(store):
    """The SQL query reads `description` OR `provenance::text`; a generated
    image whose description was rewritten by a describer is still findable by
    the prompt that made it."""
    await store.save(obj=_obj(CAT, prompt="birthday card for miles", description="a greeting card"))
    hits = await _search(store, "birthday")
    assert [h.sha256 for h in hits] == [CAT]


async def test_search_ands_every_word_in_any_order(store):
    await store.save(obj=_obj(CAT, prompt="birthday card for miles"))
    await store.save(obj=_obj(DOG, prompt="birthday cake"))
    assert [h.sha256 for h in await _search(store, "miles birthday")] == [CAT]
    assert await _search(store, "birthday sofa") == ()


async def test_an_empty_query_lists_the_newest_first_up_to_the_limit(store):
    await store.save(obj=_obj(CAT, created_at_ms=1_000))
    await store.save(obj=_obj(DOG, prompt="a dog", created_at_ms=3_000))
    await store.save(obj=_obj(PHOTO, prompt="a photo", created_at_ms=2_000))
    assert [h.sha256 for h in await _search(store, "")] == [DOG, PHOTO, CAT]
    assert [h.sha256 for h in await _search(store, "", limit=2)] == [DOG, PHOTO]


async def test_search_can_be_scoped_to_sources(store):
    """`media_search` searches Nora's OWN media and never inbound rows — other
    people's photos are not her library (DEC-138). The scope is the caller's
    to set; the store must honour it exactly."""
    await store.save(obj=_obj(CAT, prompt="a cat", source="generated"))
    await store.save(obj=_obj(DOG, prompt="a cat", source="inbound"))
    hits = await _search(store, "cat", sources=("generated", "fetched"))
    assert [h.sha256 for h in hits] == [CAT]
    everything = await _search(store, "cat")
    assert {h.sha256 for h in everything} == {CAT, DOG}


async def test_lookup_search_keeps_order_scope_and_age(store):
    """Newest first, within the sources asked for, and `since_ms` keeps only objects created at
    or after it."""
    await store.save(obj=_obj(CAT, prompt="a cat", created_at_ms=1_000))
    await store.save(obj=_obj(DOG, prompt="a cat", created_at_ms=3_000))
    await store.save(obj=_obj(PHOTO, prompt="a cat", source="inbound", created_at_ms=2_000))
    found = await _search(store, "cat", sources=("generated", "fetched"))
    assert [h.sha256 for h in found] == [DOG, CAT]
    assert [h.sha256 for h in await _search(store, "cat", since_ms=2_000)] == [DOG, PHOTO]
    assert await _search(store, "sofa") == ()


async def test_by_prefix_surfaces_every_collision_newest_first(store):
    """A 6-hex handle shared by two objects is a QUESTION for the caller
    (`media_send` answers `ambiguous`), never a silent first pick — so the
    store must return BOTH, and the window must not hide the second."""
    await store.save(obj=_obj(CAT, prompt="cat one", created_at_ms=1_000))
    await store.save(obj=_obj(CAT_TWIN, prompt="cat two", created_at_ms=2_000))
    await store.save(obj=_obj(DOG, prompt="a dog"))
    assert await _prefix(store, "aabbcc") == [CAT_TWIN, CAT]
    assert await _prefix(store, "aabbcc", limit=1) == [CAT_TWIN]
    assert await _prefix(store, "ffffff") == []


def _in(room: dict[str, object] | None, sha256: str, at_ms: int) -> MediaObject:
    return MediaObject(sha256=sha256, media_type="image/png", size=4, source="generated",
                       description="a cat", provenance=room, created_at_ms=at_ms)


async def test_only_the_rooms_asked_for_are_searched_and_before_the_limit(store):
    """Newer rows of another room do not push an open one out of a short answer."""
    other: dict[str, object] = {"platform": "signal", "conversation_id": "g2"}
    for index in range(3):
        await store.save(obj=_in(other, f"aabbcc{index}" + "1" * 57, 5_000 + index))
    await store.save(obj=_obj(CAT, created_at_ms=1_000))
    found = await store.lookup_search(query="", rooms=(ROOM,), limit=2)
    assert list(found.objects) == [CAT]
    held = await store.lookup_prefix(handle="aabbcc", rooms=(ROOM,), limit=2)
    assert list(held.objects) == [CAT]
    both = await store.lookup_search(query="", rooms=(ROOM, OTHER_ROOM), limit=10)
    assert len(both.objects) == 4


@pytest.mark.parametrize("provenance", [
    None, {}, {"platform": "signal"}, {"conversation_id": "g1"},
    {"platform": "", "conversation_id": "g1"}, {"platform": "signal", "conversation_id": ""},
    {"platform": None, "conversation_id": "g1"},
])
async def test_a_row_that_names_no_room_is_in_none(store, provenance):
    await store.save(obj=_in(provenance, CAT, 1_000))
    rooms = (ROOM, "signal:", ":g1", "None:g1", "g1")
    searched = await store.lookup_search(query="", rooms=rooms)
    held = await store.lookup_prefix(handle="aabbcc", rooms=rooms)
    assert searched.available and held.available
    assert (dict(searched.objects), dict(held.objects)) == ({}, {})


async def test_no_room_at_all_finds_nothing(store):
    await store.save(obj=_obj(CAT))
    searched = await store.lookup_search(query="", rooms=())
    held = await store.lookup_prefix(handle="aabbcc", rooms=())
    assert (searched.available, dict(searched.objects), dict(held.objects)) == (True, {}, {})


async def test_an_unreachable_database_answers_false_and_empty_and_never_raises(broken):
    """The SQL store's `except Exception` arms: a write that could not land answers False (media
    stays deliverable), and no read finds anything. The tools above turn that into
    `unavailable`; a raise here would surface as a turn failure instead."""
    assert await broken.save(obj=_obj()) is False
    assert await broken.get(sha256=CAT) is None
    # A search and a prefix read say that nobody could look, never that there is nothing.
    searched = await broken.lookup_search(query="cat", rooms=(ROOM,))
    assert (searched.available, dict(searched.objects)) == (False, {})
    unread = await broken.lookup_prefix(handle="aabbcc", rooms=(ROOM,))
    assert (unread.available, dict(unread.objects)) == (False, {})
    # `comprehend` runs in a SPAWNED task, where an exception would surface
    # only as a done-callback log line. A lost comprehension costs one re-read
    # on the next sighting and must never cost anything else.
    assert await broken.comprehend(
        sha256=CAT, title="a cat", description="a cat", content="", model="glm",
    ) is False


# ---- the comprehension verb ------------------------------------------------
#
# `save` is first-source-wins and `comprehend` is an upsert, and the pair has
# to hold in BOTH orders because the two writers race by design: custody writes
# the index row INLINE (the handle is a promise the bytes are retrievable) and
# the model pass is SPAWNED, so a fast model on a slow disk arrives first.


async def test_a_comprehension_lands_on_a_row_custody_already_wrote(store):
    await store.save(obj=_obj(CAT, source="inbound", prompt="", description=""))

    assert await store.comprehend(
        sha256=CAT, title="a plate of noodles",
        description="a bowl of wonton noodles on a marble table",
        content="生記粥麵", model="glm",
    ) is True

    got = await store.get(sha256=CAT)
    assert got is not None
    assert (got.title, got.description, got.content) == (
        "a plate of noodles",
        "a bowl of wonton noodles on a marble table",
        "生記粥麵",
    )
    assert got.describe_model == "glm"
    assert got.comprehended is True


async def test_a_comprehension_that_beats_custody_creates_the_row(store):
    """The spawned read finishing before the inline index write is not an
    error — it is the ordinary race. A plain UPDATE would silently drop the
    comprehension."""
    assert await store.comprehend(
        sha256=DOG, title="a dog", description="a dog in the park",
        content="", model="glm",
    ) is True

    got = await store.get(sha256=DOG)
    assert got is not None
    assert got.title == "a dog"


async def test_custody_repairs_the_shell_a_winning_read_left_behind(store):
    """And the row it leaves is a SHELL — `media_type=""`, `size=0`,
    `created_at_ms=0`, no birth record — because a read knows nothing about
    where the bytes came from. Under a plain `on_conflict_do_nothing` custody
    would have nothing to update and the shell would be permanent: no media type
    for `media_fetch`'s modality gate, no size, and `search`'s
    `created_at_ms DESC` ordering putting it last for all time.

    What custody may NOT do is roll the comprehension back. The read landed
    first; catching up is not overwriting."""
    await store.comprehend(
        sha256=DOG, title="a dog", description="a dog in the park",
        content="woof", model="glm", provenance={"video_capped": True},
    )

    assert await store.save(obj=_obj(
        DOG, source="inbound", prompt="", description="",
        created_at_ms=1_700_000_000_000,
    )) is True

    got = await store.get(sha256=DOG)
    assert got is not None
    assert got.media_type == "image/png", "the shell was repaired"
    assert got.size == 4
    assert got.created_at_ms == 1_700_000_000_000
    assert got.provenance is not None
    assert got.provenance["platform"] == "signal", "the birth record landed"
    assert got.provenance["video_capped"] is True, "and the read's survived"
    assert (got.title, got.description, got.content) == (
        "a dog", "a dog in the park", "woof",
    ), "a read that landed first is never rolled back by custody catching up"


async def test_custody_still_does_not_overwrite_a_real_row(store):
    """The `where` clause's other half, and the property `save` has always had.
    A second writer — the same photo forwarded into another room — must not
    move the birth record. Only a SHELL is repairable."""
    await store.save(obj=_obj(
        CAT, source="inbound", prompt="", description="", created_at_ms=1_000))

    await store.save(obj=_obj(
        CAT, source="generated", prompt="a cat on a sofa", created_at_ms=9_000))

    got = await store.get(sha256=CAT)
    assert got is not None
    assert got.source == "inbound"
    assert got.created_at_ms == 1_000


async def test_a_comprehension_never_overwrites_the_birth_record(store):
    """DEC-138: provenance belongs to whoever first held the bytes, and a read
    is not a birth. The chunk record a video read leaves MERGES
    beside it rather than replacing it — a fact about the reading and a fact
    about the birth have to coexist on one row."""
    await store.save(obj=_obj(CAT, source="generated", prompt="a cat on a sofa"))

    await store.comprehend(
        sha256=CAT, title="a cat", description="a cat on a sofa", content="",
        model="glm", provenance={"video_capped": True, "video_chunks": 10},
    )

    got = await store.get(sha256=CAT)
    assert got is not None
    assert got.source == "generated", "source is never touched by a read"
    assert got.provenance is not None
    assert got.provenance["prompt"] == "a cat on a sofa"
    assert got.provenance["video_capped"] is True
    assert got.provenance["video_chunks"] == 10


async def test_an_uncomprehended_row_says_so(store):
    """All three fields empty is an INDEX ENTRY, not a description of nothing.
    Everything downstream branches on this: the job skips a row that is already
    read, `media_fetch` refuses to serve an empty one as an answer, and the
    transcript renders the bare handle."""
    await store.save(obj=_obj(CAT, source="inbound", prompt="", description=""))
    got = await store.get(sha256=CAT)
    assert got is not None
    assert got.comprehended is False


async def test_search_finds_a_word_carried_only_by_the_title_or_the_content(store):
    """One model pass writes all three fields; an index that could not find
    «the whiteboard that said Q3» would be holding the answer and refusing to
    look at it."""
    await store.save(obj=_obj(CAT, source="inbound", prompt="", description=""))
    await store.comprehend(
        sha256=CAT, title="a whiteboard", description="a photo of a meeting room",
        content="Q3 targets: 40%", model="glm",
    )

    assert [h.sha256 for h in await _search(store, "whiteboard")] == [CAT]
    assert [h.sha256 for h in await _search(store, "Q3")] == [CAT]


# ---- what an EMPTY incoming field may not do (round two F4, round three N7)


async def test_a_resent_voice_note_does_not_wipe_its_own_title(store):
    """Two writers reach `comprehend`: the job, which fills all three, and the
    custody stage's inline voice-note write, which fills `content` alone and
    sends empty title/description/model. Unconditional SETs meant a RESENT
    voice note wiped the title and the describe_model the job had written —
    self-healing only because the already-read gate re-runs the text pass, at
    one extra model call per resend, and not self-healing AT ALL with
    `comprehension = false` or no text model."""
    await store.comprehend(
        sha256=DOG, title="", description="", content="喂你今日得唔得閒啊",
        model="",
    )
    await store.comprehend(
        sha256=DOG, title="asking about tonight",
        description="a voice note about dinner", content="喂你今日得唔得閒啊",
        model="glm",
    )

    # The resend: custody writes the words again, with nothing else.
    await store.comprehend(
        sha256=DOG, title="", description="", content="喂你今日得唔得閒啊",
        model="",
    )

    got = await store.get(sha256=DOG)
    assert got is not None
    assert got.title == "asking about tonight"
    assert got.description == "a voice note about dinner"
    assert got.describe_model == "glm"


async def test_a_real_re_read_still_replaces_what_it_finds(store):
    """The control for the guard above: an empty field never clobbers, but a
    NON-empty one must, or a re-read could never correct a bad description."""
    await store.comprehend(
        sha256=DOG, title="a cat", description="a cat", content="", model="v1")
    await store.comprehend(
        sha256=DOG, title="a dog", description="a dog in a park", content="",
        model="v2")

    got = await store.get(sha256=DOG)
    assert got is not None
    assert (got.title, got.description, got.describe_model) == (
        "a dog", "a dog in a park", "v2")


async def test_a_video_with_no_description_still_records_its_describer(store):
    """**The shipped config's own path.** `comprehension_text_model = ""` makes
    a video read produce `description=""` beside a full timecoded `content`,
    and custody always writes the row first — so a guard keyed on the
    DESCRIPTION alone would never record the video model that did the read,
    leaving `describe_model` NULL for every clip on the default config; that is
    the column an operator reads to find out which describer produced what."""
    await store.save(obj=_obj(
        DOG, source="inbound", prompt="", description="",
        created_at_ms=1_700_000_000_000))

    await store.comprehend(
        sha256=DOG, title="", description="",
        content="0:00 — a car pulls away", model="k3-256k")

    got = await store.get(sha256=DOG)
    assert got is not None
    assert got.describe_model == "k3-256k"
    assert got.content == "0:00 — a car pulls away"


async def test_a_lookup_reads_many_rows_and_says_whether_it_could(store):
    """`get` answers `None` for a missing row and for an unreachable database
    alike — correct for its callers, and useless to the render join, which has
    to tell «ten photos nobody has read» from «the index is down». `lookup` is
    the port method with that axis."""
    await store.save(obj=_obj(CAT, prompt="a cat"))
    await store.save(obj=_obj(DOG, prompt="a dog"))

    got = await store.lookup(sha256s=(CAT, DOG, PHOTO))

    assert got.available is True
    assert set(got.objects) == {CAT, DOG}, "a missing row is simply absent"
    assert got.objects[CAT].description == "a cat"
    assert (await store.lookup(sha256s=())).available is True


async def test_an_unreachable_database_makes_lookup_unavailable(broken):
    """And it carries NO objects: a partial answer to «what does this window
    hold» is one a caller renders as complete."""
    got = await broken.lookup(sha256s=(CAT,))
    assert got.available is False
    assert got.objects == {}


async def test_an_empty_lookup_is_available_even_while_the_store_is_down(broken):
    """No shas is no query, and a query nobody made cannot have failed. Pinned
    on the BROKEN fixture because that is where the two implementations can
    disagree — the SQL store returns before its `try`, so the fake must not
    consult its failure switch first."""
    got = await broken.lookup(sha256s=())
    assert got.available is True
    assert got.objects == {}
