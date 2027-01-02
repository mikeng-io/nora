"""The social stream's Record (`nora.infra.sql.social_stream`) against real
Postgres: the dedupe is a unique index, the marker is a read of append-only
rows, and nothing is ever updated."""

from __future__ import annotations

from asyncio import gather
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa

from nora.domain.lineage import RoomFacts
from nora.domain.media import MediaObject
from nora.domain.social_stream import PARTLY_READ, Counts, MediaItem, SocialItem
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.item_registration import RegistrationScope, SqlItemRegistration
from nora.infra.sql.item_retention import tombstone_items
from nora.infra.sql.media_objects import SqlMediaObjectStore
from nora.infra.sql.schema import MEDIA_OBJECTS, SOCIAL_ITEM, SOCIAL_ITEM_STATE, SOCIAL_PERCEPTION
from nora.infra.sql.social_choice_store import SqlSocialChoiceStore
from nora.infra.sql.social_stream import SqlSocialStreamStore
from nora.memory import wire
from nora.memory.adapters.graph_row_render import render_graph_row
from nora.memory.domain.pass_declarations import declaration
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.persons import Life360Membership
from nora.policy import Policy
from tests.builders import HONG_KONG
from tests.infra.test_item_registration import (
    _PERSON,
    _SECOND,
    _UNIT,
    _FixedRevisions,
    _registration,
)
from tests.infra.test_retrieval_scope import OTHER_ROOM, PERSON, READ, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

T0 = datetime(2026, 10, 5, 9, 0, tzinfo=UTC)


@pytest.fixture
async def stores(clean_pg_url):
    engine = create_sql_engine(clean_pg_url)
    try:
        yield SqlSocialStreamStore(engine), engine
    finally:
        await engine.dispose()


def item(item_id: str = "2001", *, caption: str = "first", kind: str = "post") -> SocialItem:
    return SocialItem(
        network="instagram", item_id=item_id, account="10000001", kind=kind,  # type: ignore[arg-type]
        taken_at=T0, expires_at=T0 + timedelta(hours=24) if kind == "story_frame" else None,
        caption=caption, alt_text=None, media=(MediaItem("image", "https://x"),),
    )


async def rows(engine, item_id: str):
    async with engine.connect() as conn:
        return (await conn.execute(
            sa.select(SOCIAL_ITEM).where(SOCIAL_ITEM.c.item_id == item_id)
        )).all()


async def test_a_second_insert_of_the_same_item_is_not_new_and_changes_nothing(stores) -> None:
    store, engine = stores
    assert await store.insert_item(item(), person="ada", origin="poll", seen_at=T0) is True
    again = item(caption="edited later")
    assert await store.insert_item(
        again, person="ada", origin="backfill", seen_at=T0 + timedelta(hours=1),
    ) is False
    (row,) = await rows(engine, "2001")
    assert (row.caption, row.origin, row.person) == ("first", "poll", "ada")


async def test_the_same_item_id_on_another_network_is_a_different_item(stores) -> None:
    store, _ = stores
    other = SocialItem(**{**item().__dict__, "network": "threads"})
    assert await store.insert_item(item(), person="ada", origin="poll", seen_at=T0)
    assert await store.insert_item(other, person="ada", origin="poll", seen_at=T0)


async def test_a_story_frame_needs_its_expiry(stores) -> None:
    store, _ = stores
    bad = SocialItem(**{**item(kind="story_frame").__dict__, "expires_at": None})
    with pytest.raises(sa.exc.IntegrityError):
        await store.insert_item(bad, person="ada", origin="poll", seen_at=T0)


