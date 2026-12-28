"""Who is told of an attempt to connect something, at the public door over Postgres and the main
process's loop: who asked for it, who may go on with it or leave it, and everybody else."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from nora.app.connection_trials import Tried
from nora.domain.access_contract import MANAGEMENT_ACTIONS, Action, Effect
from nora.domain.resource_registry import INSTANCE
from tests.infra.test_connection_operations_door import (
    EVERYTHING,
    HERS,
    MANAGER,
    OTHER,
    VALUE,
    Nora,
)
from tests.infra.test_connection_operations_door import logins as logins
from tests.infra.test_connection_operations_door import nora as nora
from tests.web.test_management_reach_api import _allow

#: Another two with the rights of the first two.
SECOND, HELPER = "unitadmin", "viewer"


@pytest.fixture(autouse=True)
async def _two_more(nora: Nora) -> None:
    await nora.world.add(
        *(_allow(SECOND, action, INSTANCE)
          for action in MANAGEMENT_ACTIONS - {Action.MANAGE_SETTINGS}),  # which they have
        _allow(HELPER, Action.MANAGE_CREDENTIALS, INSTANCE))


async def read(nora: Nora, id_: str, person: str) -> dict[str, Any] | None:
    body = await nora.read(f"operations/{id_}", person)
    assert body["outcome"] == ("nothing_found" if body["payload"] is None else "ok")
    found: dict[str, Any] | None = body["payload"]
    assert found is not None or "bot" not in json.dumps(body)
    return found


async def tried(nora: Nora, service: str, person: str) -> tuple[bool, str | None]:
    item = await nora.shown(service, person)
    return item["being_tried"], item["trying"]


async def test_a_first_account_is_told_to_who_may_accept_it_and_only_while_it_waits(nora) -> None:
    nora.answers[VALUE] = Tried("works", HERS)
    given = await nora.give("telegram", VALUE)
    for state, account in (("asked", None), ("answered", HERS.name)):
        for person in (EVERYTHING, SECOND):
            found = await read(nora, given["id"], person)
            assert found is not None and (found["state"], found["account"]) == (state, account)
            assert await tried(nora, "telegram", person) == (True, given["id"])
        for person in (MANAGER, HELPER):
            assert await read(nora, given["id"], person) is None
            assert await tried(nora, "telegram", person) == (True, None)
            assert given["id"] not in json.dumps(await nora.shown("telegram", person))
        await nora.main.once()
    accepted = await nora.ask("accept_account", "telegram", person=SECOND, trying=given["id"],
                              account=HERS.name)
    assert await nora.done(accepted, SECOND) == ("complete", None)
    whole = await read(nora, given["id"], EVERYTHING)
    assert whole is not None and (whole["outcome"], whole["account"]) == ("complete", HERS.name)
    for person in (SECOND, MANAGER):
        assert await read(nora, given["id"], person) is None
        assert await tried(nora, "telegram", person) == (False, None)
    assert await read(nora, accepted["id"], EVERYTHING) is None  # nor is that one theirs


@pytest.mark.parametrize("how", ["left", "failed", "lapsed"])
async def test_once_it_ended_without_effect_its_account_is_for_who_asked_alone(nora, how) -> None:
    nora.answers[VALUE] = Tried("works", HERS)
    given = await nora.give("telegram", VALUE)
    await nora.main.once()
    if how == "left":
        await nora.done(await nora.ask("leave_connecting", "telegram", person=SECOND,
                                       trying=given["id"]), SECOND)
    elif how == "failed":
        nora.answers[VALUE] = Tried("turned_away")
        await nora.done(await nora.ask("accept_account", "telegram", person=SECOND,
                                       trying=given["id"], account=HERS.name), SECOND)
    else:  # the main process is away, so nobody ended it yet
        await nora.sql("UPDATE managed_operation SET created_at = now() - interval '11 minutes'")
    own = await read(nora, given["id"], EVERYTHING)
    assert own is not None and own["account"] == HERS.name
    assert own["outcome"] == ("pending" if how == "lapsed" else "rejected")
    assert await tried(nora, "telegram", EVERYTHING) == (
        (True, given["id"]) if how == "lapsed" else (False, None))
    for person in (SECOND, MANAGER, HELPER):
        assert await read(nora, given["id"], person) is None
        assert await tried(nora, "telegram", person) == (how == "lapsed", None)


async def test_a_key_or_an_account_known_before_may_be_left_by_any_who_manage_them(nora) -> None:
    await nora.connect_telegram()
    nora.answers[OTHER] = Tried("works", HERS)
    for service in ("tavily", "telegram"):
        given = await nora.give(service, OTHER, person=MANAGER)
        # As a round of the main process that was cut off leaves it.
        await nora.sql("UPDATE managed_operation SET steps = cast(:steps AS jsonb) "
                       "WHERE operation_id = :id", id=given["id"], steps=json.dumps(
                           {"now": "answered", "account": {"key": HERS.key, "name": HERS.name}}))
        for person, account in ((HELPER, None), (SECOND, HERS.name), (MANAGER, HERS.name)):
            found = await read(nora, given["id"], person)
            assert found is not None and (found["outcome"], found["account"]) == (
                "pending", account)
            assert await tried(nora, service, person) == (True, given["id"])
        left = await nora.ask("leave_connecting", service, person=HELPER, trying=given["id"])
        assert await nora.done(left, HELPER) == ("complete", None)
        for person in (HELPER, SECOND, EVERYTHING):
            assert await read(nora, given["id"], person) is None
        own = await read(nora, given["id"], MANAGER)
        assert own is not None and (own["outcome"], own["reason"]) == ("rejected", "left")


async def test_what_else_somebody_asked_of_a_connection_is_read_by_them_alone(nora) -> None:
    nora.answers[VALUE] = Tried("works")
    await nora.done(await nora.give("tavily", VALUE))
    for kind in ("pause_connection", "disconnect"):
        asked = await nora.ask(kind, "tavily", person=MANAGER)
        for _ in range(2):  # before it was carried out, and after
            assert [await read(nora, asked["id"], person) is None for person in (
                MANAGER, HELPER, SECOND, EVERYTHING)] == [False, True, True, True]
            await nora.main.once()


async def test_who_may_manage_none_reads_not_even_their_own(nora: Nora) -> None:
    nora.answers[VALUE] = Tried("works")
    given = await nora.give("tavily", VALUE, person=MANAGER)
    await nora.world.add(replace(
        _allow(MANAGER, Action.MANAGE_CREDENTIALS, INSTANCE), effect=Effect.DENY))
    assert await read(nora, given["id"], MANAGER) is None


async def test_who_was_joined_into_another_person_keeps_their_own_attempt(nora: Nora) -> None:
    nora.answers[VALUE] = Tried("works", HERS)
    given = await nora.give("telegram", VALUE)
    await nora.main.once()
    await nora.sql("INSERT INTO managed_person (person_id, display_name) "
                   "VALUES (:id, 'Generated')", id=MANAGER)
    await nora.sql("INSERT INTO managed_alias (former_person_id, person_id) "
                   "VALUES (:former, :id)", former=EVERYTHING, id=MANAGER)
    assert await tried(nora, "telegram", MANAGER) == (True, given["id"])
    for outcome in ("pending", "rejected"):
        found = await read(nora, given["id"], MANAGER)
        assert found is not None and (found["outcome"], found["account"]) == (outcome, HERS.name)
        await nora.done(await nora.ask("leave_connecting", "telegram", person=MANAGER,
                                       trying=given["id"]), MANAGER)
    assert await read(nora, given["id"], HELPER) is None


@pytest.mark.parametrize("path", ["connections", "operations"])
@pytest.mark.parametrize("lost", [Action.DELEGATE, Action.MANAGE_CREDENTIALS])
async def test_who_loses_one_action_while_it_is_read_is_told_nothing(nora, path, lost) -> None:
    nora.answers[VALUE] = Tried("works", HERS)
    given = await nora.give("telegram", VALUE)
    await nora.main.once()
    asked = path if path == "connections" else f"{path}/{given['id']}"
    before = json.dumps(await nora.read(asked, SECOND))
    assert given["id"] in before

    async def _denied() -> None:
        await nora.world.add(replace(_allow(SECOND, lost, INSTANCE), effect=Effect.DENY))

    nora.meanwhile = _denied
    body = await nora.read(asked, SECOND)
    assert (body["outcome"], body["payload"]) == ("unavailable", None)
    after = json.dumps(await nora.read(asked, SECOND))
    assert HERS.name not in after and given["id"] not in after


@pytest.mark.parametrize("path", ["connections", "operations"])
async def test_nothing_is_looked_up_for_who_may_not_or_cannot_be_told(
    nora, path, monkeypatch,
) -> None:
    given = await nora.give("tavily", VALUE)
    looked: list[str] = []
    for name in ("attempt_of", "connection_facts"):
        read = getattr(nora.connections.reads, name)

        def _spied(*of: Any, name: str = name, read: Any = read) -> Any:
            looked.append(name)
            return read(*of)

        monkeypatch.setattr(nora.connections.reads, name, _spied)
    asked = path if path == "connections" else f"{path}/{given['id']}"
    assert (await nora.read(asked, "bob"))["outcome"] == "nothing_found"
    monkeypatch.setattr(nora.world.authority, "check_many", _broken)
    assert (await nora.read(asked, EVERYTHING))["outcome"] == "unavailable"
    assert looked == []
    monkeypatch.undo()


async def test_the_account_is_told_only_in_the_state_that_waits_for_a_yes(nora: Nora) -> None:
    given = await nora.give("telegram", VALUE)
    # A writer that would leave it there while the service is asked once more.
    await nora.sql("UPDATE managed_operation SET steps = cast(:steps AS jsonb) "
                   "WHERE operation_id = :id", id=given["id"], steps=json.dumps(
                       {"now": "trying", "account": {"key": HERS.key, "name": HERS.name}}))
    found = await read(nora, given["id"], SECOND)
    assert found is not None and (found["state"], found["account"]) == ("trying", None)


async def _broken(*_: Any) -> Any:
    raise RuntimeError("generated")
