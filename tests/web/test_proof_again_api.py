"""Proving again within the session in use (`docs/design/web/sign-in.md#fresh-proof`): with a
code, for somebody who has set up nothing stronger, on the public door."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.authentication import PersonSession, SessionBinding, SessionProof
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.obs.metrics import Metrics
from nora.people import (
    AccountSessions,
    CodeSignIn,
    FreshProof,
    ManagedServices,
    OwnProofs,
    wire,
)
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.session_opener import FakeSessionOpener
from nora.testing.sign_in_codes import (
    CODE_PLATFORMS,
    FakeSignInCodes,
    every_platform_well,
)
from nora.testing.statement_record import FakeStatementRecord

ORIGIN = "https://portal.example"
OPERATIONS = "/v1/management/operations"
BY_CODE = {"error": "fresh_proof_required", "step": "sign_in", "steps": ["code"]}
REFUSED = (403, {"error": "refused"})


class _World:
    """Ada, signed in long ago in two browsers, and Bea; both have a chat account."""

    def __init__(self) -> None:
        self.bindings, self.registry = FakeBindingStore(), FakeIdentityRegistry()
        self.sessions, self.codes = FakeSessionAuthority(), FakeSignInCodes()
        self.statements = FakeStatementRecord()
        self.client: Any = None

    async def admit(self, name: str) -> None:
        account = Identifier("signal", "uuid", f"sig-{name}")
        await self.registry.ensure_identity(
            external_id=name, traits={"display_name": name, "social": False})
        await self.bindings.register(
            person=ManagedPerson(name, PersonLifecycle.ACTIVE, display_name=name),
            account=ManagedAccount(
                account_id=f"acct-{name}", person_id=name, platform="signal",
                identifiers=frozenset({account}), state=AccountState.BOUND))
        self.codes.seed(f"asked-by-{name}", "123456", account,
                        SessionBinding(name, "0", f"acct-{name}", "0"))
        long_ago = datetime.now(UTC) - timedelta(hours=2)
        for browser in ("one", "two"):
            self.sessions.mint(f"{name}-{browser}", PersonSession(
                f"sess-{name}-{browser}", name, long_ago, long_ago + timedelta(days=1),
                ("code",), proofs=(SessionProof(long_ago, second_factor=False),)))

    async def ask(self, path: str, body: Any, *, browser: str = "ada-one") -> Any:
        resp = await self.client.post(path, json=body, headers={
            "Origin": ORIGIN, "Cookie": f"{SESSION_COOKIE_NAME}={browser}"})
        assert "Set-Cookie" not in resp.headers
        return resp.status, await resp.json()

    async def prove(self, asked_by: str, code: str = "123456") -> Any:
        return await self.ask("/v1/sign-in/proof", {
            "kind": "code", "challenge_id": f"asked-by-{asked_by}", "code": code})

    async def act(self, operation_id: str | None = None, *, browser: str = "ada-one") -> Any:
        status, body = await self.ask(OPERATIONS, {
            "id": operation_id or str(uuid.uuid4()), "kind": "turn_on_social_reading",
        }, browser=browser)
        return (status, body) if status == 403 else (status, body["outcome"])


@pytest.fixture
async def world(aiohttp_client: Any) -> _World:
    made = _World()
    for name in ("ada", "bea"):
        await made.admit(name)
    social = wire.own_choices(ManagedServices(
        made.bindings, made.statements, FakeGrantStore(), FakeTopologySource(),
        made.registry, FakeLinkRequests()))
    nobody_asks = cast("Any", None)  # a code is not Kratos's to check
    made.client = await aiohttp_client(build_public_door(
        routes=public_routes(bindings=made.bindings, sessions=made.sessions, social=social),
        operations=public_operations(bindings=made.bindings, sessions=made.sessions,
                                     social=social, statements=made.statements,
                                     fresh_proof_seconds=300),
        metrics=Metrics(), bindings=made.bindings, sessions=made.sessions,
        sign_in=CodeSignIn(codes=made.codes, opener=FakeSessionOpener(made.sessions),
                           account_sessions=AccountSessions(made.bindings, made.registry),
                           platforms=CODE_PLATFORMS, well=every_platform_well),
        proofs=OwnProofs(
            bindings=made.bindings, proofs=nobody_asks, statements=made.statements,
            sessions=made.sessions,
            fresh_proof=FreshProof(bindings=made.bindings, sessions=made.sessions,
                                   statements=made.statements, window=timedelta(seconds=300)),
            portal_origin=ORIGIN),
        portal_origin=ORIGIN))
    return made


async def test_a_code_renews_this_session_alone_and_the_refused_operation_is_sent_again(
    world: _World,
) -> None:
    sent, sessions = str(uuid.uuid4()), len(world.sessions.by_token)
    assert await world.act(sent) == (403, BY_CODE)
    read = await world.client.get(f"{OPERATIONS}/{sent}", headers={
        "Cookie": f"{SESSION_COOKIE_NAME}=ada-one"})
    assert (await read.json())["outcome"] == "nothing_found"

    status, body = await world.prove("ada")
    assert (status, set(body)) == (200, {"until"})
    left = datetime.fromisoformat(body["until"]) - datetime.now(UTC)
    assert timedelta(minutes=4) < left <= timedelta(minutes=5)
    assert await world.act(sent) == (200, "complete")
    assert await world.act(browser="ada-two") == (403, BY_CODE)
    assert len(world.sessions.by_token) == sessions


async def test_a_wrong_code_a_used_one_and_somebody_elses_read_alike_and_renew_nothing(
    world: _World,
) -> None:
    assert await world.prove("ada", "000000") == REFUSED
    assert await world.prove("bea") == REFUSED
    assert await world.act() == (403, BY_CODE)
    assert (await world.prove("ada"))[0] == 200
    assert await world.prove("ada") == REFUSED


async def test_whoever_set_up_a_strong_proof_is_told_it_and_the_code_is_not_used_up(
    world: _World,
) -> None:
    world.sessions.strong["ada"] = frozenset({"passkey", "second_factor"})
    needs = {"error": "fresh_proof_required", "step": "second_factor",
             "steps": ["passkey", "second_factor"]}
    assert await world.prove("ada") == (403, needs)
    assert await world.act() == (403, needs)
    world.sessions.strong.clear()
    assert (await world.prove("ada"))[0] == 200


async def test_a_code_that_cannot_be_checked_is_unavailable_and_renews_nothing(
    world: _World,
) -> None:
    world.codes.down = True
    assert await world.prove("ada") == (503, {"error": "unavailable"})
    assert await world.act() == (403, BY_CODE)
