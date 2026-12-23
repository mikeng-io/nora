"""One Kratos-backed public door, the people admitted to it and their browsers, for the tests of
their own passkeys and second factor."""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import aiohttp

from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.access_contract import (
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
)
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.authentication import SessionBinding
from nora.domain.changes import Change
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import Actor, ActorKind, Operation, Target, TargetKind, Unlink
from nora.infra.ory import KratosClient, KratosProofClient, KratosPublicClient
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import (
    AccountSessions,
    CodeSignIn,
    KratosSessionAuthority,
    KratosSessionOpener,
    ManagedServices,
    wire,
)
from nora.people.adapters.kratos_proofs import KratosProofAuthority
from nora.people.adapters.kratos_registry import KratosIdentityRegistry
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeLinkRequests, FakeTopologySource
from nora.testing.sign_in_codes import FakeSignInCodes
from nora.testing.statement_record import FakeStatementRecord
from tests.integration.passkey_device import PasskeyDevice
from tests.integration.test_person_caller_ory import _totp_code

ORIGIN = "http://localhost:4455"  # the portal that deploy/ory/kratos/kratos.dev.yaml names
OPERATIONS = "/v1/management/operations"
NOWHERE = "http://127.0.0.1:9"
UNIT = ResourceAddress(ResourceKind.UNIT, "family")

Answer = tuple[int, dict[str, Any]]


def needs(*steps: str) -> dict[str, Any]:
    return {"error": "fresh_proof_required", "step": "second_factor", "steps": list(steps)}


@dataclass
class Browser:
    """One browser at the portal: its cookie, and the origin it says it is on."""

    http: aiohttp.ClientSession
    base: str
    token: str | None = field(default=None, repr=False)
    origin: str = ORIGIN

    async def ask(self, method: str, path: str, body: Any = None) -> Answer:
        headers = {"Origin": self.origin}
        if self.token is not None:
            headers["Cookie"] = f"{SESSION_COOKIE_NAME}={self.token}"
        async with self.http.request(
            method, f"{self.base}{path}", json=body, headers=headers,
        ) as resp:
            if SESSION_COOKIE_NAME in resp.cookies:
                self.token = resp.cookies[SESSION_COOKIE_NAME].value
            return resp.status, await resp.json()

    async def step(self, step: str, **body: Any) -> Answer:
        return await self.ask("POST", f"/v1/sign-in/{step}", body)

    async def do(self, kind: str, **body: Any) -> Answer:
        return await self.ask(
            "POST", OPERATIONS, {"id": str(uuid.uuid4()), "kind": kind, **body})

    async def proofs(self) -> list[dict[str, Any]]:
        status, body = await self.ask("GET", "/v1/management/proofs")
        assert (status, body["outcome"]) == (200, "ok"), body
        items: list[dict[str, Any]] = body["payload"]["items"]
        return items


@dataclass
class World:
    http: aiohttp.ClientSession
    base: str
    admin: KratosClient
    opener: KratosSessionOpener
    authority: KratosSessionAuthority
    bindings: FakeBindingStore
    statements: FakeStatementRecord
    told: list[Change]
    services: ManagedServices
    codes: FakeSignInCodes

    async def person(self) -> tuple[str, Browser]:
        """Somebody Nora knows, signed in by code a moment ago, and their browser."""
        name = f"person_{uuid.uuid4().hex[:12]}"
        _, identity = await self.admin.create_identity(
            external_id=name, traits={"display_name": name, "social": True})
        assert identity is not None
        await self.bindings.register(
            person=ManagedPerson(name, PersonLifecycle.ACTIVE,
                                 kratos_identity_id=identity.kratos_identity_id),
            account=self._account(name, name))
        return name, await self.by_code(name)

    async def through(self, name: str, account: str = "") -> Browser:
        """The person's browser, signed in at the door with a code sent to one of their accounts."""
        wanted = Identifier("signal", "uuid", account or name)
        held = await self.bindings.record_for(account=wanted)
        assert held is not None
        person = await self.bindings.person(held.person_id)
        assert person is not None
        asked = str(uuid.uuid4())
        self.codes.seed(asked, "123456", wanted, SessionBinding(
            person.person_id, str(person.revision), held.account_id, str(held.revision)))
        browser = self.stranger()
        status, _ = await browser.step("session", challenge_id=asked, code="123456")
        assert status == 200
        return browser

    async def second_account(self, name: str, which: str = "second") -> str:
        """Another chat account of the person's own."""
        person = await self.bindings.person(name)
        assert person is not None
        account = f"{which}-{name}"
        await self.bindings.register(person=person, account=self._account(name, account))
        return account

    def _account(self, name: str, account: str) -> ManagedAccount:
        return ManagedAccount(
            account_id=f"acct-{account}", person_id=name, platform="signal",
            identifiers=frozenset({Identifier("signal", "uuid", account)}),
            state=AccountState.BOUND)

    async def unlink(self, name: str, account: str = "") -> Outcome:
        held = Identifier("signal", "uuid", account or name)
        record, person = await self.bindings.record_for(account=held), await self.bindings.person(
            name)
        assert record is not None and person is not None
        return await self.services.registration.apply(Operation(
            operation_id=uuid.uuid4().hex, kind="unlink_account",
            actor=Actor(ActorKind.HOLDER, person_id=name, account=held, proof_issuer="signal-cli"),
            target=Target(TargetKind.ACCOUNT, account=held), payload=Unlink(name),
            observed_revisions={"identity": str(person.revision), "authority": "0",
                                "ownership": str(record.revision)}))

    async def lifecycle(self, name: str, *, active: bool) -> None:
        await self.bindings.set_lifecycle(person_id=name, lifecycle=(
            PersonLifecycle.ACTIVE if active else PersonLifecycle.SUSPENDED))
        done = await self.services.registry.set_state(external_id=name, active=active)
        assert done.status is OutcomeStatus.COMPLETE

    async def by_code(self, name: str) -> Browser:
        _, opened = await self.opener.open_session(external_id=name)
        assert opened is not None
        return Browser(self.http, self.base, opened.token)

    def stranger(self, **changed: Any) -> Browser:
        return Browser(self.http, self.base, **changed)

    async def sessions(self, name: str) -> int:
        _, held = await self.authority.list_sessions(external_id=name)
        assert held is not None
        return len(held)

    async def allow(self, name: str, action: Action = Action.MANAGE_MEMBERS) -> None:
        await self.statements.change(operation_id=uuid.uuid4().hex, add=[Statement(
            Identity(name), action, UNIT, Effect.ALLOW, authored())])


