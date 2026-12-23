"""Integration: a person's own passkeys and second factor through the real public door, against
the real pinned Kratos v26.2.0 on the configuration committed in `deploy/ory`.

The device is software and answers WebAuthn as a browser does; everything between it and
Kratos is Nora's own code. One Kratos serves the file; each test admits its own people.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest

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
from nora.domain.changes import Change, own_change
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    Outcome,
    OutcomeStatus,
    PersonLifecycle,
    unavailable,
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
from tests.integration.managed_ory import kratos_service
from tests.integration.passkey_device import PasskeyDevice
from tests.integration.test_person_caller_ory import _totp_code

pytestmark = pytest.mark.integration

ORIGIN = "http://localhost:4455"  # the portal that deploy/ory/kratos/kratos.dev.yaml names
OPERATIONS = "/v1/management/operations"
NOWHERE = "http://127.0.0.1:9"
UNIT = ResourceAddress(ResourceKind.UNIT, "family")

Answer = tuple[int, dict[str, Any]]


def needs(*steps: str) -> dict[str, Any]:
    return {"error": "fresh_proof_required", "step": "second_factor", "steps": list(steps)}


@pytest.fixture(scope="module")
def kratos_urls() -> Iterator[tuple[str, str]]:
    with kratos_service() as kratos:
        yield kratos.public_url, kratos.admin_url


@dataclass
class _Browser:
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
class _World:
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

    async def person(self) -> tuple[str, _Browser]:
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

    async def through(self, name: str, account: str = "") -> _Browser:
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

    async def by_code(self, name: str) -> _Browser:
        _, opened = await self.opener.open_session(external_id=name)
        assert opened is not None
        return _Browser(self.http, self.base, opened.token)

    def stranger(self, **changed: Any) -> _Browser:
        return _Browser(self.http, self.base, **changed)

    async def sessions(self, name: str) -> int:
        _, held = await self.authority.list_sessions(external_id=name)
        assert held is not None
        return len(held)

    async def allow(self, name: str, action: Action = Action.MANAGE_MEMBERS) -> None:
        await self.statements.change(operation_id=uuid.uuid4().hex, add=[Statement(
            Identity(name), action, UNIT, Effect.ALLOW, authored())])


async def _served(
    public_url: str, admin_url: str, *, proofs_at: tuple[str, str] | None = None,
) -> AsyncIterator[_World]:
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as http:
        public, admin = KratosPublicClient(http, public_url), KratosClient(http, admin_url)
        authority = KratosSessionAuthority(public=public, admin=admin)
        opener = KratosSessionOpener(public=public, admin=admin)
        bindings, statements = FakeBindingStore(), FakeStatementRecord()
        told: list[Change] = []
        at = proofs_at or (public_url, admin_url)
        cfg = SimpleNamespace(
            identity=SimpleNamespace(managed=SimpleNamespace(fresh_proof_seconds=300)),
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
            yield _World(http, f"http://127.0.0.1:{runner.addresses[0][1]}", admin, opener,
                         authority, bindings, statements, told, services, codes)
        finally:
            await runner.cleanup()


@pytest.fixture
async def world(kratos_urls: tuple[str, str]) -> AsyncIterator[_World]:
    async for made in _served(*kratos_urls):
        yield made


async def _add_passkey(browser: _Browser, **named: Any) -> PasskeyDevice:
    status, opened = await browser.step("new-proof", kind="passkey")
    assert status == 200, opened
    device = PasskeyDevice(ORIGIN)
    status, body = await browser.do(
        "add_proof", subject=opened["ceremony"], credential=device.create(opened["options"]),
        **named)
    assert (status, body["outcome"]) == (200, "complete"), body
    return device


async def _sign_in(browser: _Browser, device: PasskeyDevice) -> Answer:
    status, opened = await browser.step("passkey")
    assert status == 200, opened
    return await browser.step("passkey-session", ceremony=opened["ceremony"],
                              credential=device.get(opened["options"]))


async def _prove(browser: _Browser, device: PasskeyDevice) -> Answer:
    _, opened = await browser.step("passkey")
    return await browser.step("proof", kind="passkey", ceremony=opened["ceremony"],
                              credential=device.get(opened["options"]))


async def _add_second_factor(browser: _Browser, **named: Any) -> str:
    status, opened = await browser.step("new-proof", kind="second_factor")
    assert status == 200 and opened["qr"].startswith("data:image/png;base64,"), status
    secret = str(opened["secret"])
    status, body = await browser.do(
        "add_proof", subject=opened["ceremony"], code=_totp_code(secret, time.time()),
        **named)
    assert (status, body["outcome"]) == (200, "complete"), body
    return secret


def _next_code(secret: str) -> str:
    """The app's next code, which Kratos takes already; the one that set the app up has counted."""
    return _totp_code(secret, time.time() + 30)


