"""Holdings of what happened and what was counted, on real Postgres, through the public door.

The world is the threads world (A and B view the group room, each holds a direct room, only B
views the other room). Every item and aggregate is written with the planes its live writer
gives it: its room in full, its time in `occurred_at`, its author among its identities.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from nora.domain.lineage import ROW, Lineage, LineageEntry
from nora.domain.lineage import message as message_entry
from nora.infra.sql.cognitive_graph_schema import GRAPH_RESTORE_REVOCATION, REGISTRY
from nora.infra.sql.schema import MEDIA_OBJECTS, MESSAGES, METADATA, ROLLUP_BUILD
from nora.memory.domain.holdings import FORMS, NOT_SENT
from nora.memory.domain.registration import AGGREGATE_FAMILIES, ITEM_SOURCES
from tests.infra.test_graph_holdings import (
    NOW,
    SENTENCE,
    Door,
    _iso,
    ago,
    claim,
    edge,
    forget,
    intention,
    make_door,
)
from tests.infra.test_graph_holdings import door as door
from tests.infra.test_graph_holdings import scenario as scenario
from tests.infra.test_graph_threads import DM_A, DM_B, A, B, _Bindings, said_in
from tests.infra.test_retrieval_scope import OTHER_ROOM, ROOM, UNIT

SAID = "words said in the room"


def full(room: str | None) -> str | None:
    return said_in(room) if room else None


async def row(scenario: Any, table: str, key: str, *, room: str | None = ROOM,
              at: datetime | None = None, people: tuple[str, ...] = (), **fields: Any) -> str:
    """One registered item or aggregate of `table`, with the planes its writer gives it."""
    kind = "aggregate" if table in AGGREGATE_FAMILIES else "item"
    when = at or ago(hours=1)
    planes = {
        "graph_id": key, "unit": UNIT, "kind": kind, "writer": "fixture",
        "basis": "computed" if kind == "aggregate" else "observed", "state": "live",
        "exposure": "external", "origin_room": full(room), "identities": list(people),
        "occurred_at": when, "asserted_at": when, "valid_from": when,
    }
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id=key, unit=UNIT, kind=kind, table_name=table))
        await conn.execute(sa.insert(METADATA.tables[table]).values(planes | fields))
    return key


async def message(scenario: Any, key: str, body: str = SAID, *, room: str = ROOM,
                  person: str | None = A, at: datetime | None = None, **fields: Any) -> int:
    """A message as the record store writes it; returns its native id."""
    when = at or ago(hours=1)
    await row(scenario, "messages", key, room=room, at=when,
              people=(person,) if person else (), platform="signal", conversation_id=room,
              conversation_type="dm" if room in (DM_A, DM_B) else "group",
              sender_id=f"sender-{person}", ts=int(when.timestamp() * 1000), body=body,
              person_id=person, **fields)
    async with scenario.engine.begin() as conn:
        return int(await conn.scalar(sa.select(MESSAGES.c.id).where(MESSAGES.c.graph_id == key)))


async def touch(scenario: Any, table: str, key: str, native: int, *, person: str | None = A,
                room: str = ROOM, at: datetime | None = None, **fields: Any) -> str:
    """A reaction, an edit or a removal of message `native`, as its writer touches it."""
    when = at or ago(minutes=50)
    sender = {} if table == "message_edit" else {"sender_id": f"sender-{person}",
                                                 "person_id": person}
    return await row(scenario, table, key, room=room, at=when,
                     people=(person,) if person else (), message_id=native,
                     ts=int(when.timestamp() * 1000), **sender, **fields)


async def media(scenario: Any, key: str, native: int, *, room: str = ROOM,
                person: str = A, at: datetime | None = None) -> str:
    digest = f"{key:0<64}"[:64].replace(":", "0")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(MEDIA_OBJECTS).values(
            sha256=digest, source="fixture", created_at_ms=0, media_type="image/png",
            description=f"a picture: {key}"))
    return await row(scenario, "media_item", key, room=room, at=at or ago(hours=1),
                     people=(person,), message_id=native, sha256=digest, media_type="image/png")


async def social_on(door: Door, *people: str) -> None:
    """Each of `people` has social reading on, as their identity's traits say."""
    registry = door.graph.engine._access.access._registry
    for person in people:
        await registry.ensure_identity(external_id=person, traits={"social": True})


