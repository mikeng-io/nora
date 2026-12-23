"""Contract suite for `SessionAuthority`: the shared fake and real Kratos v26.2.0 must agree."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import aiohttp
import pytest

from nora.domain.authentication import PersonSession, SessionProof, StrongProofs
from nora.domain.managed import OutcomeStatus
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.people import KratosSessionAuthority, SessionAuthority
from nora.testing.session_authority import FakeSessionAuthority
from tests.infra.signed_gateway import reached
from tests.integration.managed_ory import kratos_service
from tests.integration.test_person_caller_ory import (
    _code_person,
    _create_identity_with_password,
    _enroll_totp,
    _mint_session,
    _sign_in_by_code,
    _write_test_kratos_config,
)


@dataclass
class _World:
    authority: SessionAuthority
    unreachable: SessionAuthority
    admit: Callable[[str], Awaitable[None]]
    sign_in: Callable[[str], Awaitable[tuple[str, str]]]
    end: Callable[[str], Awaitable[None]]
    suspend: Callable[[str], Awaitable[None]]
    set_up_second_factor: Callable[[str, str], Awaitable[None]]


@pytest.fixture(scope="module")
def kratos_urls(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, str]]:
    config = tmp_path_factory.mktemp("kratos-cfg")
    _write_test_kratos_config(config)
    with kratos_service(config_dir=config) as kratos:
        yield kratos.public_url, kratos.admin_url


@pytest.fixture(scope="module")
def deploy_kratos_urls() -> Iterator[tuple[str, str]]:
    with kratos_service() as kratos:  # deploy/ory/kratos as committed
        yield kratos.public_url, kratos.admin_url


def _fake_world() -> _World:
    fake, down = FakeSessionAuthority(), FakeSessionAuthority()
    down.down = True

    async def admit(person: str) -> None:
        fake.admitted.add(person)

    async def sign_in(person: str) -> tuple[str, str]:
        token, session_id = f"token-{uuid.uuid4().hex}", f"session-{uuid.uuid4().hex}"
        now = datetime.now(UTC)
        fake.mint(token, PersonSession(
            session_id, person, now, now + timedelta(hours=1), ("password",),
            proofs=(SessionProof(now, second_factor=False),)))
        return token, session_id

    async def end(session_id: str) -> None:
        fake.end(session_id)

    async def suspend(person: str) -> None:
        fake.suspended.add(person)

    async def set_up_second_factor(person: str, token: str) -> None:
        fake.strong[person] = frozenset({"second_factor"})
        session = fake.by_token[token]
        fake.mint(token, replace(session, proofs=(
            *session.proofs, SessionProof(datetime.now(UTC), second_factor=True))))

    return _World(fake, down, admit, sign_in, end, suspend, set_up_second_factor)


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
            await _create_identity_with_password(
                http, admin_url=admin_url, external_id=person, username=person)

        async def sign_in(person: str) -> tuple[str, str]:
            return await _mint_session(http, public_url=public_url, username=person)

        async def end(session_id: str) -> None:
            async with http.delete(f"{admin_url}/admin/sessions/{session_id}") as response:
                assert response.status == 204

        async def suspend(person: str) -> None:
            _, identity = await admin.get_by_external_id(person)
            assert identity is not None
            changed = await admin.set_state(
                kratos_identity_id=identity.kratos_identity_id, active=False)
            assert changed.status is OutcomeStatus.COMPLETE

        async def set_up_second_factor(_person: str, token: str) -> None:
            await _enroll_totp(http, public_url=public_url, token=token)

        yield _World(
            KratosSessionAuthority(public=public, admin=admin),
            KratosSessionAuthority(
                public=KratosPublicClient(http, nowhere), admin=KratosClient(http, nowhere)),
            admit, sign_in, end, suspend, set_up_second_factor,
        )


def _person() -> str:
    return f"person_{uuid.uuid4().hex}"


async def test_a_token_names_its_holder_and_the_list_holds_only_theirs(world: _World) -> None:
    ada, ben = _person(), _person()
    await world.admit(ada)
    await world.admit(ben)
    token, first = await world.sign_in(ada)
    _, second = await world.sign_in(ada)
    await world.sign_in(ben)

    outcome, session = await world.authority.whoami(token)
    assert outcome.status is OutcomeStatus.COMPLETE and session is not None
    assert (session.session_id, session.external_id, session.active) == (first, ada, True)
    assert session.methods == ("password",) and session.expires_at > session.authenticated_at

    outcome, held = await world.authority.list_sessions(external_id=ada)
    assert outcome.status is OutcomeStatus.COMPLETE and held is not None
    assert {s.session_id for s in held} == {first, second}
    assert {s.external_id for s in held} == {ada}


async def test_an_ended_session_is_refused_and_no_longer_listed(world: _World) -> None:
    ada = _person()
    await world.admit(ada)
    token, ended = await world.sign_in(ada)
    _, kept = await world.sign_in(ada)
    await world.end(ended)

    for refused in (token, "a-token-nobody-was-given"):
        outcome, session = await world.authority.whoami(refused)
        assert outcome.status is OutcomeStatus.DENIED and session is None
    _, held = await world.authority.list_sessions(external_id=ada)
    assert held is not None and [s.session_id for s in held] == [kept]


async def test_ending_a_session_by_id_ends_only_it_and_ending_it_again_is_done(
    world: _World,
) -> None:
    ada = _person()
    await world.admit(ada)
    token, ended = await world.sign_in(ada)
    kept_token, kept = await world.sign_in(ada)

    for _ in range(2):  # the second end finds it already ended
        outcome = await world.authority.end_session(external_id=ada, session_id=ended)
        assert outcome.status is OutcomeStatus.COMPLETE
    unknown = await world.authority.end_session(external_id=ada, session_id=str(uuid.uuid4()))
    assert unknown.status is OutcomeStatus.COMPLETE

    assert (await world.authority.whoami(token))[0].status is OutcomeStatus.DENIED
    assert (await world.authority.whoami(kept_token))[0].status is OutcomeStatus.COMPLETE
    _, held = await world.authority.list_sessions(external_id=ada)
    assert held is not None and [s.session_id for s in held] == [kept]


async def test_no_sessions_is_empty_and_no_identity_is_absent(world: _World) -> None:
    ada = _person()
    await world.admit(ada)
    outcome, held = await world.authority.list_sessions(external_id=ada)
    assert outcome.status is OutcomeStatus.COMPLETE and held == ()
    outcome, held = await world.authority.list_sessions(external_id=_person())
    assert outcome.status is OutcomeStatus.DENIED and held is None
    outcome, second = await world.authority.strong_proofs(external_id=_person())
    assert outcome.status is OutcomeStatus.DENIED and second is None


async def test_a_suspended_holder_is_refused(world: _World) -> None:
    ada = _person()
    await world.admit(ada)
    token, _ = await world.sign_in(ada)
    assert (await world.authority.whoami(token))[0].status is OutcomeStatus.COMPLETE
    await world.suspend(ada)
    outcome, session = await world.authority.whoami(token)
    assert outcome.status is OutcomeStatus.DENIED and session is None
    _, second = await world.authority.strong_proofs(external_id=ada)
    assert second == StrongProofs(frozenset(), active=False)


async def test_an_authority_out_of_reach_is_unavailable_never_a_refusal(world: _World) -> None:
    outcome, session = await world.unreachable.whoami("any-token")
    assert outcome.status is OutcomeStatus.UNAVAILABLE and session is None
    outcome, held = await world.unreachable.list_sessions(external_id=_person())
    assert outcome.status is OutcomeStatus.UNAVAILABLE and held is None
    ended = await world.unreachable.end_session(external_id=_person(), session_id="any-session")
    assert ended.status is OutcomeStatus.UNAVAILABLE
    outcome, second = await world.unreachable.strong_proofs(external_id=_person())
    assert outcome.status is OutcomeStatus.UNAVAILABLE and second is None


async def test_a_session_dates_each_proof_and_a_second_factor_shows_once_set_up(
    world: _World,
) -> None:
    ada = _person()
    await world.admit(ada)
    token, _ = await world.sign_in(ada)
    outcome, second = await world.authority.strong_proofs(external_id=ada)
    assert outcome.status is OutcomeStatus.COMPLETE and second == StrongProofs(frozenset(), True)
    _, session = await world.authority.whoami(token)
    assert session is not None and [p.second_factor for p in session.proofs] == [False]
    assert abs(datetime.now(UTC) - session.proofs[0].completed_at) < timedelta(minutes=1)

    await world.set_up_second_factor(ada, token)
    outcome, second = await world.authority.strong_proofs(external_id=ada)
    assert outcome.status is OutcomeStatus.COMPLETE and (
        second == StrongProofs(frozenset({"second_factor"}), True))
    _, held = await world.authority.list_sessions(external_id=ada)
    assert held is not None and [p.second_factor for p in held[0].proofs] == [False, True]


async def test_a_person_signed_in_by_code_on_the_deploy_config_has_no_second_factor(
    deploy_kratos_urls: tuple[str, str],
) -> None:
    # Kratos leaves `credentials` out for an identity that has none, as Nora creates them.
    public_url, admin_url = deploy_kratos_urls
    ada = _person()
    async with aiohttp.ClientSession() as http:
        await _code_person(http, admin_url=admin_url, external_id=ada)
        token, _ = await _sign_in_by_code(
            http, public_url=public_url, admin_url=admin_url, external_id=ada)
        authority = KratosSessionAuthority(
            public=KratosPublicClient(http, public_url), admin=KratosClient(http, admin_url))
        outcome, second = await authority.strong_proofs(external_id=ada)
        assert outcome.status is OutcomeStatus.COMPLETE and (
            second == StrongProofs(frozenset(), True))
        _, session = await authority.whoami(token)
        assert session is not None and [p.second_factor for p in session.proofs] == [False]