async def test_a_passkey_is_added_shown_to_its_holder_and_signs_them_in(world: _World) -> None:
    name, browser = await world.person()
    assert await browser.proofs() == []
    before = await world.sessions(name)
    device = await _add_passkey(browser)
    (shown,) = await browser.proofs()
    assert set(shown) == {"id", "kind", "label", "added_at", "removable", "reason"}
    assert (shown["kind"], shown["label"], shown["removable"]) == ("passkey", None, True)
    assert await world.sessions(name) == before  # Nora's own sessions for it are ended

    elsewhere = world.stranger()
    status, body = await _sign_in(elsewhere, device)
    assert (status, set(body)) == (200, {"expires_at"})
    status, me = await elsewhere.ask("GET", "/v1/management/identities")
    assert me["payload"]["items"][0]["id"] == name
    # The passkey is this session's fresh proof too; the code the first one began with is not.
    assert (await browser.step("new-proof", kind="passkey")) == (
        403, needs("passkey"))
    assert (await elsewhere.step("new-proof", kind="passkey"))[0] == 200


async def test_a_used_ceremony_a_wrong_origin_and_an_unknown_passkey_read_alike(
    world: _World,
) -> None:
    name, browser = await world.person()
    device = await _add_passkey(browser)
    _, opened = await world.stranger().step("passkey")
    ceremony, options = opened["ceremony"], opened["options"]
    assert options["userVerification"] == "required" and "allowCredentials" not in options
    answered = device.get(options)
    elsewhere = PasskeyDevice("https://portal.example", key=device.key,
                              credential=device.credential, user_handle=device.user_handle)
    untouched = PasskeyDevice(ORIGIN, verifies=False, key=device.key,
                              credential=device.credential, user_handle=device.user_handle)
    unknown = PasskeyDevice(ORIGIN, user_handle="bm9ib2R5")
    refused = (401, {"error": "unauthorized"})
    before = await world.sessions(name)
    for wrong in (elsewhere.get(options), untouched.get(options), unknown.get(options)):
        assert await world.stranger().step(
            "passkey-session", ceremony=ceremony, credential=wrong) == refused
    assert await world.stranger().step(
        "passkey-session", ceremony=str(uuid.uuid4()), credential=answered) == refused

    used = {"ceremony": ceremony, "credential": answered}
    assert (await world.stranger(origin="https://portal.example").step(
        "passkey-session", **used)) == (403, {"error": "forbidden"})
    assert (await world.stranger().step("passkey-session", **used))[0] == 200
    again = world.stranger()
    assert await again.step("passkey-session", **used) == refused
    assert again.token is None and await world.sessions(name) == before + 1


async def test_kratos_itself_refuses_a_passkey_shown_on_another_site(
    world: _World, kratos_urls: tuple[str, str],
) -> None:
    _, browser = await world.person()
    device = await _add_passkey(browser)
    client = KratosProofClient(world.http, *kratos_urls)
    _, flow = await client.begin_sign_in()
    assert flow is not None and flow.options is not None
    device.origin = "https://portal.example"
    outcome, token = await client.sign_in(flow.flow_id, json.dumps(device.get(flow.options)))
    assert (outcome.status, token) == (OutcomeStatus.DENIED, None)