async def every_form(door: Door, scenario: Any) -> dict[str, str]:
    """One visible row of every form that says something, each a minute apart, a message that was
    taken back, and a claim citing the message."""
    await social_on(door, A)
    native = await message(scenario, "item:message", at=ago(minutes=10))
    nora = await message(scenario, "item:nora-message", "Nora's words", person=None,
                         is_nora=1, delivery_status="sent", at=ago(minutes=11))
    keys = {"message": "item:message", "nora": "item:nora-message",
            "media": await media(scenario, "item:media", native, at=ago(minutes=12)),
            "reaction": await touch(scenario, "message_reaction", "item:reaction", native,
                                    person=B, emoji="+1", at=ago(minutes=13)),
            "edit": await touch(scenario, "message_edit", "item:edit", native,
                                body="words as they stand now", at=ago(minutes=14))}
    gone = await message(scenario, "item:gone", "words taken back", at=ago(minutes=15))
    keys["removal"] = await touch(scenario, "message_delete", "item:removal", gone,
                                  at=ago(minutes=16))
    keys["page"] = await row(scenario, "fetched_pages", "item:page", at=ago(minutes=17),
                             conversation_id=ROOM, url="https://example.test/a?token=secret",
                             blob_key="blob/page", fetched_at=ago(minutes=17),
                             expires_at=NOW, provenance="fetched")
    keys["post"] = await row(scenario, "social_item", "item:post", room=None,
                             at=ago(minutes=18), people=(A,), network="instagram",
                             item_id="post-1", person=A, account="fixture-account",
                             source_kind="post", taken_at=ago(minutes=18),
                             seen_at=ago(minutes=18), origin="poll", caption="a caption")
    keys["change"] = await row(scenario, "platform_observation", "item:change",
                               at=ago(minutes=19), people=(A,), contract=1,
                               source_kind="pin", event_id="event-1", source_digest="digest-1",
                               platform="signal", account_key="account", conversation_id=ROOM,
                               object_ref="pin-1", operation="add", actor_status="known",
                               target_message_id=native,
                               received_ms=0, time_quality="bridge_local", payload={},
                               coverage={})
    keys["exchange"] = await row(scenario, "graph_exchange", "aggregate:exchange",
                                 at=ago(minutes=20), people=(A,), platform="signal",
                                 conversation_id=ROOM, first_ts=0, first_id=native, last_ts=0,
                                 last_id=native, text="A: words said",
                                 members=["item:message", "item:nora-message"])
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="fixture", params_sha256="fixture", status="current",
        ).returning(ROLLUP_BUILD.c.id))
    keys["count"] = await row(scenario, "rollup_response", "aggregate:count", at=ago(minutes=21),
                              build_id=build, build_lineage=[], valid_from_ms=0, valid_to_ms=0,
                              as_of_ms=0, message_id=nora, platform="signal",
                              conversation_id=ROOM, sent_ts=0, replies=1, reactions=1, edits=0,
                              follows=0, responders=[A], named_persons=[], outcome="responded")
    keys["object"] = await row(scenario, "platform_object_state", "aggregate:object",
                               at=ago(minutes=22), platform="signal", account_key="account",
                               conversation_id=ROOM, source_kind="poll", object_ref="poll-1",
                               source_state={"question": "Which day?"}, coverage={},
                               ordering="arrival")
    keys["claim"] = await claim(scenario, "claim:cites", at=ago(minutes=5))
    await edge(scenario, keys["claim"], "item:message", "cites")
    await edge(scenario, keys["exchange"], "item:message", "cites")
    await edge(scenario, keys["exchange"], "item:nora-message", "cites")
    return keys


