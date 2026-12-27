"""Web tests for `management` `people` and `changes`: whoever manages a place reads who is within
it and what was given or taken back there, and no byte tells them there is anything outside."""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from types import MappingProxyType
from typing import Any
from uuid import uuid4

import pytest

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    ResourceAddress,
    Statement,
)
from nora.domain.api import decode_cursor, encode_cursor
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
    unavailable,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.resource_registry import INSTANCE
from nora.testing.session_authority import FakeSessionAuthority
from tests.web.test_management_reach_api import (
    ADMINS,
    CHANNEL,
    DESK,
    FAMILY,
    GUILD,
    HALL,
    NORTH,
    PHONE,
    ROSTER,
    SIBLING,
    SIDE,
    SOUTH,
    SPACE,
    SYNC_SERVICE,
    UNKNOWN,
    WORK,
    World,
    _allow,
    _getter,
    _h,
    _raw,
    _seeded,
    ids_of,
)

AT: dict[ResourceAddress, Scope] = {
    NORTH: Scope(ScopeKind.ROOM, "signal/sig-north"),
    SOUTH: Scope(ScopeKind.ROOM, "signal/sig-south"),
    DESK: Scope(ScopeKind.ROOM, "signal/sig-desk"),
    HALL: Scope(ScopeKind.ROOM, f"discord/{GUILD}/{CHANNEL}"),
    SIDE: Scope(ScopeKind.ROOM, f"discord/{GUILD}/{SIBLING}"),
    FAMILY: Scope(ScopeKind.UNIT, "family"),
    WORK: Scope(ScopeKind.UNIT, "work"),
}
Change = Callable[[World], Awaitable[Any]]


def _people(within: str, extra: str = "") -> str:
    return f"/v1/management/people?within={within}{extra}"


def _changes(resource: str, extra: str = "") -> str:
    return f"/v1/management/changes?resource={resource}{extra}"


async def _join(
    world: World, person: str, where: ResourceAddress, source: str = "registration",
) -> None:
    out = await world.bindings.set_membership(
        person_id=person, scope=AT[where], member=True, source=source)
    assert out.status is OutcomeStatus.COMPLETE


async def _account(
    world: World, person: str, platform: str, kind: str, value: str, label: str | None = None,
) -> None:
    await world.bindings.register(
        person=ManagedPerson(person, PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=str(uuid4()), person_id=person, platform=platform,
            identifiers=frozenset({Identifier(platform, kind, value)}),
            state=AccountState.BOUND, label=label))


async def _world(tmp: Any, **variant: Any) -> World:
    """The seeded tree, with bob in North, dora in the server's hall and erin in the other unit."""
    world = await _seeded(tmp, **variant)
    for person in ("dora", "erin"):
        await world.person(person, person.title())
    await _account(world, "dora", "discord", "user_id", "200000000000000001", "dora's desk")
    for person, where in (("bob", NORTH), ("dora", HALL), ("erin", DESK)):
        await _join(world, person, where)
    return world


async def _names(client: Any, person: str, path: str) -> list[str]:
    payload = (await _getter(client)(path, person))["payload"]
    return [item["id"] for item in payload["items"]] if payload else []


async def _one(client: Any, person: str, path: str, wanted: str) -> dict[str, Any]:
    items = (await _getter(client)(path, person))["payload"]["items"]
    found: dict[str, Any] = next(item for item in items if item["id"] == wanted)
    return found