async def test_the_marker_is_the_probe_value_of_the_last_advancing_story_read(stores) -> None:
    store, _ = stores
    assert await store.read_marker(network="instagram", person="ada") is None
    await store.record_poll(
        network="instagram", person="ada", stage="probe", outcome="story_due",
        latest_reel_media=100,
    )
    # A probe alone moves nothing; only a completed story read does.
    assert await store.read_marker(network="instagram", person="ada") is None
    await store.record_poll(
        network="instagram", person="ada", stage="story", outcome="read_ok",
        latest_reel_media=100, advanced_marker=True,
    )
    assert await store.read_marker(network="instagram", person="ada") == 100
    await store.record_poll(
        network="instagram", person="ada", stage="story", outcome="error",
        latest_reel_media=200, advanced_marker=False,
    )
    assert await store.read_marker(network="instagram", person="ada") == 100
    await store.record_poll(
        network="instagram", person="ada", stage="story", outcome="read_ok",
        latest_reel_media=200, advanced_marker=True,
    )
    assert await store.read_marker(network="instagram", person="ada") == 200
    assert await store.read_marker(network="instagram", person="bea") is None
    assert await store.read_marker(network="threads", person="ada") is None


async def test_last_counts_advance_only_with_a_row_that_advanced_them(stores) -> None:
    store, _ = stores
    assert await store.last_counts(network="instagram", person="ada") is None
    await store.record_poll(
        network="instagram", person="ada", stage="probe", outcome="unchanged",
        media_count=10, total_clips_count=2, advanced_counts=True,
    )
    # The probe that made a list read due, and the list read that then
    # failed: the rise is still due on the next probe.
    await store.record_poll(
        network="instagram", person="ada", stage="probe", outcome="items_due",
        media_count=11, total_clips_count=2,
    )
    await store.record_poll(
        network="instagram", person="ada", stage="items", outcome="backed_off",
    )
    await store.record_poll(
        network="instagram", person="ada", stage="probe", outcome="partial",
    )
    assert await store.last_counts(network="instagram", person="ada") == Counts(10, 2)
    await store.record_poll(
        network="instagram", person="ada", stage="items", outcome="read_ok",
        media_count=11, total_clips_count=2, advanced_counts=True,
    )
    assert await store.last_counts(network="instagram", person="ada") == Counts(11, 2)
    await store.record_poll(
        network="instagram", person="ada", stage="probe", outcome="count_fell",
        media_count=9, total_clips_count=2, advanced_counts=True,
    )
    assert await store.last_counts(network="instagram", person="ada") == Counts(9, 2)
    assert await store.last_counts(network="instagram", person="bea") is None


async def test_an_unknown_outcome_is_refused(stores) -> None:
    store, _ = stores
    with pytest.raises(sa.exc.IntegrityError):
        await store.record_poll(
            network="instagram", person="ada", stage="probe", outcome="great",
        )


async def test_an_items_current_state_is_its_latest_row(stores) -> None:
    store, _ = stores
    assert await store.item_state(network="instagram", item_id="2001") is None
    await store.record_state(network="instagram", item_id="2001", state="gone", reason="deleted")
    assert await store.item_state(network="instagram", item_id="2001") == "gone"
    await store.record_state(network="instagram", item_id="2001", state="hidden")
    assert await store.item_state(network="instagram", item_id="2001") == "hidden"
    assert await store.item_state(network="instagram", item_id="2002") is None