def _shape(item: dict[str, Any]) -> tuple[Any, ...]:
    people = [person["id"] for person in item["people"]]
    room = item["room"]["name"] if item["room"] else None
    return (item["kind"], item["form"], item["by"], people, room, item["state"], item["words"])


async def test_every_form_answers_as_the_table_says(door, scenario):
    """Done when 1: form, by, people, room, state, time and lines in the window; words by id."""
    keys = await every_form(door, scenario)
    page = await door.payload(until=_iso(NOW))
    by_id = {item["id"]: item for item in page["items"]}
    group = "Friday crew"
    assert {key: _shape(by_id[value]) for key, value in keys.items()} == {
        "message": ("item", "message", A, [A], group, None, "not_sent"),
        "nora": ("item", "message", "nora", [], group, None, "not_sent"),
        "media": ("item", "media", A, [A], group, None, "not_sent"),
        "reaction": ("item", "reaction", B, [B], group, None, "not_sent"),
        "edit": ("item", "edit", A, [A], group, None, "not_sent"),
        "removal": ("item", "removal", A, [A], group, None, "not_sent"),
        "page": ("item", "page", "nora", [], group, None, "not_sent"),
        "post": ("item", "post", A, [A], None, None, "not_sent"),
        "change": ("item", "change", None, [A], group, None, "not_sent"),
        "exchange": ("aggregate", "exchange", None, [A], group, None, "not_sent"),
        "count": ("aggregate", "count", None, [], group, None, "not_sent"),
        "object": ("aggregate", "object", None, [], group, None, "not_sent"),
        "claim": ("claim", "situation", None, [], group, "current", "not_sent"),
    }
    assert [item["id"] for item in page["items"]] == [keys[name] for name in (
        "claim", "message", "nora", "media", "reaction", "edit", "removal", "page", "post",
         "change", "exchange", "count", "object")]
    assert by_id[keys["message"]]["at"] == _iso(ago(minutes=10))
    assert by_id[keys["claim"]]["lines"] == [{"type": "cites", "to": keys["message"]}]
    assert by_id[keys["exchange"]]["lines"] == [
        {"type": "cites", "to": keys[name]} for name in ("message", "nora")]
    assert all(item["text"] is None for item in page["items"])
    words = await door.payload(ids=",".join(keys.values()))
    text = {item["id"]: (item["words"], item["text"]) for item in words["items"]}
    assert text == {
        keys["message"]: ("sent", "words as they stand now"),
        keys["nora"]: ("sent", "Nora's words"),
        keys["media"]: ("sent", f"a picture: {keys['media']}"),
        keys["removal"]: ("none", None),
        keys["page"]: ("sent", "example.test/a"),
        keys["post"]: ("sent", "a caption"),
        keys["object"]: ("sent", "Which day?"),
        keys["count"]: ("sent", "Nora's words"),
        keys["claim"]: ("sent", f"{SENTENCE}: {keys['claim']}"),
        **{keys[name]: ("sent", "words as they stand now") for name in (
            "reaction", "edit", "change", "exchange")},
    }
    told = {item["id"]: {name: item[name] for name in (
        "of", "emoji", "what", "replies", "reactions") if item[name] is not None}
        for item in words["items"]}
    assert {name: told[key] for name, key in keys.items() if told[key]} == {
        "reaction": {"of": keys["message"], "emoji": "+1"},
        "edit": {"of": keys["message"]},
        "change": {"of": keys["message"], "what": "pinned"},
        "count": {"of": keys["nora"], "replies": 1, "reactions": 1},
        "object": {"what": "poll"},
    }
    detail = await door.payload(f"/{keys['message']}")
    assert (detail["text"], detail["thread"], detail["lines"]) == (
        "words as they stand now", None, [])


def test_every_item_and_aggregate_table_has_a_form_or_a_stated_reason():
    """A new item source or aggregate family is sent as a form, or says why it never is."""
    tables = set(ITEM_SOURCES) | set(AGGREGATE_FAMILIES)
    assert not set(FORMS) & set(NOT_SENT)
    assert set(FORMS) | set(NOT_SENT) == tables
    assert all(reason.strip() for reason in NOT_SENT.values())
    assert len(set(FORMS.values())) == len(FORMS)