async def served(
    public_url: str, admin_url: str, *, proofs_at: tuple[str, str] | None = None,
) -> AsyncIterator[World]:
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as http:
        public, admin = KratosPublicClient(http, public_url), KratosClient(http, admin_url)
        authority = KratosSessionAuthority(public=public, admin=admin)
        opener = KratosSessionOpener(public=public, admin=admin)
        bindings, statements = FakeBindingStore(), FakeStatementRecord()
        told: list[Change] = []
        at = proofs_at or (public_url, admin_url)
        cfg = SimpleNamespace(
            identity=SimpleNamespace(managed=SimpleNamespace(
                fresh_proof_seconds=300, sign_in_providers=())),
            api=SimpleNamespace(public=SimpleNamespace(portal_origin=ORIGIN)),
            platforms=(("signal", SimpleNamespace(enabled=True)),
                       ("whatsapp", SimpleNamespace(enabled=False)),
                       ("discord", SimpleNamespace(enabled=True))),
        )
        registry, codes = KratosIdentityRegistry(admin), FakeSignInCodes()
        services = ManagedServices(
            bindings, statements, FakeGrantStore(), FakeTopologySource(), registry,
            FakeLinkRequests(), proofs=KratosProofAuthority(
                KratosProofClient(http, *at), sessions=authority, opener=opener))
        proofs = wire.own_proofs(services, cfg=cfg, sessions=authority, codes=True)

        async def _tell(change: Change) -> None:
            told.append(change)

        proofs._tell = _tell
        door = build_public_door(
            routes=public_routes(bindings=bindings, sessions=authority, proofs=proofs),
            operations=public_operations(bindings=bindings, sessions=authority, proofs=proofs,
                                         statements=statements, fresh_proof_seconds=300),
            metrics=Metrics(), bindings=bindings, sessions=authority, proofs=proofs,
            portal_origin=ORIGIN, sign_in=CodeSignIn(
                codes=codes, opener=opener, account_sessions=AccountSessions(bindings, registry)),
        )
        runner = await serve(door, 0, host="127.0.0.1")
        try:
            yield World(http, f"http://127.0.0.1:{runner.addresses[0][1]}", admin, opener,
                         authority, bindings, statements, told, services, codes)
        finally:
            await runner.cleanup()


async def add_passkey(browser: Browser, **named: Any) -> PasskeyDevice:
    status, opened = await browser.step("new-proof", kind="passkey")
    assert status == 200, opened
    device = PasskeyDevice(ORIGIN)
    status, body = await browser.do(
        "add_proof", subject=opened["ceremony"], credential=device.create(opened["options"]),
        **named)
    assert (status, body["outcome"]) == (200, "complete"), body
    return device


async def sign_in_with(browser: Browser, device: PasskeyDevice) -> Answer:
    status, opened = await browser.step("passkey")
    assert status == 200, opened
    return await browser.step("passkey-session", ceremony=opened["ceremony"],
                              credential=device.get(opened["options"]))


async def prove_with(browser: Browser, device: PasskeyDevice) -> Answer:
    _, opened = await browser.step("passkey")
    return await browser.step("proof", kind="passkey", ceremony=opened["ceremony"],
                              credential=device.get(opened["options"]))


async def add_second_factor(browser: Browser, **named: Any) -> str:
    status, opened = await browser.step("new-proof", kind="second_factor")
    assert status == 200 and opened["qr"].startswith("data:image/png;base64,"), status
    secret = str(opened["secret"])
    status, body = await browser.do(
        "add_proof", subject=opened["ceremony"], code=_totp_code(secret, time.time()),
        **named)
    assert (status, body["outcome"]) == (200, "complete"), body
    return secret


def next_code(secret: str) -> str:
    """The app's next code, which Kratos takes already; the one that set the app up has counted."""
    return _totp_code(secret, time.time() + 30)