async def test_a_place_row_is_the_current_place_and_hides_nothing(stores) -> None:
    """A tag changed after the item was recorded is a `place` row: the latest
    one is the current place (None: removed), the recorded one stands until
    then, and no reader takes a place row for gone or hidden."""
    store, _ = stores
    assert await store.insert_item(
        item("2001"), person="ada", origin="poll", seen_at=T0, media_ref="a1" * 32,
        location="Placeholder Square",
    )
    assert await store.insert_item(item("2002"), person="ada", origin="poll", seen_at=T0)
    ids = ["2001", "2002", "2003"]
    assert await store.current_places(network="instagram", item_ids=ids) == {
        "2001": {"Placeholder Square"}, "2002": {None},
    }
    await store.record_place(network="instagram", item_id="2001", place="Placeholder Pier")
    await store.record_place(network="instagram", item_id="2002", place="Placeholder Hill")
    await store.record_place(network="instagram", item_id="2001", place=None)
    assert await store.current_places(network="instagram", item_ids=ids) == {
        "2001": {None}, "2002": {"Placeholder Hill"},
    }
    assert await store.item_state(network="instagram", item_id="2001") is None
    assert [u.item_id for u in await store.unperceived(since=T0, limit=10)] == ["2001"]
    # Through any time after the inserts: `recorded_at` is the database's clock.
    later = int((datetime.now(UTC) + timedelta(days=1)).timestamp() * 1000)
    posted = await store.posted(persons={"ada"}, through_ms=later)
    assert len(posted.items) == 2, "both items still count on the daybook"

    await store.record_state(network="instagram", item_id="2001", state="hidden")
    await store.record_place(network="instagram", item_id="2001", place="Placeholder Bay")
    assert await store.item_state(network="instagram", item_id="2001") == "hidden", (
        "a later place row does not un-hide it"
    )
    assert await store.unperceived(since=T0, limit=10) == []


