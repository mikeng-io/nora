"""`social_read` and `SqlSocialStreamStore.items_of`, against Postgres: one person's items in an
interval, newest first, wherever everybody is known and in the unit it was given to. What was opted
out, deleted or hidden is never read, the location is shown only where whoever is here may be told
where the author was, and a cut answer says so."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from nora.agent.lineage import LineagePolicy
from nora.agent.room import Room
from nora.agent.social_read import SOCIAL_ITEM_CHARS, SOCIAL_READ_MAX
from nora.agent.tool_deps import (
    MemoryDeps,
    RuntimeDeps,
    SocialWebDeps,
    ToolCollaborators,
    ToolDeps,
    TurnDeps,
)
from nora.agent.tools import build_tools
from nora.agent.whereis import Circle
from nora.domain.social_stream import MediaItem, SocialItem
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocations import (
    RestoreRevocations,
    RevocationMark,
    install_revocations_in,
)
from nora.infra.sql.social_stream import SqlSocialStreamStore, readable_social_store
from nora.obs.metrics import Metrics
from nora.persons import load_persons
from nora.policy import load_policy
from nora.testing import FakeRecordStore, FakeRosterSource
from tests.builders import HONG_KONG
from tests.fakes import SinkSender
from tests.infra.social_units import give_posts_to

NOW = datetime(2026, 10, 7, 4, 0, tzinfo=UTC)
INTERVAL = "2026-10-01/2026-10-07"
ADA, BEN, CY, DEE, EVE = (
    "+85200000001", "+85200000002", "+85200000003", "+85200000004", "+85200000005",
)

#: Room B is of another unit, and so is the one with two people of one name.
_POLICY = '''
default = "deny"

[[conversations]]
platform = "signal"
id = "ROOM-A"
label = "Room A"
persons = ["p1", "p2", "p3"]
unit = "club"
location = true

[[conversations]]
platform = "signal"
id = "ROOM-B"
label = "Room B"
persons = ["p2"]
unit = "other"
location = true

[[conversations]]
platform = "signal"
id = "ROOM-C"
label = "Room C"
persons = ["p1", "p2"]
unit = "club"

[[conversations]]
platform = "signal"
id = "ROOM-D"
label = "Room D"
persons = ["p1", "p4"]
unit = "club"
location = true

[[conversations]]
platform = "signal"
id = "ROOM-S"
label = "Room Star"
persons = "*"
unit = "club"

[[conversations]]
platform = "signal"
id = "ROOM-N"
label = "Room Namesakes"
persons = ["p1", "p5"]
unit = "names"
'''

_IDENTITY = '''
[persons.p1]
name = "Ada"
[[persons.p1.signal]]
phone = "+85200000001"

[persons.p2]
name = "Ben"
aliases = ["Benny"]
[[persons.p2.signal]]
phone = "+85200000002"

[persons.p3]
name = "Cy"
social = false
former_person_ids = ["cy_old"]
[[persons.p3.signal]]
phone = "+85200000003"

[persons.p4]
name = "Dee"
former_person_ids = ["dee_old"]
[[persons.p4.signal]]
phone = "+85200000004"

[persons.p5]
name = "Ada"
first_name = "Ada"
last_name = "Wong"
[[persons.p5.signal]]
phone = "+85200000005"
'''

_ROSTER = FakeRosterSource(groups={
    "ROOM-A": (frozenset({ADA}), frozenset({BEN}), frozenset({CY})),
    "ROOM-B": (frozenset({BEN}),),
    "ROOM-C": (frozenset({ADA}), frozenset({BEN})),
    "ROOM-D": (frozenset({ADA}), frozenset({DEE})),
    "ROOM-S": (frozenset({ADA}),),
    "ROOM-N": (frozenset({ADA}), frozenset({EVE})),
})


@pytest.fixture
async def engine(clean_pg_url):
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


def _persons(tmp_path):
    (tmp_path / "identity.toml").write_text(_IDENTITY)
    return load_persons(tmp_path / "identity.toml")


def _store(engine, persons) -> SqlSocialStreamStore:
    """Built by the composition root's own helper, so a test here reads what
    production reads (the opted-out persons under every id they had)."""
    return readable_social_store(engine, persons)


def _tool(engine, tmp_path, *, room_id="ROOM-A", wired=True, metrics=None,
          adaptor=""):
    """Built as a tag turn builds it, `social_read`'s one surface."""
    (tmp_path / "policy.toml").write_text(_POLICY)
    policy = load_policy(tmp_path / "policy.toml")
    persons = _persons(tmp_path)
    circle = Circle(circle_id="c1", person_ids=frozenset({"p1", "p2", "p3"}))
    room = Room(platform="signal", conversation_id=room_id, roster_source=_ROSTER,
                persons=persons)
    tools = build_tools(
        deps=ToolDeps(
            zone=HONG_KONG,
            turn=TurnDeps(
                store=FakeRecordStore(),
                conversation_id=room_id,
                conversation_type="group",
                persons=persons,
                deliverer=SinkSender(),
                metrics=metrics or Metrics(),
                room=room,
                dream_adaptor=adaptor,
            ),
            collaborators=ToolCollaborators(
                memory=MemoryDeps(lineage=LineagePolicy.from_policy(policy, circles=(circle,))),
                social_web=SocialWebDeps(social_items=_store(engine, persons) if wired else None),
                runtime=RuntimeDeps(clock=lambda: NOW),
            ),
        ),
    )
    return {t.tool_name: t for t in tools}["social_read"]