async def test_a_new_passkey_from_another_site_or_for_another_person_is_refused(
    world: _World,
) -> None:
    _, browser = await world.person()
    _, other = await world.person()
    _, opened = await browser.step("new-proof", kind="passkey")
    ceremony, options = opened["ceremony"], opened["options"]
    assert options["authenticatorSelection"]["userVerification"] == "required"
    elsewhere = PasskeyDevice("https://portal.example").create(options)
    device = PasskeyDevice(ORIGIN)
    here = device.create(options)
    for asking, credential in ((browser, elsewhere), (other, here)):
        _, body = await asking.do("add_proof", subject=ceremony, credential=credential)
        assert (body["outcome"], body["payload"]["reason"]) == ("rejected", "proof_refused")
        assert await asking.proofs() == []
    _, body = await browser.do("add_proof", subject=ceremony, credential=here)
    assert body["outcome"] == "complete"
    assert (await _sign_in(browser, device))[0] == 200  # the fresh proof is the passkey now
    _, body = await browser.do("add_proof", subject=ceremony, credential=here)
    assert (body["outcome"], body["payload"]["reason"]) == ("rejected", "proof_refused")
    assert len(await browser.proofs()) == 1


async def test_a_passkey_renews_the_session_it_is_shown_in_and_opens_no_other(
    world: _World,
) -> None:
    name, browser = await world.person()
    device = await _add_passkey(browser)
    other = await world.by_code(name)
    kept, before = browser.token, await world.sessions(name)
    sent = {"id": str(uuid.uuid4()), "kind": "turn_on_recognition"}
    assert await browser.ask("POST", OPERATIONS, sent) == (403, needs("passkey"))
    _, read = await browser.ask("GET", f"{OPERATIONS}/{sent['id']}")
    assert read["outcome"] == "nothing_found"

    status, body = await _prove(browser, device)
    assert (status, set(body)) == (200, {"until"})
    assert browser.token == kept and await world.sessions(name) == before
    assert (await browser.step("new-proof", kind="passkey"))[0] == 200
    assert (await other.step("new-proof", kind="passkey")) == (403, needs("passkey"))


async def test_a_proof_of_somebody_else_or_one_used_before_renews_nothing(world: _World) -> None:
    name, browser = await world.person()
    device = await _add_passkey(browser)
    somebody, other = await world.person()
    theirs = await _add_passkey(other)
    refused = (403, {"error": "refused"})
    before = await world.sessions(name), await world.sessions(somebody)
    assert await _prove(browser, theirs) == refused
    _, opened = await browser.step("passkey")
    shown = {"kind": "passkey", "ceremony": opened["ceremony"]}
    untouched = PasskeyDevice(ORIGIN, verifies=False, key=device.key,
                              credential=device.credential, user_handle=device.user_handle)
    assert await browser.step(
        "proof", **shown, credential=untouched.get(opened["options"])) == refused
    assert (await browser.step("new-proof", kind="passkey"))[0] == 403
    shown["credential"] = device.get(opened["options"])
    assert (await world.stranger().step("proof", **shown))[0] == 401
    assert (await browser.step("proof", **shown))[0] == 200
    assert await browser.step("proof", **shown) == refused
    assert (await world.sessions(name), await world.sessions(somebody)) == before


async def test_a_proof_keeps_its_holders_word_for_as_long_as_it_is_held(world: _World) -> None:
    name, browser = await world.person()
    device = await _add_passkey(browser, label="  the blue phone ")
    await _prove(browser, device)
    await _add_second_factor(browser, label="\u624b\u6a5f")
    await _prove(browser, device)
    await _add_passkey(browser)
    words = {proof["label"]: proof["id"] for proof in await browser.proofs()}
    assert set(words) == {"the blue phone", "\u624b\u6a5f", None}
    _, body = await browser.do("remove_proof", subject=words["the blue phone"])
    assert body["outcome"] == "complete"
    assert {proof["label"] for proof in await browser.proofs()} == {"\u624b\u6a5f", None}
    _, identity = await world.admin.get_by_external_id(name)
    assert identity is not None and "the blue phone" not in str(identity.metadata_admin)
    for unfit in ("", "   ", "x" * 65, "two\nlines"):
        assert (await browser.do("add_proof", subject=str(uuid.uuid4()), code="123456",
                                 label=unfit))[0] == 400