async def _hidden_items(scenario: Any, visible: str) -> None:
    """One hidden item and aggregate of each kind of hiding, and a line to each."""
    other = await message(scenario, "item:other-room", room=OTHER_ROOM, person=B)
    hidden = ["item:other-room",
              await touch(scenario, "message_reaction", "item:other-reaction", other, person=B,
                          room=OTHER_ROOM, emoji="+1")]
    direct = await message(scenario, "item:b-direct", room=DM_B, person=B)
    await message(scenario, "item:internal", exposure="internal")
    await message(scenario, "item:forgotten")
    # Where B is, said in a room with location off.
    await message(scenario, "item:location", exposure="location", lineage=Lineage.of(
        {ROW: (LineageEntry("presence", B),)}).to_json())
    hidden += ["item:b-direct",
               await media(scenario, "item:b-direct-media", direct, room=DM_B, person=B),
               "item:internal", "item:forgotten", "item:location",
               await row(scenario, "graph_exchange", "aggregate:b-direct", room=DM_B,
                         people=(B,), platform="signal", conversation_id=DM_B, first_ts=0,
                         first_id=direct, last_ts=0, last_id=direct, text="B: direct words",
                         members=["item:b-direct", "item:b-direct-media"])]
    await forget(scenario, "item:forgotten")
    for target in hidden:
        await edge(scenario, visible, target, "cites")


async def test_hidden_items_and_lines_to_them_change_no_byte_of_any_answer(door, scenario):
    """Done when 2: window, ids and by id, byte for byte with and without them."""
    keys = await every_form(door, scenario)
    asks = [("", {"until": _iso(NOW)}), ("", {"limit": 3, "until": _iso(NOW)}),
            ("", {"ids": ",".join(keys.values())}), (f"/{keys['claim']}", {}),
            (f"/{keys['message']}", {}), (f"/{keys['exchange']}", {})]
    before = [await door.bytes_of(path, **query) for path, query in asks]
    await _hidden_items(scenario, keys["claim"])
    after = [await door.bytes_of(path, **query) for path, query in asks]
    for one, other in zip(before, after, strict=True):
        assert other == one
    for hidden in ("item:other-room", "item:b-direct", "item:internal", "item:forgotten",
                   "item:location", "aggregate:b-direct"):
        status, body = await door.get(f"/{hidden}")
        assert (status, body["outcome"]) == (200, "nothing_found"), hidden
    # Positive control: B sees the other room and their own direct room's rows.
    seen = {item["id"] for item in (await door.payload(viewer=B, until=_iso(NOW)))["items"]}
    assert {"item:other-room", "item:b-direct", "aggregate:b-direct"} <= seen


async def test_a_direct_rooms_words_stay_in_it_for_its_holder_alone(door, scenario):
    """Done when 3: the holder reads the row wordless, told apart from words not sent."""
    native = await message(scenario, "item:a-direct", "said to Nora alone", room=DM_A)
    await media(scenario, "item:a-direct-media", native, room=DM_A)
    await touch(scenario, "message_reaction", "item:a-direct-reaction", native, room=DM_A,
                emoji="+1")
    shared = await claim(scenario, "claim:a-direct", room=DM_A)
    page = await door.payload(until=_iso(NOW))
    listed = {item["id"]: (item["words"], item["text"], item["room"]) for item in page["items"]}
    asked = ("item:a-direct", "item:a-direct-media", "item:a-direct-reaction", shared)
    assert listed == dict.fromkeys(asked, ("not_sent", None, None))
    words = await door.payload(ids=",".join(asked))
    # What was reacted to, and with what, was said in that room too.
    assert all(item["emoji"] is None for item in words["items"])
    assert {item["id"]: (item["words"], item["text"]) for item in words["items"]} == {
        "item:a-direct": ("direct_room", None), "item:a-direct-media": ("direct_room", None),
        "item:a-direct-reaction": ("direct_room", None), shared: ("sent", f"{SENTENCE}: {shared}")}
    detail = await door.payload("/item:a-direct")
    assert (detail["words"], detail["text"], detail["by"]) == ("direct_room", None, A)
    _, body = await door.get("/item:a-direct", viewer=B)
    assert body["outcome"] == "nothing_found"
    assert (await door.payload(viewer=B, until=_iso(NOW)))["items"] == []
    door.graph.scopes[A] = door.graph.scopes[A].__class__(
        **{**door.graph.scopes[A].__dict__, "direct_units": frozenset()})
    assert (await door.payload(until=_iso(NOW)))["items"] == []
    _, body = await door.get("/item:a-direct")
    assert body["outcome"] == "nothing_found"


