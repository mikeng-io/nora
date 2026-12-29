"""Integration: fresh proof on the real public door against the real pinned Kratos v26.2.0.

A stale session is refused before an act needing fresh proof and let through once it proves
itself again, on the deploy config as on the test one; a person with a second factor must use
it, signing in again is not enough; ending one's own session needs no fresh proof at all.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

import aiohttp
import pytest

from nora.app.api import build_public_door, public_routes
from nora.domain.api import Caller, CallerKind, FreshProofStep
from nora.domain.authentication import SessionProof
from nora.infra.ory import KratosClient, KratosPublicClient
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import FreshProof, KratosSessionAuthority, management_operations_route
from nora.testing.managed import FakeBindingStore
from nora.testing.statement_record import FakeStatementRecord
from nora.web.v1 import OperationRoute
from tests.integration.managed_ory import kratos_service
from tests.integration.test_person_caller_ory import (
    _TEST_PASSWORD,
    _code_person,
    _create_identity_with_password,
    _enroll_totp,
    _mint_session,
    _reauthenticate,
    _register_binding,
    _sign_in_by_code,
    _totp_code,
    _write_test_kratos_config,
)
from tests.web.test_fresh_proof_v1 import probe_route

pytestmark = pytest.mark.integration

WINDOW = timedelta(hours=1)
OPERATIONS = "/v1/management/operations"


@pytest.fixture(scope="module")
def kratos_urls(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[str, str]]:
    config = tmp_path_factory.mktemp("kratos-cfg")
    _write_test_kratos_config(config)
    with kratos_service(config_dir=config) as kratos:
        yield kratos.public_url, kratos.admin_url


@pytest.fixture(scope="module")
def deploy_kratos_urls() -> Iterator[tuple[str, str]]:
    with kratos_service() as kratos:  # deploy/ory/kratos as committed: sign-in codes only
        yield kratos.public_url, kratos.admin_url


@dataclass
class _World:
    http: aiohttp.ClientSession
    public_url: str
    admin_url: str
    bindings: FakeBindingStore
    authority: KratosSessionAuthority

    async def person(self) -> tuple[str, str, str]:
        """A signed-in person: their name, session token and session id."""
        name = f"person_{uuid.uuid4().hex[:12]}"
        kratos_id = await _create_identity_with_password(
            self.http, admin_url=self.admin_url, external_id=name, username=name)
        await _register_binding(
            self.bindings, person_id=name, kratos_identity_id=kratos_id, account_val=name)
        token, session_id = await _mint_session(self.http, public_url=self.public_url,
                                                username=name)
        return name, token, session_id

    async def code_person(self) -> tuple[str, str]:
        """A person as Nora makes one on the deploy config, signed in by code: name, token."""
        name = f"person_{uuid.uuid4().hex[:12]}"
        kratos_id = await _code_person(self.http, admin_url=self.admin_url, external_id=name)
        await _register_binding(
            self.bindings, person_id=name, kratos_identity_id=kratos_id, account_val=name)
        token, _ = await self.sign_in_by_code(name)
        return name, token

    async def sign_in_by_code(self, name: str) -> tuple[str, str]:
        return await _sign_in_by_code(
            self.http, public_url=self.public_url, admin_url=self.admin_url, external_id=name)

    async def proofs_grow_old(self, name: str) -> None:
        """What this person has proved so far was proved before the window, and nothing later."""
        listed = self.authority.list_sessions
        _, held = await listed(external_id=name)
        old = {proof.completed_at for session in held or () for proof in session.proofs}
        assert old

        def aged(proof: SessionProof) -> SessionProof:
            at = proof.completed_at
            return replace(proof, completed_at=at - WINDOW) if at in old else proof

        async def list_sessions(**asked: Any) -> Any:
            outcome, live = await listed(**asked)
            return outcome, live and tuple(
                replace(session, proofs=tuple(map(aged, session.proofs))) for session in live)

        self.authority.list_sessions = list_sessions  # type: ignore[method-assign]

    async def reauthenticate(self, token: str, body: dict[str, Any], *, aal2: bool = False
                             ) -> None:
        await _reauthenticate(self.http, public_url=self.public_url, token=token, body=body,
                              aal2=aal2)


async def _world(urls: tuple[str, str]) -> AsyncIterator[_World]:
    public_url, admin_url = urls
    async with aiohttp.ClientSession() as http:
        authority = KratosSessionAuthority(
            public=KratosPublicClient(http, public_url), admin=KratosClient(http, admin_url))
        yield _World(http, public_url, admin_url, FakeBindingStore(), authority)


@pytest.fixture
async def world(kratos_urls: tuple[str, str]) -> AsyncIterator[_World]:
    async for made in _world(kratos_urls):
        yield made


@pytest.fixture
async def deploy_world(deploy_kratos_urls: tuple[str, str]) -> AsyncIterator[_World]:
    async for made in _world(deploy_kratos_urls):
        yield made


async def _served(world: _World, operation: OperationRoute) -> tuple[str, Any]:
    door = build_public_door(
        routes=public_routes(bindings=world.bindings, sessions=world.authority),
        operations=(operation,), metrics=Metrics(), bindings=world.bindings,
        sessions=world.authority,
    )
    runner = await serve(door, 0, host="127.0.0.1")
    return f"http://127.0.0.1:{runner.addresses[0][1]}", runner


async def _probe(world: _World, base: str, token: str) -> tuple[int, dict[str, Any]]:
    async with world.http.post(
        f"{base}{OPERATIONS}", json={"id": str(uuid.uuid4()), "kind": "probe"},
        headers={"Authorization": f"Bearer {token}"},
    ) as resp:
        return resp.status, await resp.json()


def _fresh_proof(world: _World) -> FreshProof:
    return FreshProof(bindings=world.bindings, sessions=world.authority,
                      statements=FakeStatementRecord(), window=WINDOW)


async def test_a_stale_session_is_refused_and_let_through_after_signing_in_again(
    world: _World,
) -> None:
    name, token, _ = await world.person()
    applied: list[str] = []
    base, runner = await _served(world, probe_route(_fresh_proof(world).missing_step, applied))
    try:
        assert (await _probe(world, base, token))[0] == 200  # signed in moments ago
        await world.proofs_grow_old(name)
        assert await _probe(world, base, token) == (
            403, {"error": "fresh_proof_required", "step": "sign_in", "steps": ["code"]})
        assert applied == ["probe"]

        await world.reauthenticate(token, {
            "method": "password", "identifier": name, "password": _TEST_PASSWORD})
        assert (await _probe(world, base, token))[0] == 200
        assert applied == ["probe", "probe"]
    finally:
        await runner.cleanup()


async def test_on_the_deploy_config_a_stale_code_session_is_refused_until_a_fresh_sign_in(
    deploy_world: _World,
) -> None:
    world = deploy_world
    name, stale_token = await world.code_person()
    applied: list[str] = []
    base, runner = await _served(world, probe_route(_fresh_proof(world).missing_step, applied))
    try:
        await world.proofs_grow_old(name)
        assert await _probe(world, base, stale_token) == (
            403, {"error": "fresh_proof_required", "step": "sign_in", "steps": ["code"]})
        fresh_token, _ = await world.sign_in_by_code(name)
        assert (await _probe(world, base, fresh_token))[0] == 200
        assert applied == ["probe"]
    finally:
        await runner.cleanup()


async def test_a_person_with_a_second_factor_must_use_it_signing_in_again_is_not_enough(
    world: _World,
) -> None:
    name, token, _ = await world.person()
    secret = await _enroll_totp(world.http, public_url=world.public_url, token=token)
    applied: list[str] = []
    base, runner = await _served(world, probe_route(_fresh_proof(world).missing_step, applied))
    try:
        await world.proofs_grow_old(name)
        refused = (403, {"error": "fresh_proof_required", "step": "second_factor",
                         "steps": ["second_factor"]})
        assert await _probe(world, base, token) == refused

        # The password again: Kratos dates the session afresh, but the second factor is old.
        await world.reauthenticate(token, {
            "method": "password", "identifier": name, "password": _TEST_PASSWORD})
        assert await _probe(world, base, token) == refused
        assert applied == []

        # The next 30-second step's code: never the one used to set the factor up.
        await world.reauthenticate(token, {
            "method": "totp", "totp_code": _totp_code(secret, time.time() + 30)}, aal2=True)
        assert (await _probe(world, base, token))[0] == 200
        assert applied == ["probe"]
    finally:
        await runner.cleanup()


async def test_ending_ones_own_sessions_needs_no_fresh_proof(world: _World) -> None:
    name, token, asking = await world.person()
    _, other = await _mint_session(world.http, public_url=world.public_url, username=name)
    route = management_operations_route(
        bindings=world.bindings, sessions=world.authority,
        statements=FakeStatementRecord(), fresh_proof_window=WINDOW)
    base, runner = await _served(world, route)
    try:
        await world.proofs_grow_old(name)
        stale = Caller(CallerKind.PERSON, person_id=name, session_id=asking)
        missing = await _fresh_proof(world).missing_step(stale)
        assert missing is not None and missing.step is FreshProofStep.SIGN_IN

        for session_id in (other, asking):  # another of theirs, then the one in use
            async with world.http.post(
                f"{base}{OPERATIONS}",
                json={"id": str(uuid.uuid4()), "kind": "end_session", "subject": session_id},
                headers={"Authorization": f"Bearer {token}"},
            ) as resp:
                assert resp.status == 200
                assert (await resp.json())["outcome"] == "complete"
        _, held = await world.authority.list_sessions(external_id=name)
        assert held == ()
    finally:
        await runner.cleanup()
