"""A group's music through the door over a real database: members read and change it, each change
recorded as theirs, and to anyone outside the unit there is no such list, song or sound."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import pytest

from nora.music.adapters.api import music_blob_route, music_operations_route, music_routes
from nora.music.app.operations import MusicOperations
from nora.music.app.reads import MusicReads
from tests.integration.music.conftest import UNIT, World, _names, as_, op, track
from tests.web.outside_door import outside

OUTSIDER, NOWHERE = "ravi", "nowhere"


async def _client(aiohttp_client: Any, world: World) -> Any:
    return await aiohttp_client(world.door())


async def _find(client: Any, person: str = "mei", unit: str = UNIT) -> list[dict[str, Any]]:
    got = await client.post("/v1/music/queries", headers=as_(person),
                            json={"collection": "songs", "unit": unit, "words": "low tide"})
    body = await got.json()
    return body["payload"]["items"] if body["payload"] else []


async def _submit(client: Any, person: str, body: dict[str, Any]) -> dict[str, Any]:
    got = await client.post("/v1/music/operations", headers=as_(person), json=body)
    assert got.status == 200, await got.text()
    answer: dict[str, Any] = await got.json()
    return answer


async def _list(client: Any, person: str = "mei", unit: str = UNIT) -> dict[str, Any]:
    got = await client.get(f"/v1/music/lists?unit={unit}", headers=as_(person))
    body: dict[str, Any] = await got.json()
    return body


def _now(body: dict[str, Any]) -> dict[str, Any]:
    listed = body["payload"]["items"][0]
    return listed


async def _three(client: Any) -> list[dict[str, Any]]:
    songs = await _find(client)
    for song, person in zip(songs[:3], ("mei", "theo", "mei"), strict=True):
        await _submit(client, person, op("add", subject=song["id"]))
    return songs


def _stable(body: dict[str, Any]) -> dict[str, Any]:
    payload = body.get("payload")
    if isinstance(payload, dict):
        payload = {k: v for k, v in payload.items() if k not in {"id", "recorded_at"}}
    return {**{k: v for k, v in body.items() if k not in {"when", "trace"}}, "payload": payload}


async def test_a_member_changes_the_music_and_each_change_is_recorded_as_theirs(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _three(client)
    listed = _now(await _list(client))
    assert listed["now"]["song"]["song"] == songs[0]["id"]
    assert [(e["song"], e["added_by"]["name"]) for e in listed["next"]] == [
        (songs[1]["id"], "Theo"), (songs[2]["id"], "Mei")]
    assert [e["picture"] for e in (listed["now"]["song"], *listed["next"])] == [
        s["picture"] for s in songs[:3]]
    first, second, third = listed["now"]["song"]["id"], *(e["id"] for e in listed["next"])
    steps = [
        ("theo", op("go_past", subject=first)), ("mei", op("pause")), ("theo", op("resume")),
        ("mei", op("add", subject=songs[3]["id"])), ("theo", op("put_next", subject=third)),
        ("mei", op("remove", subject=third)), ("theo", op("play_on", subject="phone-1")),
        ("theo", op("stop_on", subject="phone-1")),
    ]
    revisions = []
    for person, body in steps:
        answer = await _submit(client, person, body)
        assert answer["outcome"] == "complete", (body["kind"], answer)
        revisions.append(answer["payload"]["revision"])
        back = await client.get(f"/v1/music/operations/{body['id']}", headers=as_(person))
        assert (await back.json())["payload"]["kind"] == body["kind"]
        other = "mei" if person == "theo" else "theo"
        stranger = await client.get(f"/v1/music/operations/{body['id']}", headers=as_(other))
        assert (await stranger.json())["outcome"] == "nothing_found"
    assert revisions == sorted(set(revisions))
    listed = _now(await _list(client))
    assert listed["now"]["song"]["id"] == second
    assert [e["song"] for e in listed["next"]] == [songs[3]["id"]]
    assert listed["player"] is None


@pytest.mark.parametrize("kind", ["add", "go_past", "pause", "resume", "put_next", "remove",
                                  "play_on", "stop_on", "report"])
async def test_an_outsider_changes_nothing_and_hears_what_a_unit_that_is_not_there_answers(
    aiohttp_client: Any, world: World, kind: str,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _three(client)
    before = _now(await _list(client))
    fields: dict[str, Any] = {
        "add": {"subject": songs[3]["id"]}, "go_past": {"subject": before["now"]["song"]["id"]},
        "put_next": {"subject": before["next"][1]["id"]},
        "remove": {"subject": before["next"][0]["id"]}, "play_on": {"subject": "phone-9"},
        "stop_on": {"subject": "phone-9"},
        "report": {"subject": str(uuid4()), "number": 1, "played_seconds": 1.0},
    }.get(kind, {})
    outsider = await _submit(client, OUTSIDER, op(kind, **fields))
    nowhere = await _submit(client, "mei", op(kind, unit=NOWHERE, **fields))
    assert outsider["outcome"] == "rejected"
    assert outsider["payload"]["reason"] == "no_such_list"
    assert outsider["payload"]["list"] is None
    assert _stable(outsider)["payload"] == {**_stable(nowhere)["payload"], "unit": UNIT}
    assert _now(await _list(client))["revision"] == before["revision"]


async def test_an_outsider_finds_no_list_songs_song_or_sound(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _three(client)
    await world.fetching().once()
    key = songs[0]["id"]
    assert (await client.get(f"/v1/music/blobs/{key}", headers=as_("mei"))).status == 200
    pairs = [
        (f"/v1/music/lists?unit={UNIT}", f"/v1/music/lists?unit={NOWHERE}"),
        (f"/v1/music/songs?unit={UNIT}", f"/v1/music/songs?unit={NOWHERE}"),
        (f"/v1/music/songs/{key}", f"/v1/music/songs/{uuid4()}"),
        (f"/v1/music/blobs/{key}", f"/v1/music/blobs/{uuid4()}"),
    ]
    for theirs, absent in pairs:
        outsider = await client.get(theirs, headers=as_(OUTSIDER))
        stranger = await client.get(absent, headers=as_("mei"))
        assert (outsider.status, _stable(await outsider.json())) == (
            stranger.status, _stable(await stranger.json())), theirs
        assert (await outsider.json())["outcome"] == "nothing_found"
    assert await _find(client, OUTSIDER) == []


async def test_changes_made_at_the_same_moment_are_all_kept(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _find(client)
    await asyncio.gather(*(_submit(client, person, op("add", subject=song["id"]))
                           for song in songs for person in ("mei", "theo")))
    listed = _now(await _list(client))
    assert 1 + len(listed["next"]) == 2 * len(songs)


async def test_a_report_answers_under_the_revision_the_list_is_stored_under(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    await _three(client)
    playing = op("play_on", subject="phone-1")
    await _submit(client, "mei", playing)
    stored = _now(await _list(client))["revision"]
    for number in (1, 2):
        told = await _submit(client, "mei", op("report", subject=playing["id"], number=number,
                                               played_seconds=float(number)))
        assert told["payload"]["list"]["revision"] == stored


async def test_somebody_removed_while_a_search_runs_is_told_nothing(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    await _three(client)
    find = world.source.find

    async def _slow(words: str, limit: int) -> Any:
        world.members["mei"] = set()
        return await find(words, limit)

    world.source.find = _slow  # type: ignore[method-assign]
    assert await _find(client) == []


async def test_somebody_removed_from_the_unit_loses_it_on_their_next_call(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _three(client)
    await world.fetching().once()
    playing = op("play_on", subject="phone-1")
    await _submit(client, "mei", playing)
    report = op("report", subject=playing["id"], number=1, played_seconds=3.0)
    assert (await _submit(client, "mei", report))["outcome"] == "complete"
    world.members["mei"].discard(UNIT)
    later = await _submit(client, "mei", op("report", subject=playing["id"], number=2,
                                            played_seconds=5.0))
    assert (later["payload"]["reason"], later["payload"]["list"]) == ("no_such_list", None)
    again = await _submit(client, "mei", report)
    assert again["payload"]["reason"] == "no_such_list"
    assert (await _list(client))["outcome"] == "nothing_found"
    sound = await client.get(f"/v1/music/blobs/{songs[0]['id']}", headers=as_("mei"))
    assert sound.status == 404
    back = await client.get(f"/v1/music/operations/{playing['id']}", headers=as_("mei"))
    assert (await back.json())["outcome"] == "nothing_found"


async def test_the_same_operation_twice_does_it_once(aiohttp_client: Any, world: World) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _find(client)
    add = op("add", subject=songs[0]["id"])
    first, second = await _submit(client, "mei", add), await _submit(client, "mei", add)
    assert first["payload"]["revision"] == second["payload"]["revision"] == 1
    assert _now(await _list(client))["revision"] == 1
    clash = await _submit(client, "mei", {**add, "subject": songs[1]["id"]})
    assert clash["payload"]["reason"] == "operation_conflict"
    assert clash["payload"]["list"]["revision"] == 1


async def test_two_people_who_go_past_one_song_at_once_skip_one_song(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _three(client)
    entry = _now(await _list(client))["now"]["song"]["id"]
    answers = await asyncio.gather(
        _submit(client, "mei", op("go_past", subject=entry)),
        _submit(client, "theo", op("go_past", subject=entry)),
    )
    assert [a["outcome"] for a in answers] == ["complete", "complete"]
    listed = _now(await _list(client))
    assert listed["now"]["song"]["song"] == songs[1]["id"]
    assert [e["song"] for e in listed["next"]] == [songs[2]["id"]]
    played = await client.get(f"/v1/music/songs?unit={UNIT}", headers=as_("theo"))
    assert [s["id"] for s in (await played.json())["payload"]["items"]] == [songs[0]["id"]]


async def test_the_list_and_what_was_played_read_back_from_a_new_store(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _three(client)
    entry = _now(await _list(client))["now"]["song"]["id"]
    await _submit(client, "theo", op("go_past", subject=entry))
    before = _now(await _list(client))
    for engine in world.engines:
        await engine.dispose()
    reopened = await aiohttp_client(world.door())
    after = _now(await _list(reopened))
    assert {k: after[k] for k in ("revision", "next")} == {
        k: before[k] for k in ("revision", "next")}
    assert after["now"]["song"] == before["now"]["song"]
    played = await reopened.get(f"/v1/music/songs?unit={UNIT}", headers=as_("mei"))
    [song] = (await played.json())["payload"]["items"]
    assert (song["id"], song["added_by"]["id"]) == (songs[0]["id"], "mei")


async def test_a_sound_on_its_way_is_unavailable_and_a_song_off_the_list_is_not_found(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _find(client)
    await _submit(client, "mei", op("add", subject=songs[0]["id"]))
    on_its_way = await client.get(f"/v1/music/blobs/{songs[0]['id']}", headers=as_("mei"))
    detail = await client.get(f"/v1/music/songs/{songs[0]['id']}", headers=as_("mei"))
    assert (on_its_way.status, world.maker.made) == (503, [])
    assert (await detail.json())["payload"]["loudness"] is None
    assert await world.fetching().once()
    there = await client.get(f"/v1/music/blobs/{songs[0]['id']}", headers=as_("mei"))
    assert (there.status, there.content_type) == (200, "audio/mp4")
    assert await there.read() == b"sound of " + world.source.found[0].locator.encode()
    loud = (await (await client.get(f"/v1/music/songs/{songs[0]['id']}",
                                    headers=as_("mei"))).json())["payload"]["loudness"]
    assert (loud["bands"][0], loud["rate"]) == (60, 25)
    never_added = await client.get(f"/v1/music/blobs/{songs[1]['id']}", headers=as_("mei"))
    assert never_added.status == 404


async def test_what_a_phone_did_by_itself_told_late_is_answered_with_the_list_and_changes_nothing(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    await _three(client)
    first, second = op("play_on", subject="one"), op("play_on", subject="two")
    await _submit(client, "mei", first)
    await _submit(client, "theo", second)
    late = await _submit(client, "mei", op("pause", playing=first["id"]))
    assert (late["outcome"], late["payload"]["list"]["now"]["paused"]) == ("complete", False)
    assert late["payload"]["list"]["player"]["device"] == "two"
    paused = await _submit(client, "theo", op("pause", playing=second["id"]))
    assert paused["payload"]["list"]["now"]["paused"] is True
    entry = paused["payload"]["list"]["now"]["song"]["id"]
    await _submit(client, "theo", op("go_past", subject=entry))
    behind = await _submit(client, "mei", op("go_past", subject=entry))
    assert behind["outcome"] == "complete"
    assert behind["payload"]["list"]["revision"] == behind["payload"]["revision"]


async def test_a_report_old_equal_under_another_identity_of_an_ended_or_anothers_playing_is_refused(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    await _three(client)
    playing = op("play_on", subject="one")
    entry = (await _submit(client, "mei", playing))["payload"]["list"]["now"]["song"]["id"]
    kept = op("report", subject=playing["id"], number=5, entry=entry, played_seconds=30.0)
    assert (await _submit(client, "mei", kept))["outcome"] == "complete"
    store = world.store()
    before = await store.held(UNIT)
    refused = [
        ("mei", op("report", subject=playing["id"], number=4, entry=entry, played_seconds=90.0),
         "stale_report"),
        ("mei", op("report", subject=playing["id"], number=5, entry=entry, played_seconds=90.0),
         "stale_report"),
        ("theo", op("report", subject=playing["id"], number=6, entry=entry, played_seconds=90.0),
         "ended_playing"),
    ]
    for person, report, reason in refused:
        answer = await _submit(client, person, report)
        assert (answer["outcome"], answer["payload"]["reason"]) == ("rejected", reason)
        assert answer["payload"]["list"]["player"]["device"] == "one"
        back = await client.get(f"/v1/music/operations/{report['id']}", headers=as_(person))
        assert (await back.json())["outcome"] == "nothing_found"
    after = await store.held(UNIT)
    assert after == before and after is not None and after.music.now is not None
    assert (after.music.now.at, after.report and after.report.id) == (30.0, kept["id"])
    await _submit(client, "theo", op("play_on", subject="two"))
    ended = await _submit(client, "mei", op("report", subject=playing["id"], number=7,
                                            entry=entry, played_seconds=90.0))
    assert (ended["payload"]["reason"], ended["payload"]["list"]["player"]["device"]) == (
        "ended_playing", "two")
    moved = await store.held(UNIT)
    assert moved is not None and moved.music.now is not None and moved.report is None
    assert moved.music.now.at < 90.0
    first = await client.get(f"/v1/music/operations/{kept['id']}", headers=as_("mei"))
    assert (await first.json())["outcome"] == "nothing_found"


async def test_a_found_songs_picture_is_for_its_unit_alone_and_not_there_when_the_source_gives_none(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _find(client)
    world.source.pictures[track(1).locator] = b"\xff\xd8\xff a picture"
    there, none = (f"/v1/music/blobs/{s['picture']}" for s in songs[:2])
    got = await client.get(there, headers=as_("theo"))
    assert (got.status, got.content_type, await got.read()) == (
        200, "image/jpeg", b"\xff\xd8\xff a picture")
    assert (await client.get(none, headers=as_("theo"))).status == 503
    outsider = await client.get(there, headers=as_(OUTSIDER))
    absent = await client.get(f"/v1/music/blobs/picture-{uuid4()}", headers=as_("mei"))
    assert (outsider.status, _stable(await outsider.json())) == (
        absent.status, _stable(await absent.json()))
    assert absent.status == 404
    assert (await client.get(there)).status == 401
    # For whoever is not in the unit, the source is not even asked.
    assert world.source.pictured == [track(1).locator, track(2).locator]


async def test_somebody_removed_while_a_picture_is_fetched_is_not_sent_it(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    [song, *_] = await _find(client)

    async def _picture(locator: str) -> bytes:
        world.members["mei"].discard(UNIT)
        return b"\xff\xd8\xff a picture"

    world.source.picture = _picture  # type: ignore[method-assign]
    got = await client.get(f"/v1/music/blobs/{song['picture']}", headers=as_("mei"))
    assert (got.status, (await got.json())["outcome"]) == (404, "nothing_found")


async def test_an_mcp_client_reads_and_orders_the_list_and_hears_of_no_device(
    aiohttp_client: Any, world: World,
) -> None:
    client = await _client(aiohttp_client, world)
    songs = await _three(client)
    device = str(uuid4())
    assert (await _submit(client, "mei", op("play_on", subject=device)))["outcome"] == "complete"
    assert device in str(await _list(client))
    store = world.store()
    reads = MusicReads(store=store, opens=world.opens, names=_names, source=world.source,
                       blobs=world.blobs)
    outsider = await outside(
        aiohttp_client, "mei", routes=music_routes(reads), blobs=(music_blob_route(reads),),
        operations=(music_operations_route(
            MusicOperations(store=store, member_units=world.member_units), _names),),
        kinds=("music.add", "music.play_on", "music.report", "music.stop_on"))

    [listed] = await outsider.items(f"/v1/music/lists?unit={UNIT}")
    assert device not in str(listed) and "player" not in listed
    assert [entry["title"] for entry in listed["next"]] == [
        entry["title"] for entry in _now(await _list(client))["next"]]
    assert not {"picture", "loudness"} & {key for entry in listed["next"] for key in entry}
    _, song = await outsider.get(f"/v1/music/songs/{songs[0]['id']}")
    assert not {"picture", "loudness"} & set(song["payload"])
    status, body = await outsider.submit("music", "add", unit=UNIT, subject=songs[3]["id"])
    assert (status, body["outcome"]) == (200, "complete")
    assert "player" not in body["payload"]["list"] and device not in str(body)
    for kind, fields in (("play_on", {"subject": device}), ("stop_on", {"subject": device})):
        assert await outsider.submit("music", kind, unit=UNIT, **fields) == (
            404, {"error": "not_found"}), kind
    assert await outsider.get(f"/v1/music/blobs/{'0' * 64}") == (404, {"error": "not_found"})
    _, none = await outsider.get("/v1/music/lists?unit=other")
    assert none["outcome"] == "nothing_found"
