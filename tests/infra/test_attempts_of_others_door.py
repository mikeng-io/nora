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
                           {"now": "answered", "account": {"key": "7001", "name": HERS.name}}))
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
