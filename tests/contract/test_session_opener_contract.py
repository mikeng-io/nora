"""Contract suite for `SessionOpener`: the shared fake and real Kratos v26.2.0 must agree."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass

import aiohttp
import pytest

from nora.domain.managed import OutcomeStatus
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.people import (
    KratosSessionAuthority,
    KratosSessionOpener,
    SessionAuthority,
    SessionOpener,
)
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.session_opener import FakeSessionOpener
from tests.infra.signed_gateway import reached
from tests.integration.managed_ory import kratos_service


@dataclass
class _World:
    opener: SessionOpener
    authority: SessionAuthority
    unreachable: SessionOpener
    admit: Callable[[str], Awaitable[None]]
    suspend: Callable[[str], Awaitable[None]]


@pytest.fixture(scope="module")
def kratos_urls() -> Iterator[tuple[str, str]]:
    with kratos_service() as kratos:
        yield kratos.public_url, kratos.admin_url


def _fake_world() -> _World:
    authority = FakeSessionAuthority()
    opener = FakeSessionOpener(authority)
    down = FakeSessionOpener()
    down.down = True

    async def admit(person: str) -> None:
        authority.admitted.add(person)

    async def suspend(person: str) -> None:
        authority.suspended.add(person)

    return _World(opener, authority, down, admit, suspend)


@pytest.fixture(params=["fake", "kratos", "kratos behind a gateway"])
async def world(request: pytest.FixtureRequest) -> AsyncIterator[_World]:
    if request.param == "fake":
        yield _fake_world()
        return
    public_url, admin_url = request.getfixturevalue("kratos_urls")
    async with aiohttp.ClientSession() as http, reached(
            request, http, public_url=public_url, admin_url=admin_url) as (public, admin):
        nowhere = "http://127.0.0.1:1"

        async def admit(person: str) -> None:
            outcome, identity = await admin.create_identity(
                external_id=person, traits={"display_name": person},
            )
            assert outcome.status is OutcomeStatus.COMPLETE and identity is not None

        async def suspend(person: str) -> None:
            _, identity = await admin.get_by_external_id(person)
            assert identity is not None
            changed = await admin.set_state(
                kratos_identity_id=identity.kratos_identity_id, active=False,
            )
            assert changed.status is OutcomeStatus.COMPLETE

        yield _World(
            KratosSessionOpener(public=public, admin=admin),
            KratosSessionAuthority(public=public, admin=admin),
            KratosSessionOpener(
                public=KratosPublicClient(http, nowhere),
                admin=KratosClient(http, nowhere),
            ),
            admit,
            suspend,
        )


def _person() -> str:
    return f"person_{uuid.uuid4().hex}"


async def test_open_session_returns_token_and_live_session_without_ending_earlier_ones(
    world: _World,
) -> None:
    ada = _person()
    await world.admit(ada)

    out1, first = await world.opener.open_session(external_id=ada)
    assert out1.status is OutcomeStatus.COMPLETE and first is not None
    assert first.token and first.token not in repr(first)
    assert first.session.external_id == ada
    assert first.session.active is True
    assert first.session.methods == ("code_recovery",)
    assert first.session.expires_at > first.session.authenticated_at

    out2, second = await world.opener.open_session(external_id=ada)
    assert out2.status is OutcomeStatus.COMPLETE and second is not None
    assert second.session.session_id != first.session.session_id
    assert second.token != first.token

    who1, s1 = await world.authority.whoami(first.token)
    who2, s2 = await world.authority.whoami(second.token)
    assert who1.status is OutcomeStatus.COMPLETE and s1 is not None
    assert who2.status is OutcomeStatus.COMPLETE and s2 is not None
    assert s1.session_id == first.session.session_id
    assert s2.session_id == second.session.session_id


async def test_end_session_invalidates_only_that_token_and_unknown_token_is_denied(
    world: _World,
) -> None:
    ada = _person()
    await world.admit(ada)
    _, first = await world.opener.open_session(external_id=ada)
    _, second = await world.opener.open_session(external_id=ada)
    assert first is not None and second is not None

    ended = await world.opener.end_session(first.token)
    assert ended.status is OutcomeStatus.COMPLETE
    # Ending an already-ended session is harmless; ending an unknown one is denied.
    assert (await world.opener.end_session(first.token)).status is OutcomeStatus.COMPLETE
    assert (
        await world.opener.end_session("a-token-nobody-was-given")
    ).status is OutcomeStatus.DENIED

    who1, s1 = await world.authority.whoami(first.token)
    assert who1.status is OutcomeStatus.DENIED and s1 is None
    who2, s2 = await world.authority.whoami(second.token)
    assert who2.status is OutcomeStatus.COMPLETE and s2 is not None


async def test_absent_and_suspended_people_cannot_open_a_session(world: _World) -> None:
    outcome, opened = await world.opener.open_session(external_id=_person())
    assert outcome.status is OutcomeStatus.DENIED and opened is None

    ada = _person()
    await world.admit(ada)
    await world.suspend(ada)
    outcome, opened = await world.opener.open_session(external_id=ada)
    assert outcome.status is OutcomeStatus.DENIED and opened is None


async def test_an_opener_out_of_reach_is_unavailable_never_a_refusal(world: _World) -> None:
    outcome, opened = await world.unreachable.open_session(external_id=_person())
    assert outcome.status is OutcomeStatus.UNAVAILABLE and opened is None
    ended = await world.unreachable.end_session("any-token")
    assert ended.status is OutcomeStatus.UNAVAILABLE
