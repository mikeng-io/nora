"""`management` `configuration-changes` of connections at the public door, over Postgres and the
main process's loop: what is told of each, never a credential, and to each reader their kinds."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest

from nora.app.connection_trials import Tried
from nora.domain.access_contract import Action, Effect
from nora.domain.api import decode_cursor
from nora.domain.resource_registry import INSTANCE
from tests.infra.test_connection_operations_door import (
    ANOTHER,
    EVERYTHING,
    HERS,
    MANAGER,
    OTHER,
    RATES,
    SETTER,
    VALUE,
    Nora,
)
from tests.infra.test_connection_operations_door import logins as logins
from tests.infra.test_connection_operations_door import nora as nora
from tests.web.test_management_reach_api import _allow

CHANGES = "configuration-changes"


def brief(items: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(one["change"], one["subject"], one["outcome"], one["reason"]) for one in items]


def alike(body: dict[str, Any]) -> dict[str, Any]:
    """An answer without what differs between any two."""
    return {name: part for name, part in body.items() if name not in ("when", "trace_id")}


async def _price(nora: Nora, model: str) -> None:
    revision = "0" * 32
    for _ in range(2):  # the first is refused and tells the one that is right
        _, said = await nora.post("set_price", model, person=SETTER, price=RATES,
                                  applies="every_call", revision=revision)
        revision = said["payload"]["revision"]
    assert said["outcome"] == "complete", said


async def _pages(nora: Nora, person: str, limit: int) -> list[list[dict[str, Any]]]:
    pages, cursor = [], ""
    while cursor is not None:
        body = await nora.read(
            f"{CHANGES}?limit={limit}" + (f"&cursor={cursor}" if cursor else ""), person)
        assert (body["outcome"], body["payload"]["complete"]) == ("ok", True)
        pages.append(body["payload"]["items"])
        cursor = body["payload"]["next_cursor"]
    return pages


async def test_each_change_of_a_connection_is_told_with_who_asked_and_how_it_ended(nora) -> None:
    nora.answers.update({VALUE: Tried("works"), OTHER: Tried("turned_away")})
    given = await nora.give("tavily", VALUE, person=MANAGER)
    [running] = await nora.items(CHANGES)
    assert (running["outcome"], running["reason"]) == ("running", None)
    await nora.done(given)
    [first] = await nora.items(CHANGES)
    assert first == {
        "id": running["id"], "change": "credential_given", "subject": "tavily", "name": "Tavily",
        "before": None, "after": None, "at": running["at"], "outcome": "done", "reason": None,
        "by": {"id": MANAGER, "name": "Members"}}

    await nora.done(await nora.give("tavily", OTHER))
    for kind in ("pause_connection", "resume_connection", "disconnect"):
        assert await nora.done(await nora.ask(kind, "tavily")) == ("complete", None)
    await nora.done(await nora.give("tavily", VALUE))
    told = await nora.items(CHANGES)
    assert brief(told) == [
        ("credential_given", "tavily", "done", None),  # none was left to replace
        ("disconnected", "tavily", "done", None), ("resumed", "tavily", "done", None),
        ("paused", "tavily", "done", None),
        ("credential_replaced", "tavily", "failed", "turned_away"),
        ("credential_given", "tavily", "done", None)]
    assert [one["by"]["id"] for one in told] == [EVERYTHING] * 5 + [MANAGER]
    for one in told:
        assert (await nora.read(f"{CHANGES}/{one['id']}"))["payload"] == one


async def test_a_key_is_replaced_only_where_one_was_in_use(nora: Nora) -> None:
    nora.answers.update({VALUE: Tried("no_answer"), OTHER: Tried("works")})
    # Another service's key, by the same name, is none of this one.
    await nora.sql("INSERT INTO credential_event (service, name, version, act, process) "
                   "VALUES ('exa', 'key', 'generated', 'replace', 'main')")
    for value in (VALUE, OTHER, OTHER, VALUE, OTHER):
        await nora.done(await nora.give("tavily", value))
    assert brief(await nora.items(CHANGES))[::-1] == [
        ("credential_given", "tavily", "failed", "no_answer"),
        ("credential_given", "tavily", "done", None),
        ("credential_replaced", "tavily", "done", None),
        ("credential_replaced", "tavily", "failed", "no_answer"),
        ("credential_replaced", "tavily", "done", None)]


async def test_an_account_that_is_meant_and_one_that_is_left_are_told_once_each(nora) -> None:
    nora.answers[VALUE] = Tried("works", HERS)
    given = await nora.give("telegram", VALUE)
    await nora.main.once()
    assert brief(await nora.items(CHANGES)) == [
        ("credential_given", "telegram", "running", None)]  # until somebody says it is meant
    await nora.done(await nora.ask("leave_connecting", "telegram", trying=given["id"]))
    assert brief(await nora.items(CHANGES)) == [("credential_given", "telegram", "failed", "left")]
    await nora.connect_telegram()
    assert brief(await nora.items(CHANGES))[:2] == [
        ("connected", "telegram", "done", None), ("credential_given", "telegram", "done", None)]


async def test_no_change_tells_a_credential_an_account_or_an_address(nora: Nora) -> None:
    nora.answers[OTHER] = Tried("works", ANOTHER)
    await nora.connect_telegram()
    await nora.done(await nora.give("telegram", OTHER))
    # The plain provider of models, whose name elsewhere is the host of its address.
    await nora.sql("INSERT INTO managed_operation (operation_id, kind, state, outcome, snapshot) "
                   "VALUES ('at-host', 'pause_connection', 'complete', 'complete', "
                   """'{"subject": "models", "revision": "planted-revision"}')""")
    told = await nora.items(CHANGES)
    assert (told[0]["subject"], told[0]["name"], told[0]["by"]) == ("models", None, None)
    assert brief(told)[1] == ("credential_replaced", "telegram", "failed", "other_account")
    assert {frozenset(one) for one in told} == {frozenset({
        "id", "change", "subject", "name", "before", "after", "at", "by", "outcome", "reason"})}
    text = json.dumps(told)
    ids = [row[0] for row in await nora.sql("SELECT operation_id FROM managed_operation")]
    for secret in (VALUE, OTHER, HERS.key, HERS.name, ANOTHER.key, ANOTHER.name, "planted",
                   "://", *ids):
        assert str(secret) not in text
    assert not any(key in text for key in ("asks", "length", "account_", "revision\""))


async def test_each_reader_has_their_own_kinds_whole_and_no_sign_of_the_others(nora) -> None:
    nora.answers[VALUE] = Tried("works")
    for n in range(3):  # each is between two of the other
        await _price(nora, f"m{n}")
        await nora.done(await nora.give("tavily", VALUE))
    whole = await nora.items(CHANGES)
    assert [one["change"] for one in whole] == [
        "credential_replaced", "price", "credential_replaced", "price", "credential_given",
        "price"]
    for person, theirs in ((EVERYTHING, whole), (SETTER, whole[1::2]), (MANAGER, whole[::2])):
        for limit in (1, 2, 3, 6, 50):
            pages = await _pages(nora, person, limit)
            assert [one for page in pages for one in page] == theirs
            # Every page is full, and the last names no next one, though others follow.
            assert [len(page) for page in pages] == [
                min(limit, len(theirs) - at) for at in range(0, len(theirs), limit)]
    for person, others in ((SETTER, whole[::2]), (MANAGER, whole[1::2])):
        nothing = alike(await nora.read(f"{CHANGES}/{'0' * 32}", person))
        assert (nothing["outcome"], nothing["payload"]) == ("nothing_found", None)
        for one in others:
            assert alike(await nora.read(f"{CHANGES}/{one['id']}", person)) == nothing
    # A cursor names the last that was told, and one of the other kind opens nothing.
    first = await nora.read(f"{CHANGES}?limit=1", SETTER)
    assert decode_cursor(first["payload"]["next_cursor"])["n"] == "m2"
    beyond = (await nora.read(f"{CHANGES}?limit=1"))["payload"]["next_cursor"]
    assert await nora.items(f"{CHANGES}?cursor={beyond}", SETTER) == whole[1::2]


async def test_who_may_make_none_reads_nothing_and_an_empty_list_tells_no_other(nora) -> None:
    await _price(nora, "m")
    body = await nora.read(CHANGES, MANAGER)
    assert (body["outcome"], body["payload"]["items"], body["payload"]["next_cursor"],
            body["payload"]["complete"]) == ("ok", [], None, True)
    for path in (CHANGES, f"{CHANGES}/{(await nora.items(CHANGES))[0]['id']}"):
        body = await nora.read(path, "viewer")
        assert (body["outcome"], body["payload"]) == ("nothing_found", None)


@pytest.mark.parametrize("lost", [Action.MANAGE_CREDENTIALS, Action.MANAGE_SETTINGS])
async def test_who_loses_one_of_the_two_while_it_is_read_is_told_nothing(nora, lost) -> None:
    nora.answers[VALUE] = Tried("works")
    await nora.done(await nora.give("tavily", VALUE))
    await _price(nora, "m")

    async def _denied() -> None:
        await nora.world.add(replace(
            _allow(EVERYTHING, lost, INSTANCE), effect=Effect.DENY))

    nora.meanwhile = _denied
    body = await nora.read(CHANGES)
    assert (body["outcome"], body["payload"]) == ("unavailable", None)
    assert [one["change"] for one in await nora.items(CHANGES)] == [
        "price" if lost is Action.MANAGE_CREDENTIALS else "credential_given"]


async def test_what_was_refused_at_once_is_not_told(nora: Nora) -> None:
    await nora.post("pause_connection", "tavily", id_=str(uuid4()), revision="none")
    await nora.post("set_price", "m", price=RATES, applies="every_call", revision="0" * 32)
    assert await nora.items(CHANGES) == []
