"""Web tests for `management` `subjects`: one read gives a page of the people holding statements
within a resource, each with everything `statements` would show of them there, and nothing
tells the reader there is anything outside."""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nora.app.api import build_public_door
from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    Statement,
    authored,
    derived_from,
)
from nora.domain.api import decode_cursor, encode_cursor
from nora.domain.managed import OutcomeStatus
from nora.domain.resource_registry import INSTANCE
from nora.people import subjects_route
from tests.web.test_management_reach_api import (
    ADMINS,
    CHANNEL,
    FAMILY,
    GUILD,
    HALL,
    NORTH,
    PHONE,
    ROSTER,
    SIBLING,
    SOUTH,
    SPACE,
    SYNC_SERVICE,
    UNKNOWN,
    World,
    _allow,
    _getter,
    _h,
    _raw,
    _seeded,
    _statements,
    _subject,
    ids_of,
)


def _subjects(within: str, extra: str = "") -> str:
    return f"/v1/management/subjects?within={within}{extra}"


async def _query(client: Any, person: str, **body: Any) -> tuple[int, dict[str, Any]]:
    response = await client.post(
        "/v1/management/queries", json={"collection": "subjects", **body}, headers=_h(person))
    return response.status, await response.json()


async def _walk(client: Any, person: str, path: str) -> list[dict[str, Any]]:
    """Every subject of every page of `path`, following its cursors."""
    get = _getter(client)
    found: list[dict[str, Any]] = []
    cursor = None
    while True:
        body = await get(path + (f"&cursor={cursor}" if cursor else ""), person)
        assert body["outcome"] == "ok", body
        page = body["payload"]
        found += page["items"]
        cursor = page["next_cursor"]
        assert page["complete"] is True
        if cursor is None:
            return found


def _flat(subjects: list[dict[str, Any]]) -> set[tuple[str, str, str, str, str]]:
    return {
        (_subject(item), held["resource"], held["action"], held["effect"],
         json.dumps([held["sources"], held["since"], held["in_force"]], sort_keys=True))
        for item in subjects for held in item["statements"]
    }


async def _union_of_statements(
    client: Any, person: str, within: str, reached: dict[str, Any],
) -> set[tuple[str, str, str, str, str]]:
    """What `statements` gives `person` for `within` and every resource in reach below it."""
    def under(rid: str | None) -> bool:
        while rid is not None and rid != within:
            rid = reached[rid]["parent"]
        return rid == within

    union = set()
    for rid in reached:
        if not under(rid):
            continue
        body = await _getter(client)(_statements(rid), person)
        if body["outcome"] == "nothing_found":
            continue
        assert body["outcome"] == "ok"
        union |= _flat([{"subject": s["subject"], "statements": [{**s, "resource": rid}]}
                        for s in body["payload"]["items"]])
    return union