async def test_another_persons_proof_reads_and_is_removed_like_one_that_does_not_exist(
    world: _World,
) -> None:
    name, holder = await world.person()
    await _add_passkey(holder)
    (theirs,) = await holder.proofs()
    _, asking = await world.person()
    answers = []
    for proof_id in (theirs["id"], "passkey:000000000000"):
        _, read = await asking.ask("GET", f"/v1/management/proofs/{proof_id}")
        _, removed = await asking.do("remove_proof", subject=proof_id)
        assert removed["payload"].pop("id") and removed["payload"].pop("subject") == proof_id
        answers.append([(a["outcome"], a["payload"]) for a in (read, removed)])
    assert answers[0] == answers[1]
    assert answers[0][0] == ("nothing_found", None)
    assert answers[0][1][1]["reason"] == "no_such_proof"
    assert await holder.proofs() == [theirs]
    assert world.told and set(world.told) == {own_change(name, "proofs")}


async def test_whoever_holds_a_management_action_keeps_their_last_proof(world: _World) -> None:
    name, browser = await world.person()
    first = await _add_passkey(browser)
    await _sign_in(browser, first)
    await _add_passkey(browser)
    await world.allow(name)
    one, two = await browser.proofs()
    assert (one["removable"], two["removable"]) == (True, True)
    # Both at once: one of them goes, and the one left stays.
    answers = await asyncio.gather(*(
        browser.do("remove_proof", subject=proof["id"]) for proof in (one, two)))
    outcomes = sorted((body["outcome"], body["payload"]["reason"]) for _, body in answers)
    assert outcomes == [("complete", None), ("rejected", "last_proof")]
    (left,) = await browser.proofs()
    assert (left["removable"], left["reason"]) == (False, "last_proof")


async def test_somebody_who_manages_nothing_may_remove_their_last_proof(world: _World) -> None:
    name, browser = await world.person()
    await world.allow(name, Action.VIEW)
    await _sign_in(browser, await _add_passkey(browser))
    (held,) = await browser.proofs()
    _, body = await browser.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "complete" and await browser.proofs() == []