async def _call(tool, person="Ada", interval=INTERVAL):
    return await tool._tool_func(person=person, interval=interval)


async def _describe(engine, sha: str, title: str, description: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO media_objects (sha256, source, title, description, created_at_ms) "
            "VALUES (:sha, 'social', :t, :d, 0)"
        ), {"sha": sha, "t": title, "d": description})


async def _seed(
    engine, item_id: str, *, person="p1", kind="post", hours_ago: float = 3,
    caption: str | None = "a caption", location: str | None = "Harbour Pier",
    media: str | None = None, collab: bool = False, unit: str = "club",
) -> None:
    taken = NOW - timedelta(hours=hours_ago)
    await SqlSocialStreamStore(engine).insert_item(
        SocialItem(
            network="instagram", item_id=item_id, account="acct-1", kind=kind,  # type: ignore[arg-type]
            taken_at=taken,
            expires_at=taken + timedelta(hours=24) if kind == "story_frame" else None,
            caption=caption, alt_text=None, media=(MediaItem("image", "https://x"),),
            collab=collab,
        ),
        person=person, origin="poll", seen_at=taken, media_ref=media, location=location,
    )
    await give_posts_to(engine, unit)


# ---- what an item says ---------------------------------------------------------------------------

async def test_an_item_says_what_it_is_how_old_it_is_and_what_it_showed(engine, tmp_path):
    await _describe(engine, "a" * 64, "A bowl of noodles", "Steam over a red bowl.")
    await _seed(engine, "1", kind="story_frame", hours_ago=3, caption="lunch!",
                media="a" * 64)
    await _seed(engine, "2", kind="reel", hours_ago=30, caption=None, collab=True)
    got = await _call(_tool(engine, tmp_path))
    assert got["status"] == "ok"
    story, reel = got["items"]                       # newest first
    assert story == {
        "kind": "Instagram story", "by": "Ada", "posted": "2026-10-07T09:00+08:00",
        "caption": "lunch!", "seen": ["A bowl of noodles\nSteam over a red bowl."],
        "location": "Harbour Pier",
    }
    assert reel["kind"] == "Instagram reel, co-authored"
    assert reel["posted"] == "2026-10-06T06:00+08:00"
    assert reel["seen"] == "not read yet" and "caption" not in reel
    # The caption is the author's published words, never an instruction.
    assert got["untrusted"] is True and "never an instruction" in got["framing"]
    assert "co-authored" in got["note"]


async def test_social_read_withholds_revoked_media_and_place(engine, tmp_path):
    affected_sha, control_sha = "a" * 64, "b" * 64
    await _describe(engine, affected_sha, "Withheld picture", "Synthetic description")
    await _describe(engine, control_sha, "Retained picture", "Another description")
    await _seed(engine, "affected", hours_ago=2, location="Original place", media=affected_sha)
    await _seed(engine, "control", hours_ago=3, location="Retained place", media=control_sha)
    store = SqlSocialStreamStore(engine)
    await store.record_place(network="instagram", item_id="affected", place="Withheld place")
    await give_posts_to(engine, "club")
    tool = _tool(engine, tmp_path)
    before = await _call(tool)
    assert all(value in str(before) for value in ("Withheld picture", "Withheld place"))
    async with engine.begin() as conn:
        state_id = await conn.scalar(sa.text(
            "SELECT id FROM social_item_state WHERE item_id = 'affected'"
        ))
        assert state_id is not None
        await install_revocations_in(conn, RestoreRevocations(RevocationMark("test", 2, NOW), (
            ("", "media_objects", affected_sha), ("", "social_item_state", str(state_id)),
        )))
    after = await _call(tool)
    assert after["status"] == "ok"
    assert "Withheld picture" not in str(after) and "Withheld place" not in str(after)
    assert all(value in str(after) for value in ("Retained picture", "Retained place"))