async def test_a_post_shows_what_its_pictures_show(scenario) -> None:
    engine = scenario.engine
    scenario.policy = Policy(tuple(
        replace(room, location=room.primary_id == ROOM, persons=frozenset({PERSON}))
        for room in scenario.policy.rooms() if room.primary_id in (ROOM, OTHER_ROOM)
    ))
    scenario.persons = replace(scenario.persons, life360=(
        Life360Membership(PERSON, "generated-member", "generated-circle"),
    ))
    registration = SqlItemRegistration(RegistrationScope(scenario.policy, scenario.persons),
                                       _FixedRevisions())
    store = SqlSocialStreamStore(engine, registration=registration)
    media = SqlMediaObjectStore(engine)
    taken = await store.now()
    photo, clip, unread = "a1" * 32, "b2" * 32, "c3" * 32
    for sha, mime in ((photo, "image/png"), (clip, "video/mp4"), (unread, "image/jpeg")):
        assert await media.save(obj=MediaObject(
            sha256=sha, media_type=mime, size=8, source="inbound",
            description="", created_at_ms=int(taken.timestamp() * 1000),
        ))
    story = replace(item("carousel", kind="story_frame", caption="An evening out"), taken_at=taken,
                    alt_text="Generated alt text", expires_at=taken + timedelta(hours=24))
    await store.insert_item(story, person=PERSON, origin="poll", seen_at=taken,
                            media_ref=f"{photo},{clip},{unread}", location="Old tag")
    await store.insert_item(replace(item("empty", kind="reel"), taken_at=taken),
                            person=PERSON, origin="poll", seen_at=taken)
    await store.insert_item(replace(item("forgotten-reel", kind="reel"), taken_at=taken),
                            person=PERSON, origin="poll", seen_at=taken, media_ref=clip)
    [record] = await rows(engine, "carousel")
    [empty] = await rows(engine, "empty")
    [forgotten_reel] = await rows(engine, "forgotten-reel")
    before = await store.now()

    async def read(graph_id, clock=None, *, reading=READ, system_time=False):
        ceiling = None if system_time else clock
        result = await scenario.service().retrieve(
            reading, RetrievalAnchors(graph_ids=(graph_id,)),
            declaration("wake").bounds(clock or await store.now(), clock=ceiling),
            as_of=clock if system_time else None,
        )
        return [row for row in result.rows if row.graph_id == graph_id]

    async def rendered(graph_id, clock=None, **how):
        now = clock or await store.now()
        [row] = await read(graph_id, clock, **how)
        room = RoomFacts("signal", frozenset({ROOM}), UNIT, frozenset({PERSON}))
        return render_graph_row(row, now=now, reading_room=room, dm_rooms=frozenset(),
                                zone=HONG_KONG)

    first = await rendered(record.graph_id, before)
    for fragment in ("story frame", "An evening out", "Generated alt text", "Old tag"):
        assert fragment in first
    assert first.count("not read yet") == 3
    restricted = await rendered(record.graph_id, before,
                                reading=replace(READ, conversation_id=OTHER_ROOM))
    assert "An evening out" in restricted and "Old tag" not in restricted
    no_media = await rendered(empty.graph_id)
    assert "reel" in no_media and "media were not kept" in no_media

    await store.record_place(network="instagram", item_id=story.item_id, place="New tag")
    async with engine.begin() as conn:
        planes = await registration.planes(conn, SOCIAL_ITEM_STATE, unit="other-unit",
                                           occurred_at=taken, stimulate=False)
        await conn.execute(sa.insert(SOCIAL_ITEM_STATE).values(
            network="instagram", item_id=story.item_id, source_state="place",
            place="Another unit tag", **planes,
        ))
    attempt = {"network": "instagram", "item_id": story.item_id, "person": PERSON,
               "units": (UNIT,), "origin": "poll"}
    await store.record_perception(**attempt, outcome="capped", calls=0, at=await store.now())
    capped = await store.now()
    assert (await rendered(record.graph_id, capped)).count("not read yet") == 3

    assert await media.comprehend(sha256=photo, title="A plate", description="A blue plate",
                                  content="", model="fixture")
    assert await media.comprehend(sha256=clip, title="", description="",
                                  content="A kettle steaming", model="fixture")
    await store.record_perception(**attempt, outcome="failed", calls=2, at=await store.now())
    read_at = await store.now()
    await store.record_tombstone(sha256=photo, reason="hard_limit", deleted_at=read_at)
    live = await rendered(record.graph_id)
    assert "New tag" in live and "Another unit tag" not in live and "Old tag" not in live
    assert live.index("A blue plate") < live.index("A kettle steaming") < live.index(
        "could not be read",
    )
    assert live.count("image") == 2 and "video" in live and "media were not kept" not in live
    assert await rendered(record.graph_id, before) == first
    at_read = await rendered(record.graph_id, read_at)
    assert "A blue plate" in at_read and "A kettle steaming" in at_read and "New tag" in at_read
    historical = await rendered(record.graph_id, read_at, system_time=True)
    assert "A blue plate" in historical and "A kettle steaming" in historical
    assert "New tag" in historical and "could not be read" in historical

    await store.record_place(network="instagram", item_id=story.item_id, place=None)
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO graph_media_revocation (unit, sha256, owner_kind, owner_id) "
            "VALUES (:unit, :sha256, 'social_item', :owner)",
        ), {"unit": UNIT, "sha256": clip, "owner": str(record.id)})
    for clock in (None, read_at):
        rendered_row = await rendered(record.graph_id, clock)
        assert "A kettle steaming" not in rendered_row and "A blue plate" in rendered_row
        assert rendered_row.count("could not be read") == 1 and "video" not in rendered_row
        all_forgotten = await rendered(forgotten_reel.graph_id, clock)
        assert "reel" in all_forgotten and "media" not in all_forgotten
    assert "New tag" not in await rendered(record.graph_id)
    for state, post in (("hidden", record), ("gone", empty)):
        assert await read(post.graph_id) and await read(post.graph_id, read_at)
        await store.record_state(network="instagram", item_id=post.item_id, state=state)
        assert await read(post.graph_id) == await read(post.graph_id, read_at) == []
        assert await read(post.graph_id, read_at, system_time=True) == []


