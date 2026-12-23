"""Integration: signing in with Discord through the real public door, against the real pinned
Kratos v26.2.0 on `deploy/ory`'s configuration, with a stand-in for the provider.

Kratos is given `providers.example.yaml` as an installation is, with the provider's addresses
changed to the stand-in's. One Kratos serves the file; each test admits its own people.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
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
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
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
    free_port,
    provider_stand_in,
)

pytestmark = pytest.mark.integration

ORY = Path(__file__).resolve().parents[2] / "deploy" / "ory" / "kratos"
ORIGIN = "https://portal.example"  # the one that providers.example.yaml names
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


def _merged(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """As Kratos merges its configuration files."""
    return {**base, **{
        key: _merged(base[key], value)
        if isinstance(value, dict) and isinstance(base.get(key), dict) else value
        for key, value in over.items()}}


@pytest.fixture(scope="module")
def kratos(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Kratos]:
    port, folder = free_port(), tmp_path_factory.mktemp("kratos")
    folder.chmod(0o755)  # Kratos runs as its own user, and pytest's own folders are private
    shutil.copy(ORY / "identity.schema.json", folder)
    config = _merged(yaml.safe_load((ORY / "kratos.dev.yaml").read_text()),
                     yaml.safe_load((ORY / "providers.example.yaml").read_text()))
    oidc = config["selfservice"]["methods"]["oidc"]["config"]
    [shipped] = oidc["providers"]
    oidc["providers"] = [
        {**shipped, "provider": "generic", "scope": ["openid"], "client_id": CLIENT_ID,
         "client_secret": CLIENT_SECRET, "issuer_url": f"http://host.docker.internal:{port}"},
        {**shipped, "id": "as-shipped"},
    ]
    (folder / "kratos.dev.yaml").write_text(yaml.safe_dump(config))
    with kratos_service(folder) as served:
        yield _Kratos(served.public_url, served.admin_url, served.container, port)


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
                provider_stand_in(kratos.provider_port) as provider):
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
                         KratosProviderClient(http, kratos.public_url, kratos.admin_url), provider)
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
    assert asked["redirect_uri"] == [f"{ORIGIN}/self-service/methods/oidc/callback/discord"]
    assert asked["code_challenge_method"] == ["S256"]


async def test_the_shipped_example_sends_the_browser_to_discord(world: _World) -> None:
    _, flow = await world.client.begin("as-shipped")
    assert flow is not None
    parts = urlsplit(flow.url)
    assert (parts.hostname, parse_qs(parts.query)["scope"]) == ("discord.com", ["identify"])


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


async def test_a_ceremony_made_to_fit_a_foreign_state_opens_nothing(world: _World) -> None:
    account = _account()
    await world.person(account)
    assert await world.sign_in.provide()
    ceremony, url = await world.begin()
    answer = world.provider.approve(url, account)
    other, _ = await world.begin()
    fitted = ".".join((*other.split(".")[:2], ceremony.split(".")[2]))
    assert await world.step("provider-session", provider="discord", ceremony=fitted,
                            **answer) == REFUSED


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
        ceremony = ".".join(("a", "b", "0" * 64))
        assert await world.step("provider-session", provider="discord", ceremony=ceremony,
                                code="c", state="s") == REFUSED


async def test_a_token_meant_for_another_client_is_a_fault_and_opens_nothing(
    world: _World,
) -> None:
    account = _account()
    name = await world.person(account)
    assert await world.sign_in.provide()
    world.provider.audience = "another-client"
    assert await world.as_account(account) == UNAVAILABLE
    assert await world.sessions(name) == 0


async def test_an_identity_nora_did_not_admit_is_refused_and_keeps_no_session(
    world: _World,
) -> None:
    account = _account()
    async with world.http.post(f"{world.admin.admin_url}/admin/identities", json={
        "schema_id": "nora_identity", "traits": {},
        "credentials": {"oidc": {"config": {"providers": [
            {"provider": "discord", "subject": account}]}}},
    }) as resp:
        identity = (await resp.json())["id"]
    assert await world.as_account(account) == REFUSED
    _, held = await world.admin.list_sessions(kratos_identity_id=identity, active=True)
    assert held == ()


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


async def test_an_account_changed_after_the_sign_in_keeps_no_session(world: _World) -> None:
    account = _account()
    name = await world.person(account, _account())
    assert await world.sign_in.provide()
    finish = world.client.finish

    class _ChangedMeanwhile(KratosProviderClient):
        async def finish(self, provider: str, **answer: Any) -> Any:
            opened = await finish(provider, **answer)
            changed = await self.set_accounts(name, frozenset({("discord", _account())}))
            assert changed.status.value == "complete"
            return opened

    world.sign_in._authority = _ChangedMeanwhile(
        world.http, world.client.public_url, world.client.admin_url)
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
    assert [held[name] for name in names] == [
        frozenset({("discord", account)}) for account in accounts]

    for account in accounts:
        await world.bindings.revoke_binding(account=_discord(account))
    assert await world.sign_in.provide()
    _, held = await world.client.all_accounts()
    assert held is not None and not set(names) & set(held)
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
    await world.client.begin("as-shipped")  # Kratos warns of this one, so it is heard
    logs = await asyncio.to_thread(_docker, "logs", kratos.container)
    said = caplog.text + logs.stdout + logs.stderr
    assert "POST /token" in caplog.text and "Ory Kratos" in logs.stderr
    for secret in (*answer.values(), *ceremony.split(".")[1:], account, world.token):
        assert secret not in said
