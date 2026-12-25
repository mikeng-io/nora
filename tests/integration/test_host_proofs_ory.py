"""Integration: what whoever runs Nora does at the host for a person's passkeys, on the real pinned
Kratos and through the real public door: the first administrator, a lost passkey, a lent phone."""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.app.passkeys_cli import PasskeysCliError, carry_out
from nora.people import HostProofs
from tests.integration.managed_ory import kratos_service
from tests.integration.own_proofs_world import (
    World,
    add_passkey,
    needs,
    served,
    sign_in_with,
)

pytestmark = pytest.mark.integration
AT_HOST = (403, {**needs("host_code"), "reason": "set_up_at_host"})
REFUSED = (403, {"error": "refused"})


@pytest.fixture(scope="module")
def kratos_urls() -> Iterator[tuple[str, str]]:
    with kratos_service() as kratos:
        yield kratos.public_url, kratos.admin_url


@pytest.fixture
async def world(kratos_urls: tuple[str, str]) -> AsyncIterator[World]:
    async for made in served(*kratos_urls):
        yield made


async def _at_host(world: World, command: str, *said: str, now: datetime | None = None) -> Any:
    """What `nora passkeys` answers, run by an operator who is known as well."""
    assert world.services.proofs is not None
    operator, _ = await world.person()
    host = HostProofs(
        bindings=world.bindings, proofs=world.services.proofs, registry=world.services.registry,
        clock=lambda: now or datetime.now(UTC))
    asked = argparse.Namespace(
        passkeys_command=command, person=said[0], proof=said[-1], by=operator)
    return await carry_out(asked, host, world.bindings)


async def _types(browser: Any, code: str) -> tuple[int, dict[str, Any]]:
    answer: tuple[int, dict[str, Any]] = await browser.step("proof", kind="host_code", code=code)
    return answer


async def test_the_first_administrator_adds_a_passkey_with_a_code_from_the_host(
    world: World,
) -> None:
    name, before = await world.person()
    await world.allow(name)
    assert await before.step("new-proof", kind="passkey") == AT_HOST
    code, _ = await _at_host(world, "code", name)
    assert await world.sessions(name) == 0  # whoever was signed in as them is not any more

    browser = await world.by_code(name)
    assert (await _types(browser, f" {code.lower()} "))[0] == 200
    device = await add_passkey(browser)

    assert (await sign_in_with(world.stranger(), device))[0] == 200
    # It counted once, in that session alone, and stands in for no proof they hold now.
    again = await world.by_code(name)
    assert await _types(again, code) == REFUSED
    assert (await again.step("new-proof", kind="passkey"))[1]["steps"] == ["passkey"]


async def test_a_lost_passkey_is_removed_at_the_host_and_only_then_a_code_is_made(
    world: World,
) -> None:
    name, browser = await world.person()
    lost = await add_passkey(browser)
    await world.allow(name)
    with pytest.raises(PasskeysCliError, match="remove it first"):
        await _at_host(world, "code", name)
    (shown,) = await _at_host(world, "show", name)
    await _at_host(world, "remove", name, shown.split()[0])
    assert (await sign_in_with(world.stranger(), lost))[0] == 401
    assert await world.sessions(name) == 0

    code, _ = await _at_host(world, "code", name)
    back = await world.by_code(name)
    assert (await _types(back, code))[0] == 200
    await add_passkey(back)


async def test_after_a_lent_phone_the_strange_one_goes_and_their_own_stays(world: World) -> None:
    name, browser = await world.person()
    own = await add_passkey(browser)
    (theirs,) = await browser.proofs()
    await sign_in_with(browser, own)
    lent = await add_passkey(browser)
    await world.allow(name)
    lines = await _at_host(world, "show", name)
    strange, = (line.split()[0] for line in lines if not line.startswith(theirs["id"]))
    await _at_host(world, "remove", name, strange)
    assert (await sign_in_with(world.stranger(), lent))[0] == 401
    assert (await sign_in_with(world.stranger(), own))[0] == 200
    kinds = [(r.kind, r.snapshot.get("proof")) for r in world.bindings.operations.values()
             if r.snapshot.get("at") == "host"]
    assert kinds == [("host_remove_proof", strange)]


async def test_a_code_is_refused_for_somebody_else_too_late_after_a_newer_one_and_after_tries(
    world: World,
) -> None:
    (name, _), (other, _) = await world.person(), await world.person()
    for person in (name, other):
        await world.allow(person)
    late, _ = await _at_host(world, "code", name, now=datetime.now(UTC) - timedelta(minutes=11))
    assert await _types(await world.by_code(name), late) == REFUSED
    older, _ = await _at_host(world, "code", name)
    code, _ = await _at_host(world, "code", name)
    assert await _types(await world.by_code(name), older) == REFUSED
    assert await _types(await world.by_code(other), code) == REFUSED
    browser = await world.by_code(name)
    for _ in range(3):  # five wrong ones in all
        assert await _types(browser, "AAAAA-AAAAA") == REFUSED
    assert await _types(browser, code) == REFUSED


async def test_two_people_of_one_name_are_told_apart_and_never_guessed(world: World) -> None:
    (one, _), (two, _) = await world.person(), await world.person()
    for person in (one, two):
        world.bindings.people[person] = replace(
            world.bindings.people[person], display_name="Sam")
    with pytest.raises(PasskeysCliError, match="2 people are called"):
        await _at_host(world, "show", "Sam")
    with pytest.raises(PasskeysCliError, match="nobody here"):
        await _at_host(world, "show", "Samuel")
    assert await _at_host(world, "show", one) == ["Sam has set up none"]
