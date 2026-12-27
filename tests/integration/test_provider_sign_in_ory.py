"""Integration: signing in with Discord through the real public door, against the real pinned
Kratos v26.2.0 on `deploy/ory`'s configuration, with a stand-in for the provider.

Kratos is given the shipped `sign-in-discord.compose.yaml` settings unchanged; its way out leads
to the stand-in alone. One Kratos serves the file; each test admits its own people.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import shutil
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
import yaml

import nora.infra.ory.kratos_providers as kratos_providers
from nora.app.api import build_public_door, public_routes
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    OutcomeStatus,
    PersonLifecycle,
    unavailable,
)
from nora.infra.ory import KratosClient, KratosProviderClient, KratosPublicClient
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import KratosSessionAuthority, KratosSessionOpener, ProviderSignIn, wire
from nora.people.adapters.kratos_registry import KratosIdentityRegistry
from nora.testing.managed import FakeBindingStore
from tests.integration.managed_ory import _docker, kratos_service
from tests.integration.provider_stand_in import (
    CLIENT_ID,
    CLIENT_SECRET,
    ProviderStandIn,
    provider_certificate,
    provider_stand_in,
)
from tests.ports import lease_port

pytestmark = pytest.mark.integration

ORY = Path(__file__).resolve().parents[2] / "deploy" / "ory"
ORIGIN = "https://portal.example"  # the one that the shipped settings name
NOWHERE = "http://127.0.0.1:9"
REFUSED = (401, {"error": "unauthorized"})
UNAVAILABLE = (503, {"error": "unavailable"})

Answer = tuple[int, dict[str, Any]]


@dataclass(frozen=True)
class _Kratos:
    public_url: str
    admin_url: str
    container: str
    provider_port: int
    certificate: Path


def _shipped() -> dict[str, str]:
    """The settings an installation's Kratos gets, with this test's client filled in."""
    compose = yaml.safe_load((ORY / "sign-in-discord.compose.yaml").read_text())
    client = {"DISCORD_CLIENT_ID": CLIENT_ID, "DISCORD_CLIENT_SECRET": CLIENT_SECRET}
    return {name: re.sub(r"\$\{(\w+):\?[^}]*\}", lambda found: client[found[1]], value)
            for name, value in compose["services"]["kratos"]["environment"].items()}


@pytest.fixture(scope="module")
def kratos(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Kratos]:
    port, folder = lease_port(), tmp_path_factory.mktemp("kratos")
    folder.chmod(0o755)  # Kratos runs as its own user, and pytest's own folders are private
    for name in ("identity.schema.json", "kratos.dev.yaml"):
        shutil.copy(ORY / "kratos" / name, folder)
    certificate = provider_certificate(folder)
    with kratos_service(folder, {
            **_shipped(), "HTTPS_PROXY": "http://127.0.0.1:8888",
            "SSL_CERT_FILE": f"/etc/kratos/{certificate.name}"}) as served:
        # Kratos refuses the address some container runtimes give the host, but not its own.
        _docker("exec", "-d", served.container, "nc", "-lk", "-p", "8888",
                "-e", "nc", "host.docker.internal", str(port))
        yield _Kratos(served.public_url, served.admin_url, served.container, port, certificate)


@dataclass
class _World:
    http: aiohttp.ClientSession
    base: str
    admin: KratosClient
    authority: KratosSessionAuthority
    bindings: FakeBindingStore
    sign_in: ProviderSignIn
    client: KratosProviderClient
    provider: ProviderStandIn
    kratos: _Kratos

    async def person(self, *accounts: str, **credentials: Any) -> str:
        """Somebody Nora admitted, holding these Discord accounts."""
        name = f"person_{uuid.uuid4().hex[:12]}"
        async with self.http.post(f"{self.admin.admin_url}/admin/identities", json={
            "schema_id": "nora_identity", "external_id": name,
            "traits": {"display_name": name, "social": True},
            **({"credentials": credentials} if credentials else {}),
        }) as resp:
            assert resp.status == 201
            identity = (await resp.json())["id"]
        for account in accounts:
            await self.bindings.register(
                person=ManagedPerson(name, PersonLifecycle.ACTIVE, kratos_identity_id=identity),
                account=ManagedAccount(
                    account_id=str(uuid.uuid4()), person_id=name, platform="discord",
                    identifiers=frozenset({_discord(account)}), state=AccountState.BOUND))
        return name

    async def stranger(self, account: str) -> str:
        """An identity made at Kratos by registering, which Nora admitted nobody for."""
        async with self.http.post(f"{self.admin.admin_url}/admin/identities", json={
            "schema_id": "nora_identity", "traits": {},
            "credentials": {"oidc": {"config": {"providers": [
                {"provider": "discord", "subject": account}]}}},
        }) as resp:
            assert resp.status == 201
            return str((await resp.json())["id"])

    def use(self, client: type[KratosProviderClient], *, public_url: str | None = None,
            timeout_seconds: float = 5.0) -> None:
        """Speak with Kratos through `client` from now on."""
        self.sign_in._authority = client(
            self.http, public_url or self.kratos.public_url, self.kratos.admin_url,
            timeout_seconds=timeout_seconds)

    async def step(self, step: str, *, origin: str = ORIGIN, **body: Any) -> Answer:
        async with self.http.post(f"{self.base}/v1/sign-in/{step}", json=body,
                                  headers={"Origin": origin}) as resp:
            answer = await resp.json()
            assert (SESSION_COOKIE_NAME in resp.cookies) is (step.endswith("session")
                                                             and resp.status == 200)
            if SESSION_COOKIE_NAME in resp.cookies:
                self.token = resp.cookies[SESSION_COOKIE_NAME].value
            return resp.status, answer

    async def begin(self) -> tuple[str, str]:
        status, begun = await self.step("provider", provider="discord")
        assert status == 200, begun
        return begun["ceremony"], begun["url"]

    async def as_account(self, account: str) -> Answer:
        """One browser: to the provider, allowed there, and back."""
        ceremony, url = await self.begin()
        return await self.step("provider-session", provider="discord", ceremony=ceremony,
                               **self.provider.approve(url, account))

    async def who(self) -> str:
        """The person whose browser holds the session last opened."""
        async with self.http.get(f"{self.base}/v1/management/identities", headers={
                "Cookie": f"{SESSION_COOKIE_NAME}={self.token}"}) as resp:
            assert resp.status == 200
            [person] = (await resp.json())["payload"]["items"]
            return str(person["id"])

    async def sessions(self, name: str) -> int:
        _, held = await self.authority.list_sessions(external_id=name)
        assert held is not None
        return len(held)

    def proved(self) -> list[tuple[str, str]]:
        """Each session's record of the one account it was opened with, and its method."""
        return [(record.snapshot["authentication"]["account"]["value"],
                 record.snapshot["authentication"]["method"])
                for record in self.bindings.operations.values()
                if record.kind == "authentication-session"]