@pytest.mark.parametrize("later", ("delete", "save"))
async def test_a_posts_media_matches_its_live_read_at_the_clock(scenario, later) -> None:
    engine = scenario.engine
    registration = SqlItemRegistration(RegistrationScope(scenario.policy, scenario.persons),
                                       _FixedRevisions())
    store = SqlSocialStreamStore(engine, registration=registration)
    media = SqlMediaObjectStore(engine)
    taken = await store.now()
    obj = MediaObject(sha256="d4" * 32, media_type="video/mp4", size=8, source="inbound",
                      description="", created_at_ms=int(taken.timestamp() * 1000))
    if later == "delete":
        assert await media.save(obj=obj)
        assert await media.comprehend(sha256=obj.sha256, title="A kettle", description="Boiling",
                                      content="", model="fixture")
    post = replace(item("clock-post"), taken_at=taken)
    assert await store.insert_item(post, person=PERSON, origin="poll", seen_at=taken,
                                   media_ref=obj.sha256)
    [record] = await rows(engine, post.item_id)
    anchors = RetrievalAnchors(graph_ids=(record.graph_id,))

    async def read(clock=None):
        bounds = declaration("wake").bounds(await store.now(), clock=clock)
        result = await scenario.service().retrieve(READ, anchors, bounds)
        [row] = [row for row in result.rows if row.graph_id == record.graph_id]
        return row.content

    at = await store.now()
    first = await read()
    if later == "delete":
        assert first["media"] == [{"kind": "video", "title": "A kettle", "description": "Boiling"}]
        async with engine.begin() as conn:
            await conn.execute(sa.delete(MEDIA_OBJECTS).where(MEDIA_OBJECTS.c.sha256 == obj.sha256))
    else:
        assert first["media"] == [{"kind": "media", "status": "not read yet"}]
        assert await media.save(obj=obj)
    assert await read() != first
    assert await read(at) == first


async def test_a_reading_raises_only_the_copy_that_has_not_been_forgotten(stores) -> None:
    _, engine = stores
    registration = _registration(multiple=True)
    store = SqlSocialStreamStore(engine, registration=registration)
    post = item("forgotten-post")
    assert await store.insert_item(post, person=_PERSON, origin="poll", seen_at=T0,
                                   media_ref="a1" * 32)
    copies = {r.unit: r.graph_id for r in await rows(engine, post.item_id)}
    await wire.memory_intake(engine, registration, zone=HONG_KONG).forget(
        unit=_SECOND, author=_PERSON, targets=(copies[_SECOND],), at=T0,
    )
    await store.record_perception(network="instagram", item_id=post.item_id, person=_PERSON,
                                  units=(_UNIT, _SECOND), origin="poll", outcome="ok", calls=1,
                                  at=T0 + timedelta(minutes=40))
    stimuli = SqlGraphStimuli(engine)
    for unit, expected in ((_UNIT, ["", "media_reading"]), (_SECOND, [""])):
        assert [s.occurrence for s in await stimuli.read(unit)
                if s.graph_id == copies[unit]] == expected


async def test_a_post_read_in_part_is_raised_once_and_not_again_when_the_rest_lands(stores) -> None:
    _, engine = stores
    store = SqlSocialStreamStore(engine, registration=_registration())
    for key in ("partly", "never"):
        assert await store.insert_item(item(key), person=_PERSON, origin="poll", seen_at=T0,
                                       media_ref="a1" * 32)
    attempt = {"network": "instagram", "person": _PERSON, "units": (_UNIT,), "origin": "poll",
               "calls": 1, "at": T0 + timedelta(minutes=40)}
    ids = {key: (await rows(engine, key))[0].graph_id for key in ("partly", "never")}

    async def raised(key):
        return [row.occurrence for row in await SqlGraphStimuli(engine).read(_UNIT)
                if row.graph_id == ids[key]].count("media_reading")

    await store.record_perception(**attempt, item_id="partly", outcome="unavailable",
                                  reason=f"{PARTLY_READ}vision")
    await store.record_perception(**attempt, item_id="never", outcome="failed", reason="vision")
    assert (await raised("partly"), await raised("never")) == (1, 0)
    await store.record_perception(**attempt, item_id="partly", outcome="ok")
    assert await raised("partly") == 1