async def test_each_reads_the_members_and_the_holders_whose_statements_they_may_read(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    client = await aiohttp_client((await _world(tmp_path)).door())
    rid = await ids_of(_getter(client))
    # `members` may only add people: who holds a statement and is no member is not theirs to know.
    assert await _names(client, "members", _people(rid[FAMILY])) == ["bob", "dora"]
    assert await _names(client, "roomadmin", _people(rid[HALL])) == ["bob", "dora"]
    assert await _names(client, "unitadmin", _people(rid[FAMILY])) == [
        "alice", "bob", "carol", "dora"]
    assert await _names(client, "unitdelegate", _people(rid[FAMILY])) == [
        "bob", "carol", "dora", "members", "roomadmin", "spaceadmin", "unitadmin",
        "unitdelegate"]
    assert "erin" in await _names(client, "wsadmin", _people(rid[INSTANCE]))
    assert await _names(client, "wsadmin", _people(rid[WORK])) == ["erin"]


async def test_whoever_is_in_subjects_is_in_people_and_in_the_same_order(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    await world.add(_allow("nobody-known", Action.VIEW, HALL), _allow("erin", Action.VIEW, NORTH))
    client = await aiohttp_client(world.door())
    get = _getter(client)
    rid = await ids_of(get)
    joined = 0
    for person in (*ADMINS, "members"):
        for where in rid.values():
            held = (await get(
                f"/v1/management/subjects?within={where}&limit=50", person))["payload"]
            holders = [i["subject"]["id"] for i in held["items"]
                       if i["subject"] != "anyone"] if held else []
            people = await _names(client, person, _people(where, "&limit=50"))
            on_record = [one for one in holders if one != "nobody-known"]
            assert [one for one in people if one in on_record] == on_record, (person, where)
            joined += len(on_record) > 1
    assert joined


async def test_a_person_carries_these_fields_and_no_other(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    assert await _one(client, "roomadmin", _people(rid[HALL]), "dora") == {
        "id": "dora", "name": "Dora", "suspended": False, "ready": None,
        "accounts": [{"platform": "discord", "label": "dora's desk", "phone_ends": None}],
        "member_lists": [{"resource": rid[HALL], "state": "unknown"}]}
    await world.bindings.set_lifecycle(person_id="dora", lifecycle=PersonLifecycle.SUSPENDED)
    assert (await _one(client, "roomadmin", _people(rid[HALL]), "dora"))["suspended"] is True


async def _elsewhere_member(world: World) -> None:
    await _join(world, "erin", WORK)
    await _join(world, "dora", DESK)


async def _alias(world: World) -> None:
    await world.person("dora-before", "Dora too")
    out = await world.bindings.consolidate(survivor="dora", former="dora-before")
    assert out.status is OutcomeStatus.COMPLETE


#: What stands outside the reach of the one who reads, each by its rule. `person` reads all they
#: can of both worlds.
OUTSIDE: dict[str, tuple[str, Change]] = {
    "members of another unit": ("unitadmin", _elsewhere_member),
    "a statement in another unit": (
        "unitadmin", lambda w: w.add(_allow("erin", Action.VIEW, DESK))),
    "a statement on what is above": (
        "roomadmin", lambda w: w.add(_allow("erin", Action.SPEAK, FAMILY))),
    "anyone allowed above": (
        "unitadmin", lambda w: w.add(Statement(ANYONE, Action.VIEW, INSTANCE, Effect.ALLOW))),
    "a member of a sibling room": ("roomadmin", lambda w: _join(w, "carol", NORTH)),
    "a statement on a sibling room": (
        "spaceadmin", lambda w: w.add(_allow("carol", Action.VIEW, NORTH))),
    "a management action, for who may not delegate": (
        "unitadmin", lambda w: w.add(_allow("erin", Action.DELEGATE, FAMILY))),
    "private messages, for who may only delegate": (
        "unitdelegate", lambda w: w.add(_allow("erin", Action.DIRECT, FAMILY))),
    "private messages, for who may only add people": (
        "members", lambda w: w.add(_allow("erin", Action.DIRECT, FAMILY))),
    "a statement, for who may only add people": (
        "members", lambda w: w.add(_allow("erin", Action.VIEW, NORTH))),
    "an account on a platform with no room in reach": (
        "unitadmin", lambda w: _account(w, "dora", "telegram", "user_id", "4242", "tg")),
    "an account on a platform they are not seen on there": (
        "unitadmin", lambda w: _account(w, "bob", "discord", "user_id", "2002", "bob dc")),
    "an account that locates them": (
        "wsadmin", lambda w: _account(w, "dora", "life360", "member_id", "l360", "phone")),
}


async def _both(aiohttp_client: Any, tmp: Any, person: str, change: Change) -> None:
    """Every answer of both reads is the same, byte for byte, with and without `change`."""
    base, other = await _world(tmp), await _world(tmp)
    await change(other)
    first, second = await aiohttp_client(base.door()), await aiohttp_client(other.door())
    ids = list((await ids_of(_getter(first))).values())
    answered = 0
    for rid in [*ids, UNKNOWN]:
        for path in (_people(rid), _people(rid, "&limit=1"), _changes(rid),
                     _changes(rid, "&limit=1"), f"/v1/management/changes?within={rid}"):
            answer = await _raw(first, path, person)
            answered += b'"ok"' in answer[1]
            assert answer == await _raw(second, path, person), (person, path)
        asked = {"collection": "people", "within": rid, "words": "er"}
        found = [await (await client.post(
            "/v1/management/queries", json=asked, headers=_h(person))).json()
            for client in (first, second)]
        assert found[0]["payload"] == found[1]["payload"]
        assert found[0]["outcome"] == found[1]["outcome"]
    assert answered  # what is compared is not only silence


@pytest.mark.parametrize("rule", OUTSIDE)
async def test_nothing_outside_the_reach_changes_a_byte(
    aiohttp_client: Any, tmp_path: Any, rule: str,
) -> None:
    await _both(aiohttp_client, tmp_path, *OUTSIDE[rule])


async def test_that_two_identities_became_one_changes_no_byte(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    async def linked_with_a_statement(world: World) -> None:
        await world.person("bob-before", "Bob too")
        await world.add(_allow("bob-before", Action.SPEAK, SOUTH))
        await world.bindings.consolidate(survivor="bob", former="bob-before")
        await world.statements.change(
            add=(_allow("bob", Action.SPEAK, SOUTH),),
            release=(_allow("bob-before", Action.SPEAK, SOUTH),), operation_id="op-link")

    async def always_one(world: World) -> None:
        await world.add(_allow("bob", Action.SPEAK, SOUTH))

    # An account linked on a platform they are not seen on, then a statement moved by the link.
    base, other = await _world(tmp_path), await _world(tmp_path)
    await always_one(base)
    await linked_with_a_statement(other)
    first, second = await aiohttp_client(base.door()), await aiohttp_client(other.door())
    rid = await ids_of(_getter(first))
    told = await _raw(first, _changes(rid[SOUTH]), "unitadmin")
    assert json.loads(told[1])["payload"]["items"]
    assert told == await _raw(second, _changes(rid[SOUTH]), "unitadmin")
    await _both_people_alike(aiohttp_client, tmp_path)


async def _both_people_alike(aiohttp_client: Any, tmp: Any) -> None:
    base, other = await _world(tmp), await _world(tmp)
    await _alias(other)  # the retired identity's account is on Signal, where dora is not seen
    first, second = await aiohttp_client(base.door()), await aiohttp_client(other.door())
    rid = await ids_of(_getter(first))
    for path in (_people(rid[FAMILY]), _people(rid[HALL])):
        assert await _raw(first, path, "spaceadmin") == await _raw(second, path, "spaceadmin")
        assert await _raw(first, path, "unitadmin") == await _raw(second, path, "unitadmin")


async def test_an_account_is_shown_by_its_label_and_never_by_a_number_or_a_handle(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    shown = {}
    for n, (label, value) in enumerate((
        ("kitchen phone", "+15550100011"), (None, "+15550100022"),
        ("+1 555 010 0033", "+15550100033"),
        ("call 5550100044", "+15550199999"), ("@handle", "+15550100055"),
        (None, "7766"), (None, "+17765"),
    )):
        person = f"held-{n}"
        await world.bindings.register(
            person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person),
            account=ManagedAccount(str(uuid4()), person, "signal", frozenset({
                Identifier("signal", "phone", value), Identifier("signal", "uuid", str(uuid4()))}),
                AccountState.BOUND, label=label))
        await _join(world, person, NORTH)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    status, raw = await _raw(client, _people(rid[NORTH]), "unitadmin")
    for item in json.loads(raw)["payload"]["items"]:
        shown[item["id"]] = [(a["label"], a["phone_ends"]) for a in item["accounts"]]
    assert status == 200 and shown == {
        "bob": [(None, None)], "held-0": [("kitchen phone", None)], "held-1": [(None, "0022")],
        "held-2": [(None, "0033")], "held-3": [(None, "9999")], "held-4": [(None, "0055")],
        # Four digits would be the whole number, and of five they are only its end.
        "held-5": [(None, None)], "held-6": [(None, "7765")]}
    assert b"55501" not in raw and b"@" not in raw and b"7766" not in raw


async def test_a_label_that_holds_the_accounts_own_handle_or_id_is_not_shown(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    for person, kind, value, label in (
        ("fay", "user_id", "fay_h", "ask FAY_H first"), ("gus", "user_id", "4242", "desk 4242"),
        ("hal", "user_id", "4343", "desk 4242"),
    ):
        await world.person(person, person.title())
        await _account(world, person, "discord", kind, value, label)
        await _join(world, person, HALL)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    told = {person: (await _one(client, "roomadmin", _people(rid[HALL]), person))["accounts"]
            for person in ("fay", "gus", "hal")}
    assert {person: [a["label"] for a in accounts] for person, accounts in told.items()} == {
        "fay": [None], "gus": [None], "hal": ["desk 4242"]}


async def test_of_two_accounts_on_one_platform_neither_is_told(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    await _account(world, "dora", "discord", "user_id", "200000000000000002", "dora elsewhere")
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    assert (await _one(client, "roomadmin", _people(rid[HALL]), "dora"))["accounts"] == [
        {"platform": "discord", "label": None, "phone_ends": None}]


async def test_a_second_account_takes_the_label_or_the_digits_away_and_nothing_else(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    """What `access.md` says openly: the gap can hint that there is another account, and no
    byte of the answer says which, or where."""
    world = await _world(tmp_path)
    await world.bindings.register(
        person=ManagedPerson("fay", PersonLifecycle.ACTIVE, display_name="Fay"),
        account=ManagedAccount(
            str(uuid4()), "fay", "signal",
            frozenset({Identifier("signal", "phone", "+15550100066")}), AccountState.BOUND))
    await _join(world, "fay", NORTH)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    probes = (
        ("roomadmin", HALL, "dora", "discord", "user_id", "label", "dora's desk"),
        ("unitadmin", NORTH, "fay", "signal", "uuid", "phone_ends", "0066"))
    for reader, where, person, platform, kind, told, value in probes:
        before = await _one(client, reader, _people(rid[where]), person)
        assert before["accounts"][0][told] == value
        await _account(world, person, platform, kind, str(uuid4()), "elsewhere")
        after = await _one(client, reader, _people(rid[where]), person)
        gap = [{**before["accounts"][0], told: None}]
        assert after == {**before, "accounts": gap}


async def test_a_member_under_any_id_of_a_room_is_in_it(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    out = await world.bindings.set_membership(
        person_id="erin", scope=Scope(ScopeKind.ROOM, "signal/sig-north-other"), member=True,
        source="registration")
    assert out.status is OutcomeStatus.COMPLETE
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    assert await _names(client, "unitadmin", _people(rid[NORTH])) == ["bob", "erin"]
    assert await _names(client, "unitadmin", _people(rid[SOUTH])) == []


async def test_a_retired_room_is_read_with_its_people_and_changes_by_who_manages_above_it(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    given = _allow("bob", Action.VIEW, SIDE)
    await world.add(given)
    await world.statements.change(release=(given,), operation_id="op-back")
    await world.add(_allow("carol", Action.SPEAK, SIDE))
    await _join(world, "erin", SIDE)
    client = await aiohttp_client(world.door())
    get = _getter(client)
    rid = await ids_of(get)
    paths = (_people(rid[SIDE]), _changes(rid[SIDE]),
             f"/v1/management/changes?within={rid[SPACE]}", _people(rid[SPACE]))
    live = [await _raw(client, path, "spaceadmin") for path in paths]
    world.directory.channels[GUILD] = {CHANNEL: "hall"}
    side = await get(f"/v1/management/resources/{rid[SIDE]}", "spaceadmin")
    assert side["payload"]["retired"] is True
    assert await _names(client, "spaceadmin", paths[0]) == ["carol", "erin"]
    changes = (await get(paths[1], "spaceadmin"))["payload"]["items"]
    assert [(c["kind"], c["subject"]["id"]) for c in changes] == [
        ("given", "carol"), ("taken_back", "bob"), ("given", "bob")]
    # Retired says nothing new about who is there or what was done there.
    assert [await _raw(client, path, "spaceadmin") for path in paths] == live
    # Whoever manages only the room beside it finds what they find for no room at all.
    for make in (_people, _changes):
        assert await _raw(client, make(rid[SIDE]), "roomadmin") == (
            await _raw(client, make(UNKNOWN), "roomadmin"))


async def test_a_member_list_of_a_whole_unit_says_on_which_platform_they_are_seen(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    await world.person("fay", "Fay")
    await _account(world, "fay", "discord", "user_id", "200000000000000003", "fay dc")
    await _join(world, "fay", FAMILY, ROSTER)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    assert (await _one(client, "unitadmin", _people(rid[FAMILY]), "fay"))["accounts"] == [
        {"platform": "discord", "label": "fay dc", "phone_ends": None}]


async def test_only_who_may_delegate_within_it_reads_whether_somebody_else_has_the_proof(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    world.sessions.strong |= dict.fromkeys(("dora", "unitadmin"), frozenset({"passkey"}))
    # Grants for the whole unit, and delegate in one room of it alone.
    await world.person("both", "Both")
    await world.add(_allow("both", Action.MANAGE_GRANTS, FAMILY),
                    _allow("both", Action.DELEGATE, HALL))
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))

    async def ready(person: str, where: ResourceAddress = HALL) -> dict[str, bool | None]:
        items = (await _getter(client)(_people(rid[where]), person))["payload"]["items"]
        return {item["id"]: item["ready"] for item in items}

    assert await ready("spaceadmin") == {
        "bob": False, "both": False, "dora": True, "roomadmin": False}
    assert (await ready("both", FAMILY))["dora"] is True
    # Nobody signs in as them: that is a no, and not something that could not be read.
    world.sessions.admitted.discard("bob")
    body = await _getter(client)(_people(rid[HALL]), "spaceadmin")
    assert {i["id"]: i["ready"] for i in body["payload"]["items"]}["bob"] is False
    assert body["from"]["complete"] is True
    assert set((await ready("both", NORTH)).values()) == {None}
    assert set((await ready("members")).values()) == {None}
    # One's own is told to everybody, and nobody else's with it.
    await _join(world, "unitadmin", HALL)
    assert await ready("unitadmin") == {"bob": None, "dora": None, "unitadmin": True}


class _NoProofs(FakeSessionAuthority):
    """Kratos answers who is calling and not what proofs somebody has."""

    asked = 0

    async def strong_proofs(self, *, external_id: str) -> Any:
        self.asked += 1
        return unavailable("down"), None


async def test_a_proof_that_cannot_be_read_is_said_to_be_so_and_never_a_no(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    broken = _NoProofs()
    broken.by_token, broken.admitted = world.sessions.by_token, world.sessions.admitted
    world.sessions = broken
    for n in range(30):
        await world.person(f"extra-{n}", f"Extra {n}")
        await _join(world, f"extra-{n}", HALL)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    body = await _getter(client)(_people(rid[HALL], "&limit=50"), "spaceadmin")
    assert body["outcome"] == "ok" and body["payload"]["complete"] is True
    assert body["from"] == {
        "source": "people.people", "complete": False, "failed": ["people.proofs"]}
    assert len(body["payload"]["items"]) == 33
    assert {item["ready"] for item in body["payload"]["items"]} == {None}
    assert broken.asked <= 8  # an outage costs one wait, not one for each person
    grants_only = await _getter(client)(_people(rid[HALL]), "roomadmin")
    assert grants_only["from"]["complete"] is True


async def test_what_is_out_of_reach_and_what_is_not_there_answer_the_same(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    client = await aiohttp_client((await _world(tmp_path)).door())
    rid = await ids_of(_getter(client))
    for make in (_people, _changes):
        unknown = await _raw(client, make(UNKNOWN), "roomadmin")
        assert json.loads(unknown[1])["outcome"] == "nothing_found"
        for person, where in (("roomadmin", rid[NORTH]), ("roomadmin", rid[INSTANCE]),
                              ("viewer", rid[HALL]), ("bob", rid[NORTH]),
                              ("unitadmin", rid[DESK])):
            assert await _raw(client, make(where), person) == unknown, (person, make)
    nobody = await _raw(client, _changes(UNKNOWN), "members")
    assert await _raw(client, _changes(rid[HALL]), "members") == nobody


async def test_people_are_searched_by_name_in_the_body_alone(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    client = await aiohttp_client((await _world(tmp_path)).door())
    rid = await ids_of(_getter(client))

    async def ask(**body: Any) -> tuple[int, Any]:
        response = await client.post(
            "/v1/management/queries", json={"collection": "people", **body},
            headers=_h("unitadmin"))
        return response.status, await response.json()

    status, body = await ask(within=rid[FAMILY], words="O")
    assert status == 200 and [i["id"] for i in body["payload"]["items"]] == [
        "bob", "carol", "dora"]
    status, body = await ask(within=rid[FAMILY], words="erin")
    assert (status, body["outcome"]) == (200, "nothing_found")
    first = (await ask(within=rid[FAMILY], words="o", limit=1))[1]["payload"]
    assert (await ask(within=rid[FAMILY], words="r", cursor=first["next_cursor"]))[0] == 400
    assert (await ask(within=rid[FAMILY], words=""))[0] == 400
    response = await client.get(_people(rid[FAMILY], "&words=bob"), headers=_h("unitadmin"))
    assert response.status == 400


async def test_a_cursor_for_another_question_or_naming_whom_it_does_not_find_is_refused_alike(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    page = (await _getter(client)(_people(rid[FAMILY], "&limit=2"), "unitadmin"))["payload"]
    cursor = page["next_cursor"]
    assert decode_cursor(cursor)["after"] == "bob"  # who is found in the hall too

    def after(name: str) -> str:
        made = encode_cursor({**decode_cursor(cursor), "after": name})
        return _people(rid[FAMILY], f"&limit=1&cursor={made}")

    assert (await client.get(after("bob"), headers=_h("unitadmin"))).status == 200
    refused = {await _raw(client, path, "unitadmin") for path in (
        after("erin"), after("nobody-known"), after("bob\x00"),
        _people(rid[HALL], f"&cursor={cursor}"), _changes(rid[HALL], f"&cursor={cursor}"))}
    assert len(refused) == 1 and next(iter(refused))[0] == 400


async def test_a_space_that_could_not_be_listed_leaves_the_people_partial(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    world.directory.failing.add(GUILD)
    body = await _getter(client)(_people(rid[FAMILY]), "unitadmin")
    assert body["outcome"] == "ok" and body["payload"]["complete"] is False
    assert body["from"]["failed"] == ["people.discovery"]
    # Nobody found where a room may be missing is not nobody.
    response = await client.post("/v1/management/queries", headers=_h("members"), json={
        "collection": "people", "within": rid[SPACE], "words": "nobody"})
    space = await response.json()
    assert (space["outcome"], space["payload"]["items"], space["payload"]["complete"]) == (
        "ok", [], False)


@pytest.mark.parametrize("make", [_people, _changes])
async def test_an_action_lost_while_it_was_asked_releases_nothing(
    aiohttp_client: Any, tmp_path: Any, make: Callable[[str], str],
) -> None:
    world = await _world(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    world.grants.lose = _allow("roomadmin", Action.MANAGE_GRANTS, HALL)
    response = await client.get(make(rid[HALL]), headers=_h("roomadmin"))
    assert response.status == 503 and (await response.json())["payload"] is None


async def test_a_store_that_fails_is_unavailable_and_never_nobody(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    world.reads.down = True
    for path in (_people(rid[HALL]), _changes(rid[HALL])):
        response = await client.get(path, headers=_h("roomadmin"))
        assert response.status == 503 and (await response.json())["outcome"] == "unavailable"


async def test_changes_say_what_was_given_and_taken_back_newest_first(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    given = _allow("dora", Action.SPEAK, HALL)
    await world.add(given)
    await world.bindings.record_operation(OperationRecord(
        "op-back", "revoke_access", OperationJournalState.COMPLETE, MappingProxyType({}),
        actor="unitadmin"))
    await world.statements.change(release=(given,), operation_id="op-back")
    client = await aiohttp_client(world.door())
    get = _getter(client)
    rid = await ids_of(get)
    body = await get(_changes(rid[HALL]), "spaceadmin")
    items = body["payload"]["items"]
    assert body["payload"]["order"] == "changed_at desc" and body["payload"]["complete"] is True
    assert [(i["kind"], i["action"], i["effect"], i["changed_by"]) for i in items[:2]] == [
        ("taken_back", "speak", "allow", {"id": "unitadmin", "name": "Unitadmin"}),
        ("given", "speak", "allow", None)]
    assert items[0]["act"] != items[1]["act"] and "op-back" not in json.dumps(items)
    assert items[0]["subject"] == {"id": "dora", "name": "Dora"} and (
        datetime.fromisoformat(items[0]["changed_at"])
        > datetime.fromisoformat(items[1]["changed_at"]))
    # The server's own list is named to who manages the server, and only called one to others.
    assert {"kind": "member_list", "resource": rid[SPACE]} in [i["source"] for i in items]
    room = (await get(_changes(rid[HALL]), "roomadmin"))["payload"]["items"]
    assert {"kind": "member_list"} in [i["source"] for i in room]
    walked, cursor = [], ""
    while True:
        page = (await get(_changes(rid[HALL], f"&limit=1{cursor}"), "spaceadmin"))["payload"]
        walked += page["items"]
        if page["next_cursor"] is None:
            break
        cursor = f"&cursor={page['next_cursor']}"
    assert walked == items


async def test_what_one_operation_took_back_reads_as_one_act_and_the_next_as_another(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    three = [_allow(who, Action.VIEW, HALL) for who in ("alice", "carol", "erin")]
    await world.add(*three)
    await world.statements.change(release=three[:2], operation_id="op-two")
    await world.statements.change(release=three[2:], operation_id="op-one")
    client = await aiohttp_client(world.door())
    get = _getter(client)
    items = (await get(_changes((await ids_of(get))[HALL]), "spaceadmin"))["payload"]["items"]
    acts = [item["act"] for item in items[:6]]
    assert [item["kind"] for item in items[:6]] == ["taken_back"] * 3 + ["given"] * 3
    assert None not in acts and len(set(acts)) == 3
    assert acts == [acts[0], *[acts[1]] * 2, *[acts[3]] * 3]


async def test_changes_within_a_place_are_those_of_each_place_in_it_and_of_one_person(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    client = await aiohttp_client(world.door())
    get = _getter(client)
    rid = await ids_of(get)

    async def told(person: str, query: str) -> list[str]:
        payload = (await get(f"/v1/management/changes?{query}&limit=50", person))["payload"]
        return sorted(json.dumps(item) for item in payload["items"]) if payload else []

    for person in (*ADMINS, "members"):
        reached = {i["id"]: i for i in (await get(
            "/v1/management/resources?limit=50", person))["payload"]["items"]}
        top = next(i for i, item in reached.items() if item["parent"] is None)
        each = [line for place in reached for line in await told(person, f"resource={place}")]
        assert await told(person, f"within={top}") == sorted(each), person
        if each:
            assert {json.loads(line)["resource"] for line in each} <= set(reached)
    # Within one room of a wider reach is that room alone.
    north = await told("unitadmin", f"resource={rid[NORTH]}")
    assert north and await told("unitadmin", f"within={rid[NORTH]}") == north
    bobs = await told("unitadmin", f"within={rid[FAMILY]}&person=bob")
    assert {json.loads(line)["subject"]["id"] for line in bobs} == {"bob"}
    assert {json.loads(line)["resource"] for line in bobs} == {rid[NORTH], rid[HALL]}
    anyone = await told("unitadmin", f"within={rid[FAMILY]}&person=anyone")
    assert [json.loads(line)["subject"] for line in anyone] == ["anyone"]
    unknown = await _raw(client, _changes(UNKNOWN), "roomadmin")
    for query in (f"within={rid[FAMILY]}", f"within={rid[HALL]}&person=erin",
                  f"within={rid[HALL]}&person=nobody-known", f"resource={rid[HALL]}&person=erin"):
        path = f"/v1/management/changes?{query}"
        assert await _raw(client, path, "roomadmin") == unknown, query
    for query in ("", f"resource={rid[HALL]}&within={rid[HALL]}", "person=bob"):
        response = await client.get(f"/v1/management/changes?{query}", headers=_h("roomadmin"))
        assert response.status == 400, query
    world.directory.failing.add(GUILD)
    body = await get(f"/v1/management/changes?within={rid[FAMILY]}", "unitadmin")
    assert body["payload"]["complete"] is False
    assert body["from"]["failed"] == ["people.discovery"]


async def test_changes_are_read_by_the_rule_that_shows_a_statement(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    world = await _world(tmp_path)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    for person in (*ADMINS, "members", "viewer"):
        for where in rid.values():
            standing = (await _getter(client)(
                f"/v1/management/statements?resource={where}&limit=50", person))["payload"]
            changed = (await _getter(client)(_changes(where, "&limit=50"), person))["payload"]
            told = [{(json.dumps(i["subject"]), i["action"], i["effect"]) for i in p["items"]}
                    if p else set() for p in (standing, changed)]
            assert told[0] == told[1], (person, where)


async def test_no_answer_cursor_or_log_carries_a_platform_id_or_a_raw_source(
    aiohttp_client: Any, tmp_path: Any, caplog: Any,
) -> None:
    world = await _world(tmp_path)
    await _join(world, "alice", NORTH)
    client = await aiohttp_client(world.door())
    rid = await ids_of(_getter(client))
    caplog.set_level(logging.DEBUG)
    seen = ""
    for person in ADMINS:
        for where in rid.values():
            for path in (_people(where), _people(where, "&limit=1"), _changes(where),
                         _changes(where, "&limit=1")):
                body = await _getter(client)(path, person)
                seen += json.dumps(body)
                if body["payload"] and body["payload"]["next_cursor"]:
                    seen += json.dumps(decode_cursor(body["payload"]["next_cursor"]))
    world.reads.down = True
    await _getter(client)(_people(rid[NORTH]), "wsadmin")
    seen += caplog.text
    for secret in (PHONE, GUILD, CHANNEL, "sig-north", "sync:", SYNC_SERVICE, "op-",
                   "200000000000000001"):
        assert secret not in seen, secret


async def test_the_reads_and_grant_questions_do_not_grow_with_the_people(
    aiohttp_client: Any, tmp_path: Any,
) -> None:
    counts = []
    for size in (2, 40):
        world = await _world(tmp_path)
        for n in range(size):
            await world.person(f"extra-{n}", f"Extra {n}")
            await _join(world, f"extra-{n}", HALL)
        client = await aiohttp_client(world.door())
        rid = await ids_of(_getter(client))
        world.grants.asks, world.reads.queries = 0, 0
        for path in (_people(rid[INSTANCE]), _changes(rid[INSTANCE])):
            assert (await _getter(client)(path, "wsadmin"))["outcome"] == "ok"
        counts.append((world.grants.asks, world.reads.queries))
    assert counts == [(4, 2), (4, 2)]