def _discord(account: str) -> Identifier:
    return Identifier("discord", "user_id", account)


def _account() -> str:
    return str(uuid.uuid4().int)[:18]


@asynccontextmanager
async def _served(
    kratos: _Kratos, *, providers: tuple[str, ...] = ("discord",), origin: str = ORIGIN,
    public_url: str | None = None,
) -> AsyncIterator[_World]:
    async with (aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as http,
                provider_stand_in(kratos.provider_port, kratos.certificate) as provider):
        public = KratosPublicClient(http, kratos.public_url)
        admin = KratosClient(http, kratos.admin_url)
        authority = KratosSessionAuthority(public=public, admin=admin)
        bindings = FakeBindingStore()
        ory = SimpleNamespace(
            kratos_public_url=public_url or kratos.public_url, kratos_admin_url=kratos.admin_url,
            timeout_seconds=5.0, sign_in_providers=providers)
        services: Any = SimpleNamespace(bindings=bindings, registry=KratosIdentityRegistry(admin))
        sign_in = wire.provider_sign_in(
            services, session=http, sessions=authority, admin_key=None,
            opener=KratosSessionOpener(public=public, admin=admin),
            cfg=SimpleNamespace(identity=SimpleNamespace(managed=ory),
                                api=SimpleNamespace(public=SimpleNamespace(portal_origin=origin))))
        door = build_public_door(
            routes=public_routes(bindings=bindings, sessions=authority), metrics=Metrics(),
            bindings=bindings, sessions=authority, providers=sign_in, portal_origin=origin)
        runner = await serve(door, 0, host="127.0.0.1")
        try:
            yield _World(http, f"http://127.0.0.1:{runner.addresses[0][1]}", admin, authority,
                         bindings, sign_in,
                         KratosProviderClient(http, kratos.public_url, kratos.admin_url), provider,
                         kratos)
        finally:
            await runner.cleanup()