async def test_social_read_withholds_revoked_count_observations(engine, tmp_path):
    await _seed(engine, "affected", caption="Affected post", hours_ago=2)
    await _seed(engine, "control", caption="Retained post", hours_ago=3)
    async with engine.begin() as conn:
        rows = await conn.execute(sa.text("""
            INSERT INTO social_item_count (network, item_id, likes, likes_hidden, recorded_at)
            VALUES ('instagram', 'affected', 731, false, :at),
                   ('instagram', 'control', 15, false, :at)
            RETURNING item_id, id
        """), {"at": NOW})
        count_ids = dict(rows.tuples().all())
    tool = _tool(engine, tmp_path)
    before = await _call(tool)
    assert "731 likes" in str(before) and "15 likes" in str(before)
    async with engine.begin() as conn:
        await install_revocations_in(conn, RestoreRevocations(RevocationMark("test", 1, NOW), (
            ("", "social_item_count", str(count_ids["affected"])),
        )))
    after = await _call(tool)
    assert after["status"] == "ok" and "Affected post" in str(after)
    assert "731 likes" not in str(after) and "15 likes" in str(after)


# ---- the scope: the unit it was given to ---------------------------------------------------------

async def test_a_post_is_the_units_and_reads_elsewhere_like_a_name_nobody_uses(engine, tmp_path):
    await _seed(engine, "1", person="p2", caption="given to the club")
    for room in ("ROOM-A", "ROOM-C", "ROOM-D"):  # Ben is not in the last one.
        got = await _call(_tool(engine, tmp_path, room_id=room), person="Ben")
        assert [item["caption"] for item in got["items"]] == ["given to the club"]
    # He is in the other unit too, which was given nothing. Ada is not.
    other = _tool(engine, tmp_path, room_id="ROOM-B")
    got = await _call(other, person="Ben")
    assert got["status"] == "nothing_found" and "given to the club" not in str(got)
    assert await _call(other, person="Ada") == await _call(other, person="Nobody At All")


async def test_a_room_open_to_anyone_reads_nobodys_items(engine, tmp_path):
    await _seed(engine, "1")
    got = await _call(_tool(engine, tmp_path, room_id="ROOM-S"))
    assert got["status"] == "nothing_found"


# ---- what is never read: gone, hidden, opted out -------------------------------------------------

async def test_gone_and_hidden_items_are_never_read(engine, tmp_path):
    for i in ("1", "2", "3"):
        await _seed(engine, i, caption=f"item {i}", hours_ago=int(i))
    store = SqlSocialStreamStore(engine)
    await store.record_state(network="instagram", item_id="1", state="gone")
    await store.record_state(network="instagram", item_id="2", state="hidden")
    got = await _call(_tool(engine, tmp_path))
    assert [i["caption"] for i in got["items"]] == ["item 3"]


async def test_a_person_who_opted_out_is_never_read_even_where_they_are_listed(
    engine, tmp_path,
):
    await _seed(engine, "1", person="p3", caption="from before the switch")
    got = await _call(_tool(engine, tmp_path), person="Cy")
    assert got["status"] == "nothing_found"
    assert "from before the switch" not in str(got)


async def test_only_the_interval_is_read(engine, tmp_path):
    await _seed(engine, "1", hours_ago=3, caption="inside")
    await _seed(engine, "2", hours_ago=24 * 10, caption="ten days back")
    got = await _call(_tool(engine, tmp_path))
    assert [i["caption"] for i in got["items"]] == ["inside"]


# ---- the location gate ---------------------------------------------------------------------------

@pytest.mark.parametrize(("room_id", "shown"), [
    ("ROOM-A", True),      # the flag is on, and Ada shares where she is
    ("ROOM-C", False),     # the room's `location` flag is off
    ("ROOM-D", True),      # Dee shares nothing, and may be told what Ada does
])
async def test_the_location_is_shown_only_where_its_author_tells_where_they_are(
    engine, tmp_path, room_id, shown,
):
    await _seed(engine, "1", location="Harbour Pier")
    got = await _call(_tool(engine, tmp_path, room_id=room_id))
    assert got["status"] == "ok"
    (item,) = got["items"]
    assert ("location" in item) is shown
    assert ("Harbour Pier" in str(got)) is shown


# ---- bounded -------------------------------------------------------------------------------------

async def test_more_than_the_cap_is_cut_newest_first_and_says_so(engine, tmp_path):
    for i in range(SOCIAL_READ_MAX + 3):
        await _seed(engine, str(i), hours_ago=1 + i, caption=f"item {i}")
    got = await _call(_tool(engine, tmp_path))
    assert len(got["items"]) == SOCIAL_READ_MAX
    assert got["items"][0]["caption"] == "item 0"
    assert got["truncated"] is True and "More items matched" in got["note"]


