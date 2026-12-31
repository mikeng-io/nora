"""Nora's record alone says who is suspended, while a real Kratos still signs them in and calls
their session valid, and letting them in again brings none of those sessions back."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from uuid import uuid4

import aiohttp
import pytest

from nora.domain.managed import Outcome, OutcomeStatus, PersonLifecycle
from nora.domain.management import (
    Actor,
    ActorKind,
    LifecycleAction,
    Operation,
    Target,
    TargetKind,
)
from nora.people.adapters.kratos_registry import KratosIdentityRegistry
from tests.integration.managed_ory import kratos_service, made_inactive
from tests.integration.own_proofs_world import NOWHERE, Browser, World, served

SESSIONS = ("GET", "/v1/management/sessions")


@pytest.fixture(scope="module")
def kratos_urls() -> Iterator[tuple[str, str]]:
    with kratos_service() as kratos:
        yield kratos.public_url, kratos.admin_url


@pytest.fixture
async def world(kratos_urls: tuple[str, str]) -> AsyncIterator[World]:
    async for made in served(*kratos_urls):
        yield made


async def _asked(world: World, kind: str, name: str) -> Outcome:
    person = await world.bindings.person(name)
    assert person is not None
    return await world.services.registration.apply(Operation(
        uuid4().hex, kind, Actor(ActorKind.INSTALLATION, person_id="installer"),
        Target(TargetKind.PERSON, person_id=name), LifecycleAction(reason="moderation"),
        {"identity": str(person.revision), "authority": "0"}))


async def _valid_at_kratos(world: World, browser: Browser) -> bool:
    outcome, _ = await world.authority.whoami(browser.token)
    assert outcome.status is not OutcomeStatus.UNAVAILABLE
    return outcome.status is OutcomeStatus.COMPLETE


async def test_a_suspension_ends_an_open_session_at_its_next_question_and_for_good(
    world: World,
) -> None:
    name, browser = await world.person()
    assert (await browser.ask(*SESSIONS))[0] == 200
    reached = world.services.registration._registry
    away = KratosIdentityRegistry(replace(world.admin, admin_url=NOWHERE))
    world.services.registration._registry = away

    assert (await _asked(world, "suspend_identity", name)).status is OutcomeStatus.COMPLETE
    assert await _valid_at_kratos(world, browser)  # it is not Kratos that refuses
    assert await browser.ask(*SESSIONS) == (401, {"error": "unauthorized"})

    # Their old session would be valid again, so nobody is let in before it is ended.
    assert (await _asked(world, "reinstate_identity", name)).status is OutcomeStatus.UNAVAILABLE
    assert await world.bindings.person_lifecycle(name) is PersonLifecycle.SUSPENDED
    world.services.registration._registry = reached
    assert (await _asked(world, "reinstate_identity", name)).status is OutcomeStatus.COMPLETE
    assert not await _valid_at_kratos(world, browser)
    assert (await browser.ask(*SESSIONS))[0] == 401
    assert (await (await world.through(name)).ask(*SESSIONS))[0] == 200


async def test_no_sign_in_opens_anything_for_somebody_suspended(world: World) -> None:
    name, _ = await world.person()
    await world.lifecycle(name, active=False)
    asked = await world.code_for(name)
    before = await world.sessions(name)
    refused = (401, {"error": "unauthorized"})
    assert await world.stranger().step("session", challenge_id=asked, code="123456") == refused
    assert await world.sessions(name) == before


async def test_who_was_linked_into_another_identity_is_nobody_with_the_session_they_had(
    world: World,
) -> None:
    former, before = await world.person()
    name, browser = await world.person()
    await world.bindings.consolidate(survivor=name, former=former)
    assert await _valid_at_kratos(world, before)
    assert await before.ask(*SESSIONS) == (401, {"error": "unauthorized"})
    assert (await browser.ask(*SESSIONS))[0] == 200


async def test_whoever_an_earlier_release_made_inactive_signs_in_once_let_in_again(
    world: World,
) -> None:
    name, browser = await world.person()
    async with aiohttp.ClientSession() as http:
        await made_inactive(http, world.admin.admin_url, name)
    await world.lifecycle(name, active=False)
    assert not await _valid_at_kratos(world, browser)

    for _ in range(2):
        assert (await _asked(world, "reinstate_identity", name)).status is OutcomeStatus.COMPLETE
        _, held = await world.admin.get_by_external_id(name)
        assert held is not None and held.state == "active"
    assert not await _valid_at_kratos(world, browser)  # their session from before stays ended
    assert (await (await world.through(name)).ask(*SESSIONS))[0] == 200