async def test_an_edit_shows_present_words_and_what_was_removed_or_forgotten_is_no_row(
    door, scenario,
):
    """Done when 7."""
    edited = await message(scenario, "item:edited", "first words", at=ago(minutes=3))
    await touch(scenario, "message_edit", "item:edited-edit", edited, body="present words",
                at=ago(minutes=2))
    gone = await message(scenario, "item:removed", "taken back", at=ago(minutes=4))
    await media(scenario, "item:removed-media", gone, at=ago(minutes=4, seconds=1))
    await touch(scenario, "message_delete", "item:removed-delete", gone, at=ago(minutes=1))
    await message(scenario, "item:forgotten-message", "never again", at=ago(minutes=5))
    await forget(scenario, "item:forgotten-message")
    words = await door.payload(
        ids="item:edited,item:removed,item:removed-media,item:forgotten-message")
    assert [(item["id"], item["words"], item["text"]) for item in words["items"]] == [
        ("item:edited", "sent", "present words")]
    page = await door.payload(until=_iso(NOW))
    assert {item["id"] for item in page["items"]} == {
        "item:edited", "item:edited-edit", "item:removed-delete"}


async def test_a_removal_that_was_revoked_itself_takes_nothing_back(door, scenario):
    """It is revoked under the name of its table and its own id, whatever id it has in the graph."""
    for key in ("kept", "gone"):
        native = await message(scenario, f"item:{key}", at=ago(minutes=4))
        await touch(scenario, "message_delete", f"item:{key}-delete", native, at=ago(minutes=1))
    removals = METADATA.tables["message_delete"].c
    async with scenario.engine.begin() as conn:
        native = await conn.scalar(sa.select(removals.id).where(
            removals.graph_id == "item:kept-delete"))
        await conn.execute(sa.insert(GRAPH_RESTORE_REVOCATION).values(
            unit=UNIT, key_kind="message_delete", key_value=str(native)))
    page = await door.payload(until=_iso(NOW))
    assert {item["id"] for item in page["items"]} == {"item:kept", "item:gone-delete"}


async def test_a_claims_line_lands_on_a_row_of_the_read_and_one_outside_keeps_its_id(
    door, scenario,
):
    """Done when 6."""
    await message(scenario, "item:inside", at=ago(hours=2))
    await message(scenario, "item:outside", at=ago(days=200))
    key = await claim(scenario, "claim:rests", at=ago(hours=1))
    await edge(scenario, key, "item:inside", "cites")
    await edge(scenario, key, "item:outside", "cites")
    page = await door.payload(until=_iso(NOW))
    ids = [item["id"] for item in page["items"]]
    lines = {line["to"] for line in page["items"][0]["lines"]}
    assert ids == [key, "item:inside"] and lines == {"item:inside", "item:outside"}


async def test_an_author_who_can_no_longer_be_named_is_not_from_outside(scenario, aiohttp_client):
    """`by` says `unnamed`, never null, for a person the bindings no longer name."""

    class _OnlyB(_Bindings):
        async def canonical_person(self, person: str) -> str | None:
            return person if person == B else None

    door = await make_door(scenario, aiohttp_client, names=_OnlyB())
    await message(scenario, "item:from-a")
    await message(scenario, "item:from-outside", person=None)
    page = await door.payload(until=_iso(NOW))
    assert {item["id"]: (item["by"], item["people"]) for item in page["items"]} == {
        "item:from-a": ("unnamed", []), "item:from-outside": (None, [])}