@pytest.fixture
async def world(kratos: _Kratos) -> AsyncIterator[_World]:
    async with _served(kratos) as made:
        yield made


async def test_an_account_nora_holds_signs_its_person_in_and_is_recorded(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.as_account(account) == REFUSED  # Kratos was not given it yet
    assert await world.sign_in.provide()

    status, body = await world.as_account(account)
    assert (status, set(body)) == (200, {"expires_at"})
    assert await world.who() == name
    assert world.proved() == [(account, "discord_oauth")]


async def test_the_browser_goes_to_the_provider_and_comes_back_to_the_portal_only(
    world: _World,
) -> None:
    _, url = await world.begin()
    asked = parse_qs(urlsplit(url).query)
    assert (urlsplit(url).hostname, asked["scope"]) == ("discord.com", ["identify"])
    assert asked["redirect_uri"] == [f"{ORIGIN}/self-service/methods/oidc/callback"]
    assert asked["code_challenge_method"] == ["S256"]


async def test_somebody_elses_unused_code_signs_nobody_in_as_them(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()
    _, theirs = await world.begin()
    code = world.provider.approve(theirs, account)["code"]
    # Another browser's own ceremony and state, whole and unused, with their code.
    ceremony, url = await world.begin()
    [state] = parse_qs(urlsplit(url).query)["state"]
    assert await world.step("provider-session", provider="discord", ceremony=ceremony, code=code,
                            state=state) == REFUSED
    assert await world.sessions(name) == 0


@pytest.mark.parametrize("missing", ["code_challenge", "code_challenge_method"])
async def test_a_kratos_that_uses_no_proof_key_offers_nothing(world: _World, missing: str) -> None:
    class _Unproved(KratosProviderClient):
        async def begin(self, provider: str) -> Any:
            outcome, flow = await super().begin(provider)
            assert flow is not None
            return outcome, replace(flow, url=re.sub(rf"[?&]{missing}=[^&]*", "&", flow.url))

    world.use(_Unproved)
    assert await world.step("provider", provider="discord") == UNAVAILABLE


async def test_an_unknown_account_and_a_suspended_person_are_refused_alike(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()
    assert await world.as_account(_account()) == REFUSED

    # Suspended in Nora's store alone, and then in Kratos too.
    await world.bindings.set_lifecycle(person_id=name, lifecycle=PersonLifecycle.SUSPENDED)
    assert await world.as_account(account) == REFUSED
    assert await world.sessions(name) == 0
    _, identity = await world.admin.get_by_external_id(name)
    assert identity is not None
    await world.admin.set_state(kratos_identity_id=identity.kratos_identity_id, active=False)
    assert await world.as_account(account) == REFUSED


async def test_an_answer_counts_once_and_only_in_the_browser_that_asked(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()

    ceremony, url = await world.begin()
    answer = world.provider.approve(url, account)
    other, _ = await world.begin()
    # Somebody else's answer, put into this browser: nothing opens, for either of them.
    assert await world.step("provider-session", provider="discord", ceremony=other,
                            **answer) == REFUSED
    foreign = {**answer, "state": "0a" * 40}
    assert await world.step("provider-session", provider="discord", ceremony=ceremony,
                            **foreign) == REFUSED
    assert await world.sessions(name) == 0

    assert (await world.step("provider-session", provider="discord", ceremony=ceremony,
                             **answer))[0] == 200
    assert await world.step("provider-session", provider="discord", ceremony=ceremony,
                            **answer) == REFUSED
    assert await world.sessions(name) == 1


async def test_a_ceremony_nora_did_not_make_never_reaches_kratos(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()
    ceremony, url = await world.begin()
    answer = world.provider.approve(url, account)
    flow, exchange, signed = ceremony.split(".")
    other_flow, other_exchange, _ = (await world.begin())[0].split(".")
    parts = "\x1f".join(("discord", flow, exchange, answer["state"]))
    guessed = hashlib.sha256(parts.encode()).hexdigest()  # as anybody could without the key

    world.use(KratosProviderClient, public_url=NOWHERE)  # whatever reaches it is unavailable
    for made_up in (
        f"{other_flow}.{other_exchange}.{signed}", f"{flow}.{other_exchange}.{signed}",
        f"{other_flow}.{exchange}.{signed}", f"{flow}.{exchange}",
        f"{flow}.{exchange}.{guessed}",
    ):
        assert await world.step("provider-session", provider="discord", ceremony=made_up,
                                **answer) == REFUSED
    assert await world.step("provider-session", provider="discord", ceremony=ceremony,
                            **answer) == UNAVAILABLE

    world.use(KratosProviderClient)
    assert await world.sessions(name) == 0
    assert (await world.step("provider-session", provider="discord", ceremony=ceremony,
                             **answer))[0] == 200


async def test_another_origin_is_forbidden_at_both_steps(
    world: _World, kratos: _Kratos,
) -> None:
    ceremony, url = await world.begin()
    answer = world.provider.approve(url, _account())
    for step, body in (("provider", {}), ("provider-session", {"ceremony": ceremony, **answer})):
        assert await world.step(step, origin="https://elsewhere.example", provider="discord",
                                **body) == (403, {"error": "forbidden"})


async def test_a_kratos_that_answers_to_another_portal_offers_nothing(kratos: _Kratos) -> None:
    async with _served(kratos, origin="https://another.example") as world:
        assert await world.step("provider", origin="https://another.example",
                                provider="discord") == UNAVAILABLE


async def test_a_provider_that_is_away_is_unavailable(
    world: _World, kratos: _Kratos,
) -> None:
    account = _account()
    await world.person(account)
    assert await world.sign_in.provide()
    ceremony, url = await world.begin()
    answer = world.provider.approve(url, account)
    world.provider.away = True
    assert await world.step("provider-session", provider="discord", ceremony=ceremony,
                            **answer) == UNAVAILABLE


async def test_kratos_away_is_unavailable(kratos: _Kratos) -> None:
    async with _served(kratos, public_url=NOWHERE) as world:
        assert await world.step("provider", provider="discord") == UNAVAILABLE


async def test_a_kratos_without_the_provider_is_unavailable_and_said_once(
    kratos: _Kratos, caplog: pytest.LogCaptureFixture,
) -> None:
    with kratos_service() as bare:
        async with _served(replace(kratos, public_url=bare.public_url,
                                   admin_url=bare.admin_url)) as world:
            for _ in range(2):
                assert await world.step("provider", provider="discord") == UNAVAILABLE
    said = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert said == ["sign-in at discord is unavailable: Kratos has no such provider"]


async def test_an_answer_without_the_scope_is_a_fault_and_opens_nothing(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()
    world.provider.grants_scope = False
    assert await world.as_account(account) == UNAVAILABLE
    assert await world.sessions(name) == 0


async def test_a_session_whose_token_was_not_answered_is_ended(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()
    opened: list[int] = []

    class _Lost(KratosProviderClient):
        async def session_token(self, codes: Any) -> Any:
            opened.append(await world.sessions(name))
            return await super().session_token(codes) if opened[1:] else (unavailable("lost"), None)

    world.use(_Lost)
    ceremony, url = await world.begin()
    finishing = asyncio.create_task(world.sign_in.finish(
        "discord", ceremony=ceremony, **world.provider.approve(url, account)))
    await asyncio.sleep(0)  # it is under way
    await world.sign_in.close()  # the ending starts only while it is closing
    assert (await finishing)[0].status is OutcomeStatus.UNAVAILABLE
    assert (opened[0], await world.sessions(name)) == (1, 0)


async def test_a_refused_session_that_could_not_be_ended_is_ended_later(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()
    await world.bindings.set_lifecycle(person_id=name, lifecycle=PersonLifecycle.SUSPENDED)
    opener, tries = world.sign_in._opener, []

    async def _end_session(token: str) -> Any:
        tries.append(await world.sessions(name))
        return await opener.end_session(token) if tries[1:] else unavailable("away")

    world.sign_in._opener = SimpleNamespace(end_session=_end_session)  # type: ignore[assignment]
    assert await world.as_account(account) == REFUSED
    await world.sign_in.close()
    assert (tries, await world.sessions(name)) == ([1, 1], 0)


async def test_a_sign_in_cut_off_midway_leaves_no_session(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()
    ceremony, url = await world.begin()
    reached = asyncio.Event()

    class _Watched(KratosProviderClient):
        async def answer(self, **sent: str) -> Any:
            opened = await super().answer(**sent)
            assert await world.sessions(name) == 1
            reached.set()
            return opened

    world.use(_Watched)
    finishing = asyncio.create_task(world.sign_in.finish(
        "discord", ceremony=ceremony, **world.provider.approve(url, account)))
    await reached.wait()
    finishing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await finishing
    await world.sign_in.close()
    assert await world.sessions(name) == 0
    assert await world.step("provider-session", provider="discord", ceremony=ceremony, code="c",
                            state="s") == UNAVAILABLE  # a door that closes takes no more


async def test_a_kratos_nora_stopped_waiting_for_opens_nothing(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()
    ceremony, url = await world.begin()
    answer = world.provider.approve(url, account)
    world.provider.slow_seconds = 1.0
    world.use(KratosProviderClient, timeout_seconds=0.3)
    assert await world.step("provider-session", provider="discord", ceremony=ceremony,
                            **answer) == UNAVAILABLE
    await asyncio.sleep(1.5)  # Discord answered Kratos by now
    assert await world.sessions(name) == 0


async def test_an_identity_nora_did_not_admit_is_refused_and_keeps_no_session(
    world: _World,
) -> None:
    account = _account()
    identity = await world.stranger(account)
    assert await world.as_account(account) == REFUSED
    _, held = await world.admin.list_sessions(kratos_identity_id=identity, active=True)
    assert held == ()


async def test_a_stranger_makes_way_for_the_person_nora_admits_with_that_account(
    world: _World, caplog: pytest.LogCaptureFixture,
) -> None:
    account, admitted = _account(), _account()
    in_the_way, untouched = await world.stranger(account), await world.stranger(_account())
    name, other = await world.person(account), await world.person(admitted)
    assert await world.sign_in.provide()
    assert (await world.as_account(account))[0] == 200 and await world.who() == name
    assert [(await world.admin.get_identity(identity))[1] is None
            for identity in (in_the_way, untouched)] == [True, False]
    [said] = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert said == ("removed an identity Nora never made: it held an account of somebody she "
                    "admitted")

    # Somebody Nora admitted is never removed, whoever asks for their account.
    refused = await world.client.remove_stranger("discord", admitted)
    assert refused.status is OutcomeStatus.DENIED
    assert (await world.as_account(admitted))[0] == 200 and await world.who() == other


async def test_each_account_of_one_person_signs_them_in_and_proves_neither(world: _World) -> None:
    first, second = _account(), _account()
    name = await world.person(first, second)
    assert await world.sign_in.provide()
    for account in (first, second):
        assert (await world.as_account(account))[0] == 200
        assert await world.who() == name
    assert world.proved() == []  # Kratos does not say which of the two it was

    await world.bindings.revoke_binding(account=_discord(first))
    # Until Kratos is told, neither opens a session: it could have been the one that ended.
    assert await world.as_account(second) == REFUSED
    assert await world.sign_in.provide()
    assert await world.as_account(first) == REFUSED
    assert (await world.as_account(second))[0] == 200
    assert world.proved() == [(second, "discord_oauth")]


async def test_an_account_that_moved_signs_in_its_new_person_only(world: _World) -> None:
    account = _account()
    before, after = await world.person(account), await world.person(_account())
    assert await world.sign_in.provide()
    assert (await world.as_account(account))[0] == 200 and await world.who() == before
    await world.bindings.consolidate(survivor=after, former=before)
    assert await world.sign_in.provide()
    assert (await world.as_account(account))[0] == 200
    assert await world.who() == after


async def test_an_account_that_moved_opens_nobodys_old_portal(world: _World) -> None:
    account = _account()
    before, after = await world.person(account), await world.person(_account())
    assert await world.sign_in.provide()
    await world.bindings.consolidate(survivor=after, former=before)
    # Kratos was not told yet, and still says it is the former person's.
    assert await world.as_account(account) == REFUSED
    assert (await world.sessions(before), await world.sessions(after)) == (0, 0)


async def test_an_account_that_ends_while_it_is_handed_over_is_not(world: _World) -> None:
    account = _account()
    name = await world.person(account)
    mutation, waits = world.bindings.mutation, asyncio.Event()

    def _asked() -> Any:
        waits.set()
        return mutation()

    async with mutation():
        world.bindings.mutation = _asked  # type: ignore[method-assign]
        providing = asyncio.create_task(world.sign_in.provide())
        waiting = asyncio.create_task(waits.wait())
        await asyncio.wait((providing, waiting), return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        await world.bindings.revoke_binding(account=_discord(account))
    assert await providing
    _, held = await world.client.accounts_of(name)
    assert held is not None and held.accounts == frozenset()


async def test_handing_one_account_over_reads_one_person_and_asks_kratos_once_under_the_lock(
    world: _World,
) -> None:
    names = [await world.person(_account()) for _ in range(3)]
    assert await world.sign_in.provide()
    await world.bindings.register(
        person=ManagedPerson(names[0], PersonLifecycle.ACTIVE),
        account=ManagedAccount(
            account_id=str(uuid.uuid4()), person_id=names[0], platform="discord",
            identifiers=frozenset({_discord(_account())}), state=AccountState.BOUND))
    under_lock: list[str] = []

    def _noted(name: str, call: Any) -> Any:
        async def _call(*args: Any, **kwargs: Any) -> Any:
            if world.bindings._mutation_lock.locked():
                under_lock.append(name)
            return await call(*args, **kwargs)
        return _call

    for name in ("accounts_on", "accounts_for"):
        setattr(world.bindings, name, _noted(name, getattr(world.bindings, name)))
    calls = ("all_accounts", "accounts_of", "replace_accounts", "remove_stranger")
    world.sign_in._authority = SimpleNamespace(  # type: ignore[assignment]
        **{name: _noted(name, getattr(world.client, name)) for name in calls})
    assert await world.sign_in.provide()
    assert under_lock == ["accounts_for", "replace_accounts"]


async def test_an_account_changed_after_the_sign_in_keeps_no_session(world: _World) -> None:
    account = _account()
    name = await world.person(account, _account())
    assert await world.sign_in.provide()
    _, identity = await world.admin.get_by_external_id(name)
    assert identity is not None

    class _ChangedMeanwhile(KratosProviderClient):
        async def answer(self, **sent: str) -> Any:
            opened = await super().answer(**sent)
            changed = await self.replace_accounts(
                identity.kratos_identity_id, person_id=name,
                accounts=frozenset({("discord", _account())}))
            assert changed.status is OutcomeStatus.COMPLETE
            return opened

    world.use(_ChangedMeanwhile)
    assert await world.as_account(account) == UNAVAILABLE
    assert await world.sessions(name) == 0


async def test_providing_keeps_other_credentials_and_reads_every_page(
    world: _World, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kratos_providers, "_PAGE_SIZE", 1)
    accounts = [_account(), _account()]
    names = [await world.person(account, password={"config": {"password": uuid.uuid4().hex}})
             for account in accounts]
    assert await world.sign_in.provide()
    _, held = await world.client.all_accounts()
    assert held is not None
    assert [held[name].accounts for name in names] == [
        frozenset({("discord", account)}) for account in accounts]

    for account in accounts:
        await world.bindings.revoke_binding(account=_discord(account))
    assert await world.sign_in.provide()
    _, held = await world.client.all_accounts()
    assert held is not None and not any(held[name].accounts for name in names)
    async with world.http.get(f"{world.admin.admin_url}/admin/identities/by/external/{names[0]}",
                              params={"include_credential": "password"}) as resp:
        assert "password" in (await resp.json())["credentials"]


async def test_nothing_is_offered_or_written_until_the_provider_is_named(kratos: _Kratos) -> None:
    async with _served(kratos, providers=()) as world:
        name = await world.person(_account())
        assert await world.step("provider", provider="discord") == UNAVAILABLE
        await world.sign_in.run()  # ends at once
        _, held = await world.client.accounts_of(name)
        assert held is not None and held.accounts == frozenset()


async def test_no_log_holds_what_the_provider_or_kratos_said(
    world: _World, kratos: _Kratos, caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    account = _account()
    await world.person(account)
    assert await world.sign_in.provide()
    ceremony, url = await world.begin()
    answer = world.provider.approve(url, account)
    assert (await world.step("provider-session", provider="discord", ceremony=ceremony,
                             **answer))[0] == 200
    await world.client.begin("another")  # Kratos complains of this one, so it is heard
    logs = await asyncio.to_thread(_docker, "logs", kratos.container)
    said = caplog.text + logs.stdout + logs.stderr
    assert "/oauth2/token" in caplog.text and "Ory Kratos" in logs.stderr
    for secret in (*answer.values(), *ceremony.split(".")[1:], account, world.token):
        assert secret not in said