async def test_each_administrator_reads_the_union_of_what_statements_gives_them(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    await world.add(_allow("bob", Action.SPEAK, SOUTH), _allow("carol", Action.DELEGATE, NORTH))
    client = await aiohttp_client(world.door())
    for person in ADMINS:
        body = await _getter(client)("/v1/management/resources", person)
        reached = {item["id"]: item for item in body["payload"]["items"]}
        for within in reached:
            union = await _union_of_statements(client, person, within, reached)
            answer = await _getter(client)(_subjects(within), person)
            if not union:
                assert answer["outcome"] == "nothing_found", (person, within)
                continue
            subjects = await _walk(client, person, _subjects(within, "&limit=1"))
            assert _flat(subjects) == union, (person, within)
            assert len({_subject(item) for item in subjects}) == len(subjects)


async def _same_bytes(aiohttp_client: Any, person: str, base: World, other: World) -> None:
    first, second = await aiohttp_client(base.door()), await aiohttp_client(other.door())
    ids = [item["id"] for item in (await _getter(first)(
        "/v1/management/resources", person))["payload"]["items"]]
    for rid in [*ids, UNKNOWN]:
        path = _subjects(rid)
        assert await _raw(first, path, person) == await _raw(second, path, person), (person, rid)


async def test_nothing_outside_the_scope_changes_a_byte_of_the_answer(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    async def open_elsewhere(world: World) -> None:
        await world.open_operation("grant_access", SOUTH, subject="bob", effect="allow")

    cases: list[tuple[str, Any]] = [
        ("roomadmin", lambda w: w.add(_allow("bob", Action.SPEAK, FAMILY))),
        ("unitadmin", lambda w: w.add(Statement(ANYONE, Action.VIEW, INSTANCE, Effect.ALLOW))),
        ("roomadmin", lambda w: w.add(_allow("bob", Action.SPEAK, SOUTH))),
        ("spaceadmin", lambda w: w.add(_allow("carol", Action.VIEW, NORTH))),
        ("unitadmin", lambda w: w.add(_allow("carol", Action.DELEGATE, FAMILY))),
        ("unitdelegate", lambda w: w.add(_allow("bob", Action.DIRECT, FAMILY))),
        ("roomadmin", open_elsewhere),
    ]
    for person, change in cases:
        base, other = await _seeded(tmp_path), await _seeded(tmp_path)
        await change(other)
        await _same_bytes(aiohttp_client, person, base, other)


async def test_an_id_outside_reach_and_one_with_nothing_readable_find_the_same_nothing(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    unknown = await _raw(client, _subjects(UNKNOWN), "roomadmin")
    assert json.loads(unknown[1])["outcome"] == "nothing_found"
    for person, within in (("roomadmin", rid[NORTH]), ("viewer", rid[HALL]),
                           ("members", rid[FAMILY]), ("roomadmin", rid[INSTANCE])):
        assert await _raw(client, _subjects(within), person) == unknown, person


async def test_subjects_come_anyone_first_then_by_name_case_ignored_nameless_last(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    for person, name in (("p-a2", "ann"), ("p-a1", "Ann"), ("p-same2", "Mo"),
                         ("p-same1", "Mo"), ("p-blank", "")):
        await world.person(person, name)
    await world.add(*(_allow(p, Action.VIEW, HALL)
                      for p in ("p-a2", "p-a1", "p-same2", "p-same1", "p-blank", "ghost")))
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    whole = (await _getter(client)(_subjects(rid[HALL]), "roomadmin"))["payload"]["items"]
    assert [_subject(item) for item in whole] == [
        "anyone", "p-a1", "p-a2", "bob", "p-same1", "p-same2", "ghost", "p-blank"]
    assert [item["subject"] for item in whole[-2:]] == [
        {"id": "ghost", "name": None}, {"id": "p-blank", "name": None}]
    assert await _walk(client, "roomadmin", _subjects(rid[HALL], "&limit=1")) == whole
    bob = next(item for item in whole if _subject(item) == "bob")
    assert bob["subject"] == {"id": "bob", "name": "Bob"}
    assert [(s["resource"], s["action"]) for s in bob["statements"]] == [(rid[HALL], "view")]


async def test_a_page_over_the_statement_bound_ends_early_and_no_subject_is_cut(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    await world.add(*(_allow("carol", action, HALL) for action in (Action.SPEAK, Action.VIEW)),
                    Statement(Identity("carol"), Action.SPEAK, NORTH, Effect.DENY, authored()))
    routes = (subjects_route(
        topology=world.topology, authority=world.authority, reads=world.reads,
        record=world.statements, bindings=world.bindings, services=world.services, bound=2),)
    bounded = await aiohttp_client(build_public_door(
        routes=routes, metrics=world.metrics, bindings=world.bindings, sessions=world.sessions))
    rid = await ids_of(_getter(await aiohttp_client(world.door())))
    first = (await _getter(bounded)(_subjects(rid[FAMILY]), "unitadmin"))["payload"]
    assert [_subject(item) for item in first["items"]] == ["anyone", "alice"]
    walked = await _walk(bounded, "unitadmin", _subjects(rid[FAMILY]))
    pages = [_subject(item) for item in walked]
    assert pages == ["anyone", "alice", "bob", "carol"]
    carol = walked[-1]["statements"]
    assert len(carol) == 4
    unbounded = await _walk(await aiohttp_client(world.door()), "unitadmin", _subjects(rid[FAMILY]))
    assert walked == unbounded


async def test_each_filter_alone_and_together(aiohttp_client: Any, tmp_path: Any) -> None:
    world = await _seeded(tmp_path)
    await world.person("pct", "50%_off")
    await world.person("plain", "50xyoff")
    await world.add(_allow("pct", Action.SPEAK, HALL), _allow("plain", Action.VIEW, HALL))
    client = await aiohttp_client(world.door())
    get = _getter(client)
    rid = await ids_of(get)
    hall = rid[HALL]

    async def holders(extra: str) -> list[str]:
        body = await get(_subjects(hall, extra), "spaceadmin")
        return [_subject(item) for item in body["payload"]["items"]] if body["payload"] else []

    assert await holders("&action=view") == ["plain", "bob"]
    assert await holders("&action=view&action=speak") == ["anyone", "pct", "plain", "bob"]
    every = "".join(f"&action={action.value}" for action in Action)
    assert await holders(every) == await holders("")
    assert await holders("&person=anyone") == ["anyone"]
    assert await holders("&person=bob&action=view") == ["bob"]
    assert await holders("&person=bob&action=speak") == []
    assert await holders("&person=carol") == []
    for q, found in (("%_", ["pct"]), ("50", ["pct", "plain"]), ("XY", ["plain"])):
        status, body = await _query(client, "spaceadmin", within=hall, words=q)
        assert status == 200 and [_subject(i) for i in body["payload"]["items"]] == found, q
    status, body = await _query(client, "spaceadmin", within=hall, words="50", action=["view"])
    assert [_subject(i) for i in body["payload"]["items"]] == ["plain"]
    bob = (await get(_subjects(hall, "&action=view&person=bob"), "spaceadmin"))["payload"]
    assert {s["action"] for item in bob["items"] for s in item["statements"]} == {"view"}


async def test_a_bad_filter_or_a_cursor_minted_for_another_filter_is_refused(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    page = (await _getter(client)(_subjects(rid[HALL], "&limit=1"), "spaceadmin"))["payload"]
    cursor = page["next_cursor"]
    assert cursor is not None
    for path in (
        _subjects(rid[HALL], f"&limit=1&action=view&cursor={cursor}"),
        _subjects(rid[SPACE], f"&limit=1&cursor={cursor}"),
        _subjects(rid[HALL], f"&limit=1&person=bob&cursor={cursor}"),
        _subjects(rid[HALL], "&words=bob"), _subjects(rid[HALL], "&person=a&person=b"),
        _subjects(rid[HALL], "&action=fly"), "/v1/management/subjects",
        _subjects(rid[HALL], "&person=%00"),
        _subjects(rid[HALL], f"&limit=1&cursor={_cursor_after(cursor, 'bob' + chr(0))}"),
    ):
        response = await client.get(path, headers=_h("spaceadmin"))
        assert response.status == 400, path
    for body in ({"within": rid[HALL], "words": "b", "cursor": cursor},
                 {"within": rid[HALL], "words": ""}, {"within": rid[HALL], "words": "x" * 65}):
        status, _ = await _query(client, "spaceadmin", **body)
        assert status == 400, body
    following = _subjects(rid[HALL], f"&limit=1&cursor={cursor}")
    assert (await client.get(following, headers=_h("spaceadmin"))).status == 200


def _cursor_after(cursor: str, holder: str) -> str:
    """`cursor` made by hand to name another holder: its filter digest stays valid."""
    return encode_cursor({**decode_cursor(cursor), "after": holder})


async def test_a_cursor_naming_whom_this_question_does_not_find_is_refused_alike(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    await world.person("quiet", "")
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    first = (await _getter(client)(_subjects(rid[HALL], "&limit=1"), "roomadmin"))["payload"]
    cursor = first["next_cursor"]

    def after(holder: str) -> str:
        return _subjects(rid[HALL], f"&limit=1&cursor={_cursor_after(cursor, holder)}")

    assert (await client.get(after("bob"), headers=_h("roomadmin"))).status == 200
    out = await world.statements.change(release=(
        _allow("bob", Action.VIEW, HALL),
        Statement(Identity("bob"), Action.VIEW, HALL, Effect.ALLOW, derived_from(ROSTER)),
    ), operation_id="op-bob-leaves")
    assert out.status is OutcomeStatus.COMPLETE
    assert (await world.authority.publish()).status is OutcomeStatus.COMPLETE
    refused = {holder: await _raw(client, after(holder), "roomadmin")
               for holder in ("carol", "nobody-known", "quiet", "bob")}
    assert refused["carol"][0] == 400
    assert len(set(refused.values())) == 1, refused


async def test_a_scope_follows_the_tree_the_caller_sees(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    await world.person("gappy", "Gappy")
    await world.add(
        _allow("gappy", Action.MANAGE_GRANTS, FAMILY), _allow("gappy", Action.DELEGATE, HALL),
        Statement(Identity("gappy"), Action.MANAGE_GRANTS, SPACE, Effect.DENY, authored()))
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)
    reached = {i["id"]: i for i in (await get("/v1/management/resources", "gappy"))[
        "payload"]["items"]}
    assert rid[SPACE] not in reached and reached[rid[HALL]]["parent"] is None
    unit = await _walk(await aiohttp_client(world.door()), "gappy", _subjects(rid[FAMILY]))
    assert rid[HALL] not in {s["resource"] for item in unit for s in item["statements"]}
    room = (await get(_subjects(rid[HALL]), "gappy"))["payload"]["items"]
    assert {(_subject(i), s["resource"]) for i in room for s in i["statements"]} >= {
        ("anyone", rid[HALL]), ("bob", rid[HALL])}


async def test_a_space_in_scope_that_could_not_be_listed_makes_the_answer_partial(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    get = _getter(await aiohttp_client(world.door()))
    rid = await ids_of(get)
    world.directory.failing.add(GUILD)
    family = await get(_subjects(rid[FAMILY]), "wsadmin")
    assert family["outcome"] == "ok"
    assert family["from"] == {"source": "people.subjects", "complete": False,
                              "failed": ["people.discovery"]}
    assert family["payload"]["complete"] is False
    north = await get(_subjects(rid[NORTH]), "wsadmin")
    assert north["outcome"] == "ok" and north["from"]["complete"] is True
    assert north["payload"]["complete"] is True
    await world.person("quiet", "Quiet")
    # Nobody found there is not nobody, and reads alike for a known and an unknown name.
    nobody = [await get(_subjects(rid[FAMILY], f"&person={name}"), "wsadmin")
              for name in ("quiet", "nobody-known")]
    assert [(a["outcome"], a["payload"]["items"], a["payload"]["complete"], a["from"])
            for a in nobody] == [
        ("ok", [], False, family["from"])] * 2
    whole = await get(_subjects(rid[NORTH], "&person=nobody-known"), "wsadmin")
    assert (whole["outcome"], whole["payload"]) == ("nothing_found", None)
    # An action lost while it was asked releases not even that.
    world.grants.lose = _allow("wsadmin", Action.MANAGE_GRANTS, INSTANCE)
    refused = await get(_subjects(rid[FAMILY], "&person=nobody-known"), "wsadmin")
    assert (refused["outcome"], refused["payload"]) == ("unavailable", None)


async def test_an_action_lost_before_release_releases_nothing(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    world.grants.lose = _allow("roomadmin", Action.MANAGE_GRANTS, HALL)
    response = await client.get(_subjects(rid[HALL]), headers=_h("roomadmin"))
    body = await response.json()
    assert response.status == 503 and body["outcome"] == "unavailable"
    assert body["payload"] is None


async def test_pending_publication_reads_as_statements_does(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    get = _getter(client)
    rid = await ids_of(get)
    await world.open_operation("grant_access", HALL, subject="bob", effect="allow")
    items = (await get(_subjects(rid[FAMILY]), "unitadmin"))["payload"]["items"]
    bob = next(item for item in items if _subject(item) == "bob")["statements"]
    assert {(s["resource"], s["in_force"]) for s in bob} == {(rid[HALL], False), (rid[NORTH], True)}
    await world.open_operation("revoke_access", NORTH, subject=None, effect="allow")
    response = await client.get(_subjects(rid[FAMILY]), headers=_h("unitadmin"))
    assert response.status == 503
    assert (await get(_subjects(rid[HALL]), "roomadmin"))["outcome"] == "ok"


async def test_reads_and_grant_questions_do_not_grow_with_places_or_people(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    counts = []
    for size in (2, 40):
        world = await _seeded(tmp_path)
        world.directory.channels[GUILD] = {f"3{n:017d}": f"room-{n}" for n in range(size)}
        for n in range(size):
            await world.person(f"extra-{n}", f"Extra {n}")
        await world.add(*(_allow(f"extra-{n}", Action.VIEW, HALL) for n in range(size)))
        get = _getter(await aiohttp_client(world.door()))
        rid = await ids_of(get)
        world.grants.asks, world.reads.queries = 0, 0
        body = await get(_subjects(rid[INSTANCE]), "wsadmin")
        assert body["outcome"] == "ok"
        counts.append((world.grants.asks, world.reads.queries))
    assert counts == [(2, 2), (2, 2)]


async def test_no_answer_cursor_log_span_or_metric_carries_a_platform_id_or_raw_source(
    aiohttp_client: Any, tmp_path: Any, caplog: Any, monkeypatch: Any,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    world = await _seeded(tmp_path)
    client = await aiohttp_client(world.door())
    caplog.set_level(logging.DEBUG)
    seen = ""
    get = _getter(client)
    for person in ADMINS:
        for item in (await get("/v1/management/resources", person))["payload"]["items"]:
            first = await get(_subjects(item["id"], "&limit=1"), person)
            seen += json.dumps(first)
            if first["outcome"] == "ok":
                seen += json.dumps(await _walk(client, person, _subjects(item["id"], "&limit=1")))
    world.reads.down = True
    rid = await ids_of(get)
    seen += json.dumps(await get(_subjects(rid[INSTANCE]), "wsadmin"))
    assert '"outcome": "unavailable"' in seen
    spans = exporter.get_finished_spans()
    assert spans
    rendered = (
        seen + caplog.text + world.metrics.render() + "".join(s.to_json() for s in spans))
    for cursor in rendered.split('"next_cursor": "')[1:]:
        token = cursor.split('"')[0]
        rendered += base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
    for secret in (GUILD, CHANNEL, SIBLING, "sig-north", "sig-south", "sig-desk", PHONE,
                   SYNC_SERVICE, "sync:", "signal/", "discord/", *world.operations):
        assert secret not in rendered