async def _mixed(scenario: Any, count: int) -> None:
    # Messages said in the group room whose lineage also rests on B's direct room: no member is
    # shown them, and the walk cannot tell before admission.
    lineage = Lineage.of({ROW: (message_entry(full(ROOM)), message_entry(full(DM_B)))}).to_json()
    rows = [{"graph_id": f"item:mixed-{n:04}", "unit": UNIT, "kind": "item", "basis": "observed",
             "writer": "fixture", "state": "live", "exposure": "external",
             "origin_room": full(ROOM), "identities": [A], "lineage": lineage,
             "occurred_at": ago(minutes=1, seconds=n), "asserted_at": ago(minutes=1),
             "platform": "signal", "conversation_id": ROOM, "conversation_type": "group",
             "sender_id": "sender", "ts": 0, "body": "mixed", "person_id": A}
            for n in range(count)]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": r["graph_id"], "unit": UNIT, "kind": "item", "table_name": "messages"}
            for r in rows])
        await conn.execute(sa.insert(MESSAGES), rows)


async def _old_counts(scenario: Any, count: int) -> None:
    """Counts of a build that is no longer current: the engine never opens them."""
    async with scenario.engine.begin() as conn:
        build = await conn.scalar(sa.insert(ROLLUP_BUILD).values(
            code_version="fixture", params_sha256="old", status="superseded",
        ).returning(ROLLUP_BUILD.c.id))
        rows = [{"graph_id": f"aggregate:old-{n:04}", "unit": UNIT, "kind": "aggregate",
                 "basis": "computed", "writer": "fixture", "state": "live",
                 "exposure": "external", "origin_room": full(ROOM), "identities": [],
                 "occurred_at": ago(minutes=2, seconds=n), "asserted_at": ago(minutes=2),
                 "build_id": build, "build_lineage": [], "valid_from_ms": 0, "valid_to_ms": 0,
                 "as_of_ms": 0, "message_id": n, "platform": "signal", "conversation_id": ROOM,
                 "sent_ts": 0, "replies": 0, "reactions": 0, "edits": 0, "follows": 0,
                 "responders": [], "named_persons": [], "outcome": "silent"}
                for n in range(count)]
        await conn.execute(sa.insert(REGISTRY), [
            {"id": r["graph_id"], "unit": UNIT, "kind": "aggregate",
             "table_name": "rollup_response"} for r in rows])
        await conn.execute(sa.insert(METADATA.tables["rollup_response"]), rows)


async def test_hidden_items_never_push_a_visible_row_out_or_mark_the_page(door, scenario):
    """Done when 4: 900 newer items no member may see, and 300 counts of an old build, change
    no byte of a small page."""
    for n in range(4):
        await message(scenario, f"item:seen-{n}", at=ago(hours=2, minutes=n))
    asks = ({"limit": 3, "until": _iso(NOW)}, {"limit": 1, "until": _iso(NOW)})
    before = [await door.bytes_of(**query) for query in asks]
    await _mixed(scenario, 900)
    await _old_counts(scenario, 300)
    assert [await door.bytes_of(**query) for query in asks] == before
    page = await door.payload(limit=3, until=_iso(NOW))
    assert page["complete"] and [item["id"] for item in page["items"]] == [
        f"item:seen-{n}" for n in range(3)]