async def test_a_part_read_post_of_somebody_who_said_no_meanwhile_is_not_raised(stores) -> None:
    _, engine = stores
    off = frozenset()

    async def social_off(among):
        return off & frozenset(among)

    store = SqlSocialChoiceStore(engine, social_off=social_off, registration=_registration())
    assert await store.insert_item(item("post"), person=_PERSON, origin="poll", seen_at=T0,
                                   media_ref="a1" * 32)
    off = frozenset({_PERSON})
    await store.record_perception(
        network="instagram", item_id="post", person=_PERSON, units=(_UNIT,), origin="poll",
        outcome="unavailable", reason=f"{PARTLY_READ}vision", calls=1, at=T0)
    [post] = await rows(engine, "post")
    assert [row.occurrence for row in await SqlGraphStimuli(engine).read(_UNIT)
            if row.graph_id == post.graph_id] == [""]


async def test_a_reading_that_lands_later_is_a_change(stores) -> None:
    _, engine = stores
    store = SqlSocialStreamStore(engine, registration=_registration(multiple=True))
    earlier, read_at = T0, T0 + timedelta(minutes=40)
    media = "a1" * 32
    for key in ("post", "retired", "hidden", "opted-out"):
        assert await store.insert_item(item(key), person=_PERSON, origin="poll", seen_at=T0,
                                       media_ref=media)
    retired = {r.unit: r.graph_id for r in await rows(engine, "retired")}
    async with engine.begin() as conn:
        await tombstone_items(conn, SOCIAL_ITEM, sa.and_(SOCIAL_ITEM.c.item_id == "retired",
                                                       SOCIAL_ITEM.c.unit == _SECOND))
    await store.record_state(network="instagram", item_id="hidden", state="hidden")
    assert await SqlSocialStreamStore(engine).insert_item(
        item("post"), person=_PERSON, origin="poll", seen_at=T0, media_ref=media,
    )
    posts = {r.unit: r.graph_id for r in await rows(engine, "post") if r.graph_id is not None}
    stimuli = SqlGraphStimuli(engine)

    async def scheduled(unit):
        return {(row.graph_id, row.eligible_at, row.occurrence) for row in await stimuli.read(unit)
                if row.source == "social_item" and row.graph_id in {posts[unit], retired[unit]}}

    assert (posts[_UNIT], earlier, "") in await scheduled(_UNIT)
    assert (posts[_SECOND], earlier, "") in await scheduled(_SECOND)
    attempt = {"network": "instagram", "person": _PERSON, "units": ("uncharged-unit",),
               "origin": "poll"}
    for outcome in ("failed", "capped", "unavailable"):
        await store.record_perception(**attempt, item_id="post", outcome=outcome, calls=0,
                                      at=read_at)
    assert all(at == earlier for _, at, _ in await scheduled(_UNIT) | await scheduled(_SECOND))

    await gather(*(store.record_perception(**attempt, item_id="post", outcome="ok", calls=1,
                                          at=read_at) for _ in range(2)))
    await store.record_perception(**attempt, item_id="retired", outcome="ok", calls=1, at=read_at)
    await store.record_perception(**attempt, item_id="hidden", outcome="ok", calls=1, at=read_at)
    opted_out = SqlSocialStreamStore(engine, opted_out=frozenset({_PERSON}))
    await opted_out.record_perception(**attempt, item_id="opted-out", outcome="ok", calls=1,
                                      at=read_at)
    attempts = SOCIAL_PERCEPTION.c
    async with engine.connect() as conn:
        landed = dict((await conn.execute(sa.select(
            attempts.item_id, sa.func.min(attempts.recorded_at),
        ).where(attempts.outcome == "ok").group_by(attempts.item_id))).all())
    for unit, expected in ((_UNIT, {posts[_UNIT], retired[_UNIT]}), (_SECOND, {posts[_SECOND]})):
        raised = [row for row in await stimuli.read(unit) if row.source == "social_item"
                  and row.eligible_at != earlier]
        assert {row.graph_id for row in raised} == expected
        assert len(raised) == len(expected)
        assert all(row.source == "social_item" and row.occurrence for row in raised)
        for row in raised:
            key = "post" if row.graph_id == posts[unit] else "retired"
            assert row.eligible_at == landed[key] > read_at
    assert await stimuli.read("uncharged-unit") == ()