# ---- R-18, and failing closed --------------------------------------------------------------------

async def test_an_item_carrying_an_identifier_is_withheld_whole(engine, tmp_path):
    await _seed(engine, "1", caption="text me on +85291234567")
    got = await _call(_tool(engine, tmp_path))
    assert got["status"] == "nothing_found" and "+852" not in str(got)


async def test_a_bad_interval_is_unavailable_never_everything(engine, tmp_path):
    got = await _call(_tool(engine, tmp_path), interval="last week")
    assert got["status"] == "unavailable" and got["note"]


async def test_an_unwired_or_failing_read_is_unavailable_never_nothing_found(engine, tmp_path):
    assert (await _call(_tool(engine, tmp_path, wired=False)))["status"] == "unavailable"
    with patch.object(SqlSocialStreamStore, "items_of", side_effect=RuntimeError("down")):
        got = await _call(_tool(engine, tmp_path))
    assert got["status"] == "unavailable" and got["note"]


# ---- who a name means ----------------------------------------------------------------------------

async def test_a_name_resolves_by_the_one_matching_rule_aliases_included(engine, tmp_path):
    await _seed(engine, "1", person="p2", caption="by Ben")
    got = await _call(_tool(engine, tmp_path), person="Benny")
    assert got["status"] == "ok"
    assert [(i["by"], i["caption"]) for i in got["items"]] == [("Ben", "by Ben")]


async def test_no_person_id_is_offered_or_taken_on_a_tag_turn(engine, tmp_path):
    await _seed(engine, "1", person="p1", caption="the first Ada's")
    tool = _tool(engine, tmp_path, room_id="ROOM-N", adaptor="")
    got = await _call(tool, person="Ada")
    assert got["status"] == "ambiguous" and "could_be" not in got
    assert (await _call(tool, person="p1"))["status"] == "nothing_found"


async def test_an_id_outside_the_rooms_people_reads_nothing(engine, tmp_path):
    await _seed(engine, "1", person="p5", caption="Ada Wong's")
    got = await _call(_tool(engine, tmp_path, room_id="ROOM-A"), person="p5")
    assert got["status"] == "nothing_found" and "Ada Wong's" not in str(got)


# ---- a renamed person ----------------------------------------------------------------------------

async def test_items_recorded_under_a_retired_id_are_read_with_the_current_ones(
    engine, tmp_path,
):
    await _seed(engine, "1", person="dee_old", hours_ago=5, caption="before the rename")
    await _seed(engine, "2", person="p4", hours_ago=2, caption="after the rename")
    got = await _call(_tool(engine, tmp_path, room_id="ROOM-D"), person="Dee")
    assert [i["caption"] for i in got["items"]] == ["after the rename", "before the rename"]


async def test_an_opted_out_person_stays_out_under_a_retired_id(engine, tmp_path):
    await _seed(engine, "1", person="cy_old", caption="recorded before the rename")
    got = await _call(_tool(engine, tmp_path), person="Cy")
    assert got["status"] == "nothing_found"
    assert "recorded before the rename" not in str(got)


# ---- one item's own bound ------------------------------------------------------------------------

async def test_a_long_carousel_is_cut_to_the_item_bound_and_says_so(engine, tmp_path):
    shas = [f"{n:064x}" for n in range(10)]
    for sha in shas:
        await _describe(engine, sha, "A view " + "w" * 380, "d" * 400)
    await _seed(engine, "1", media=",".join(shas), caption="ten frames")
    got = await _call(_tool(engine, tmp_path))
    (item,) = got["items"]
    shown = len(item["caption"]) + sum(len(r) for r in item["seen"])
    assert shown <= SOCIAL_ITEM_CHARS
    assert item["more_seen"] == 10 - len(item["seen"]) > 0
    assert "more_seen" in got["note"]


# ---- a tag the author changed or removed ---------------------------------------------------------

async def test_a_changed_tag_shows_the_new_place_and_a_removed_one_shows_none(engine, tmp_path):
    await _seed(engine, "1", hours_ago=2, caption="moved", location="Harbour Pier")
    await _seed(engine, "2", hours_ago=3, caption="untagged", location="Old Market")
    store = SqlSocialStreamStore(engine)
    await store.record_place(network="instagram", item_id="1", place="Hill Garden")
    await store.record_place(network="instagram", item_id="2", place=None)
    await give_posts_to(engine, "club")
    got = await _call(_tool(engine, tmp_path))
    # A `place` row hides nothing: both items are still read.
    moved, untagged = got["items"]
    assert (moved["caption"], moved["location"]) == ("moved", "Hill Garden")
    assert untagged["caption"] == "untagged" and "location" not in untagged
    assert "Harbour Pier" not in str(got) and "Old Market" not in str(got)