async def test_the_last_proof_stays_when_the_statements_cannot_be_read(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, browser = await world.person()
    await _sign_in(browser, await _add_passkey(browser))
    (held,) = await browser.proofs()

    async def _down() -> Any:
        raise RuntimeError("down")

    monkeypatch.setattr(world.statements, "all_statements", _down)
    _, body = await browser.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "unavailable"
    assert await browser.proofs() == [{**held, "removable": None}]


async def test_a_second_factor_is_set_up_proves_again_once_per_code_and_goes(
    world: _World,
) -> None:
    name, browser = await world.person()
    secret = await _add_second_factor(browser)
    (held,) = await browser.proofs()
    assert (held["kind"], held["label"]) == ("second_factor", None)
    remove = {"subject": held["id"]}
    fresh = await world.by_code(name)
    assert await fresh.do("remove_proof", **remove) == (
        403, needs("second_factor"))
    refused = (403, {"error": "refused"})
    code = _next_code(secret)
    proof = {"kind": "second_factor", "code": code}
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    assert await fresh.step("proof", **{**proof, "code": wrong}) == refused
    kept, before = fresh.token, await world.sessions(name)
    status, body = await fresh.step("proof", **proof)
    assert (status, set(body)) == (200, {"until"}) and fresh.token == kept
    assert await world.sessions(name) == before  # this session holds the proof, no other does
    assert await fresh.step("proof", **proof) == refused  # a code counts once
    assert await fresh.step("new-proof", kind="second_factor") == refused  # one at a time
    _, body = await fresh.do("remove_proof", **remove)
    assert body["outcome"] == "complete" and await fresh.proofs() == []


async def test_guessing_a_second_factor_ends_even_with_the_right_code(world: _World) -> None:
    name, browser = await world.person()
    secret = await _add_second_factor(browser)
    right = _next_code(secret)
    asking = await world.by_code(name)
    for guess in range(5):
        wrong = f"{(int(right) + 1 + guess) % 10**6:06d}"
        assert (await asking.step("proof", kind="second_factor", code=wrong))[0] == 403
    assert (await asking.step("proof", kind="second_factor", code=right))[0] == 403


async def test_the_code_that_sets_the_app_up_is_no_proof_on_top_of_that(world: _World) -> None:
    name, browser = await world.person()
    _, opened = await browser.step("new-proof", kind="second_factor")
    code = _totp_code(str(opened["secret"]), time.time())
    _, body = await browser.do("add_proof", subject=opened["ceremony"], code=code)
    assert body["outcome"] == "complete"
    assert await (await world.by_code(name)).step(
        "proof", kind="second_factor", code=code) == (403, {"error": "refused"})


async def test_a_try_counts_and_a_code_is_used_up_only_once_kratos_answered(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    name, browser = await world.person()
    secret = await _add_second_factor(browser)
    asking, shown = await world.by_code(name), {
        "kind": "second_factor", "code": _next_code(secret)}
    with monkeypatch.context() as away:
        async def _away(*_: Any) -> Outcome:
            return unavailable("down")

        away.setattr(KratosProofClient, "prove_totp", _away)
        for _ in range(6):  # more than the tries there are
            assert (await asking.step("proof", **shown))[0] == 503
    assert (await asking.step("proof", **shown))[0] == 200


async def test_an_administrator_without_a_strong_proof_is_sent_to_the_host_for_every_act(
    world: _World,
) -> None:
    name, browser = await world.person()
    _, opened = await browser.step("new-proof", kind="passkey")
    await world.allow(name)
    at_host = (403, {**needs(), "reason": "set_up_at_host"})
    assert await browser.step("new-proof", kind="passkey") == at_host
    assert await browser.step("proof", kind="code", challenge_id="any", code="123456") == at_host
    assert await browser.do(
        "add_proof", subject=opened["ceremony"],
        credential=PasskeyDevice(ORIGIN).create(opened["options"])) == at_host
    assert await browser.do("turn_on_social_reading") == at_host
    assert await browser.proofs() == []


async def test_one_answer_opens_one_session_however_often_and_however_spelled(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    name, browser = await world.person()
    device = await _add_passkey(browser)
    before = await world.sessions(name)
    _, opened = await browser.step("passkey")
    flow, answered = uuid.UUID(opened["ceremony"]), device.get(opened["options"])

    ready = [await world.opener.open_session(external_id=name) for _ in range(8)]

    async def _taken(*_: Any) -> tuple[Outcome, Any]:
        # What Kratos does with one answer that comes several times at the same moment.
        return ready.pop()

    monkeypatch.setattr(KratosProofAuthority, "sign_in", _taken)
    answers = await asyncio.gather(*(
        world.stranger().step("passkey-session", ceremony=spelled, credential=answered)
        for spelled in (str(flow), str(flow).upper(), flow.hex, flow.hex.upper()) * 2))
    assert sorted(status for status, _ in answers) == [200] + [401] * 7
    assert await world.sessions(name) == before + 1


async def test_a_new_passkey_whose_device_did_not_check_its_owner_is_refused(
    world: _World,
) -> None:
    _, browser = await world.person()
    _, opened = await browser.step("new-proof", kind="passkey")
    device = PasskeyDevice(ORIGIN, verifies=False)
    _, body = await browser.do(
        "add_proof", subject=opened["ceremony"], credential=device.create(opened["options"]))
    assert (body["outcome"], body["payload"]["reason"]) == ("rejected", "proof_refused")
    assert await browser.proofs() == []


async def test_removing_a_proof_ends_every_other_session_of_the_person(world: _World) -> None:
    name, browser = await world.person()
    device = await _add_passkey(browser)
    await _sign_in(world.stranger(), device)
    await _prove(browser, device)
    (held,) = await browser.proofs()
    assert await world.sessions(name) == 2
    _, body = await browser.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "complete"
    assert await world.sessions(name) == 1 and await browser.proofs() == []


async def test_a_proof_goes_with_the_account_it_came_through_and_so_does_what_it_let_in(
    world: _World,
) -> None:
    name, _ = await world.person()
    second = await world.second_account(name)
    first = await _add_passkey(await world.through(name), label="first")
    opened = world.stranger()
    await _sign_in(opened, first)
    let_in = await _add_passkey(opened, label="let in by the first")
    await world.unlink(name, await world.second_account(name, "third"))
    for stays in (first, let_in):
        assert (await _sign_in(world.stranger(), stays))[0] == 200
    other = await world.through(name, second)
    await _prove(other, first)
    kept = await _add_passkey(other, label="through the other account")
    outcome = await world.unlink(name)
    assert (outcome.status, outcome.detail) == (OutcomeStatus.COMPLETE, "")
    for gone in (first, let_in):
        assert (await _sign_in(world.stranger(), gone))[0] == 401
    left = world.stranger()
    assert (await _sign_in(left, kept))[0] == 200
    (shown,) = await left.proofs()
    assert shown["label"] == "through the other account"


async def test_a_passkey_of_an_unlinked_account_is_refused_before_kratos_has_heard_of_it(
    world: _World, kratos_urls: tuple[str, str],
) -> None:
    name, _ = await world.person()
    await world.second_account(name)
    device = await _add_passkey(await world.through(name))
    client = world.services.proofs.client  # type: ignore[union-attr]
    object.__setattr__(client, "admin_url", NOWHERE)
    assert (await world.unlink(name)).status is OutcomeStatus.INCOMPLETE
    object.__setattr__(client, "admin_url", kratos_urls[1])
    assert (await _sign_in(world.stranger(), device))[0] == 401
    (finished,) = await world.services.reconcile()
    assert finished.outcome == "complete"
    _, found = await client.proofs(name)
    assert found is not None and found.passkeys == ()


async def test_a_proof_is_not_added_through_an_account_that_was_unlinked_meanwhile(
    world: _World,
) -> None:
    name, _ = await world.person()
    second = await world.second_account(name)
    browser = await world.through(name, second)
    _, opened = await browser.step("new-proof", kind="passkey")
    device = PasskeyDevice(ORIGIN)
    await world.bindings.revoke_binding(account=Identifier("signal", "uuid", second))
    _, body = await browser.do(
        "add_proof", subject=opened["ceremony"], credential=device.create(opened["options"]))
    assert (body["outcome"], body["payload"]["reason"]) == ("rejected", "proof_refused")
    assert await browser.proofs() == []


async def test_an_administrators_last_proof_outlives_the_account_and_still_signs_in(
    world: _World,
) -> None:
    name, _ = await world.person()
    await world.second_account(name)
    device = await _add_passkey(await world.through(name))
    await world.allow(name)
    outcome = await world.unlink(name)
    left = world.stranger()
    assert (await _sign_in(left, device))[0] == 200
    (held,) = await left.proofs()
    assert outcome.detail == f"last_proof_stays:{held['id']}"
    another = await _add_passkey(left)  # so the page can advise another, and to remove this one
    _, body = await left.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "complete"
    assert (await _sign_in(world.stranger(), another))[0] == 200


async def test_what_an_identity_set_up_before_it_was_linked_counts_for_nothing(
    world: _World,
) -> None:
    former, before = await world.person()
    device = await _add_passkey(before)
    name, browser = await world.person()
    await world.bindings.consolidate(survivor=name, former=former)
    await world.services.registry.set_state(external_id=former, active=False)
    assert await browser.proofs() == []
    assert (await _sign_in(world.stranger(), device))[0] == 401
    await world.allow(name)
    at_host = (403, {**needs(), "reason": "set_up_at_host"})
    assert await browser.step("new-proof", kind="passkey") == at_host
    await world.statements.change(operation_id="taken", release=list(
        await world.statements.all_statements()))
    await _add_passkey(browser)  # nobody is locked out by having been linked
    (own,) = await browser.proofs()
    assert own["removable"] is True


async def test_unlinking_somebody_suspended_leaves_no_proof_for_when_they_are_back(
    world: _World,
) -> None:
    name, _ = await world.person()
    second = await world.second_account(name)
    device = await _add_passkey(await world.through(name))
    await world.lifecycle(name, active=False)
    await world.unlink(name)
    await world.lifecycle(name, active=True)
    assert (await _sign_in(world.stranger(), device))[0] == 401
    await world.services.reconcile()
    assert await (await world.through(name, second)).proofs() == []


async def test_changing_proofs_never_holds_the_lock_that_sign_in_shares(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, browser = await world.person()

    def _taken() -> Any:
        raise AssertionError("the shared lock was taken")

    monkeypatch.setattr(world.bindings, "mutation", _taken)
    await _prove(browser, await _add_passkey(browser))
    (held,) = await browser.proofs()
    _, body = await browser.do("remove_proof", subject=held["id"])
    assert body["outcome"] == "complete"


async def test_a_step_of_the_signed_in_takes_only_the_browsers_own_session(
    world: _World,
) -> None:
    _, browser = await world.person()
    assert (await world.stranger().step("new-proof", kind="passkey"))[0] == 401
    async with world.http.post(
        f"{world.base}/v1/sign-in/new-proof", json={"kind": "passkey"},
        headers={"Origin": ORIGIN, "Authorization": f"Bearer {browser.token}"},
    ) as resp:
        assert resp.status == 401
    browser.origin = "https://portal.example"
    assert await browser.step("new-proof", kind="passkey") == (403, {"error": "forbidden"})


async def test_a_suspended_persons_passkey_reads_as_an_unknown_one(world: _World) -> None:
    name, browser = await world.person()
    device = await _add_passkey(browser)
    # Nora's own record alone: Kratos still thinks the identity active and opens a session.
    await world.bindings.set_lifecycle(person_id=name, lifecycle=PersonLifecycle.SUSPENDED)
    before = await world.sessions(name)
    assert await _sign_in(world.stranger(), device) == (401, {"error": "unauthorized"})
    assert await world.sessions(name) == before


async def test_the_ways_are_the_installations_and_the_same_for_everybody(world: _World) -> None:
    _, browser = await world.person()
    offered = (200, {"code_platforms": ["signal"], "passkey": True, "providers": []})
    assert await world.stranger().step("ways") == offered
    await _add_passkey(browser)
    assert await browser.step("ways") == offered


async def test_choosing_about_social_reading_leaves_the_passkey_in_place(world: _World) -> None:
    name, browser = await world.person()
    device = await _add_passkey(browser)
    registry = KratosIdentityRegistry(world.admin)
    await registry.set_social(external_id=name, enabled=False)
    _, traits = await registry.identity_traits(external_id=name)
    assert traits is not None and traits["social"] is False
    assert (await _sign_in(world.stranger(), device))[0] == 200


async def test_with_kratos_away_nothing_is_offered_refused_or_shown_as_none(
    kratos_urls: tuple[str, str],
) -> None:
    """Who is asking is still known here: only what holds the proofs is away."""
    async for world in _served(*kratos_urls, proofs_at=(NOWHERE, NOWHERE)):
        _, browser = await world.person()
        unavailable = (503, {"error": "unavailable"})
        assert await world.stranger().step("ways") == unavailable
        assert await world.stranger().step("passkey") == unavailable
        assert await browser.step("new-proof", kind="passkey") == unavailable
        assert await browser.step(
            "proof", kind="second_factor", code="123456") == unavailable
        options = {"challenge": "bm9uZQ", "rpId": "localhost"}
        shown = PasskeyDevice(ORIGIN, user_handle="bm9ib2R5").get(options)
        given = {"ceremony": str(uuid.uuid4()), "credential": shown}
        assert await world.stranger().step("passkey-session", **given) == unavailable
        assert await browser.step("proof", kind="passkey", **given) == unavailable
        status, body = await browser.ask("GET", "/v1/management/proofs")
        assert (status, body["outcome"], body["payload"]) == (503, "unavailable", None)
        _, body = await browser.do("remove_proof", subject="passkey:000000000000")
        assert body["outcome"] == "unavailable"