async def test_a_walk_returns_every_row_of_every_kind_once_and_slices_add_up(door, scenario):
    """Done when 5: equal times across rooms and tables, by cursor and by side-by-side slices."""
    same = ago(hours=3)
    expected = set()
    for n in range(3):
        expected.add(await claim(scenario, f"claim:tie-{n}", at=same))
        expected.add(await intention(scenario, f"intention:tie-{n}", at=same))
        await message(scenario, f"item:tie-{n}", at=same)
        await message(scenario, f"item:tie-other-{n}", room=OTHER_ROOM, person=B, at=same)
        expected |= {f"item:tie-{n}", f"item:tie-other-{n}"}
        native = await message(scenario, f"item:older-{n}", at=ago(days=2, hours=n))
        expected |= {f"item:older-{n}", await touch(
            scenario, "message_reaction", f"item:older-reaction-{n}", native, emoji="+1",
            at=ago(days=2, hours=n))}
        expected.add(await row(scenario, "graph_exchange", f"aggregate:tie-{n}", at=same,
                               platform="signal", conversation_id=ROOM, first_ts=0,
                               first_id=native, last_ts=0, last_id=native, text="t",
                               members=[f"item:older-{n}", f"item:tie-{n}"]))
    seen: list[str] = []
    cursor = None
    while True:
        query = {"limit": 4, "until": _iso(NOW)} | ({"cursor": cursor} if cursor else {})
        page = await door.payload(viewer=B, **query)
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert sorted(seen) == sorted(expected) and len(seen) == len(expected)
    whole = await door.payload(viewer=B, since=_iso(ago(days=4)), until=_iso(NOW))
    middle = _iso(ago(days=1))
    newer = await door.payload(viewer=B, since=middle, until=_iso(NOW))
    older = await door.payload(viewer=B, since=_iso(ago(days=4)), until=middle)
    assert [item["id"] for item in whole["items"]] == [
        item["id"] for item in (*newer["items"], *older["items"])]
    assert [item["id"] for item in whole["items"]] == seen


async def _statements(door: Door, scenario: Any, limit: int) -> int:
    counted = []

    def count(*_: Any) -> None:
        counted.append(1)

    sa.event.listen(scenario.engine.sync_engine, "before_cursor_execute", count)
    try:
        page = await door.payload(limit=limit, until=_iso(NOW))
    finally:
        sa.event.remove(scenario.engine.sync_engine, "before_cursor_execute", count)
    assert len(page["items"]) == limit
    return len(counted)


async def _bulk_messages(scenario: Any, count: int) -> None:
    rows = [{"graph_id": f"item:bulk-{n:05}", "unit": UNIT, "kind": "item", "basis": "observed",
             "writer": "fixture", "state": "live", "exposure": "external",
             "origin_room": full(ROOM), "identities": [A],
             "occurred_at": ago(hours=1, seconds=n), "asserted_at": ago(hours=1),
             "platform": "signal", "conversation_id": ROOM, "conversation_type": "group",
             "sender_id": "sender", "ts": 0, "body": "bulk", "person_id": A}
            for n in range(count)]
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY), [
            {"id": r["graph_id"], "unit": UNIT, "kind": "item", "table_name": "messages"}
            for r in rows])
        await conn.execute(sa.insert(MESSAGES), rows)
        await conn.execute(sa.text("ANALYZE messages"))


async def test_a_page_of_1000_costs_the_statements_of_a_page_of_125(door, scenario):
    """Done when 8: the statements a page takes do not grow with its rows."""
    await _bulk_messages(scenario, 1001)
    small = await _statements(door, scenario, 125)
    large = await _statements(door, scenario, 1000)
    assert small == large


async def test_no_log_span_or_metric_names_an_item_a_person_a_room_or_words(
    door, scenario, caplog, exported_spans,
):
    """Done when 9."""
    keys = await every_form(door, scenario)
    caplog.set_level("DEBUG")
    for path, query in (("", {}), ("", {"ids": ",".join(keys.values())}),
                        (f"/{keys['message']}", {}), (f"/{keys['exchange']}", {})):
        await door.get(path, **query)
    logged = [record.getMessage() for record in caplog.records if record.name != "aiohttp.access"]
    spans = [span.to_json() for span in exported_spans.get_finished_spans()]
    told = json.dumps([logged, spans, door.metrics.render()])
    assert "holdings" in told
    for secret in (*keys.values(), A, B, ROOM, "words as they stand now", "Friday crew"):
        assert secret not in told
