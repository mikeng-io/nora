"""`POST /v1/sign-in/app`: whom the step lets in to an app that Discord shows, and that it follows
an issuer nowhere but where a browser would be led. The issuer here is a script of Hydra's answers;
the real one is asked in the integration test."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nora.access import IdentityAccess
from nora.app.api import build_public_door
from nora.domain.authentication import App, DiscordApplication
from nora.domain.identity import Identifier
from nora.domain.managed import AccountState, ManagedAccount, ManagedPerson, PersonLifecycle
from nora.domain.management import Scope, ScopeKind
from nora.infra.ory import HydraClient
from nora.obs.metrics import Metrics
from nora.people import wire
from nora.people.app.managed_authority import AuthorityService
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import FakeBindingStore, FakeIdentityRegistry, FakeTopologySource
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.fakes import signed_discord_note

PORTAL = "https://portal.example"
KEY = Ed25519PrivateKey.generate()
APPLICATION, ACCOUNT = "100000000000000001", "200000000000000002"
APP = App("example-game", "Example Game", "https://game.example/enter",
          "https://game.example/enter/back?in=discord", timedelta(hours=1),
          DiscordApplication(APPLICATION, KEY.public_key().public_bytes_raw()))
PLAIN = App("example-wiki", "Example Wiki", "https://wiki.example/", "https://wiki.example/back")
UNIT = Scope(ScopeKind.UNIT, "unit")
REFUSED = (403, {"error": "refused"})
UNAVAILABLE = (503, {"error": "unavailable"})


@dataclass
class ScriptedHydra:
    """Hydra's three redirects and its admin side, for one client. `leads` changes where one of
    them points, and `during_login` happens while the issuer is told who is signed in."""

    app: App = APP
    leads: dict[str, str] = field(default_factory=dict)
    asked: dict[str, str] = field(default_factory=dict)
    seen: list[str] = field(default_factory=list)
    told: list[Any] = field(default_factory=list)
    client: dict[str, Any] = field(default_factory=dict)
    during_login: Any = None
    refuses_all: bool = False
    url: str = ""

    def _at(self, step: str, usual: str) -> str:
        return self.leads.get(step, usual).format(
            hydra=self.url, portal=PORTAL, usual=usual, state=self.asked.get("state", ""))

    async def public(self, request: web.Request) -> web.Response:
        if self.refuses_all:
            return web.Response(status=500)
        said = dict(request.query)
        step = ("app" if "consent_verifier" in said else
                "consent" if "login_verifier" in said else "login")
        self.seen.append(step)
        if step == "login":
            self.asked = said
        elif request.cookies.get("hydra") != {"consent": "1", "app": "2"}[step]:
            return web.Response(status=403)  # not the browser that was asked
        usual = {
            "login": f"{PORTAL}/sign-in/issuer/login?login_challenge=lc",
            "consent": f"{PORTAL}/sign-in/issuer/consent?consent_challenge=cc",
            "app": f"{self.app.redirect_url}&code=ory_ac_1.2&scope=openid&"
                   f"state={self.asked.get('state')}",
        }[step]
        answer = web.Response(status=302, headers={"Location": self._at(step, usual)})
        answer.set_cookie("hydra", {"login": "1", "consent": "2", "app": "3"}[step])
        return answer

    async def accept_login(self, request: web.Request) -> web.Response:
        self.told.append((await request.json())["subject"])
        if self.during_login is not None:
            await self.during_login()
        return web.json_response({"redirect_to": self._at(
            "after_login", f"{self.url}/oauth2/auth?login_verifier=lv")})

    async def consent(self, _request: web.Request) -> web.Response:
        return web.json_response({
            "consent_request_id": "c", "subject": self.told[0], "requested_scope": ["openid"],
            "request_url": f"{self.url}/oauth2/auth?{urlencode(self.asked)}",
            "client": {"client_id": self.app.client_id, "grant_types": ["authorization_code"],
                       "response_types": ["code"], "redirect_uris": [self.app.redirect_url],
                       "token_endpoint_auth_method": "none", "subject_type": "pairwise",
                       **self.client}})

    async def accept_consent(self, request: web.Request) -> web.Response:
        self.told.append((await request.json())["session"]["id_token"])
        return web.json_response({"redirect_to": self._at(
            "after_consent", f"{self.url}/oauth2/auth?consent_verifier=cv")})

    async def elsewhere(self, request: web.Request) -> web.Response:
        self.seen.append(f"elsewhere {request.path}")
        return web.Response(status=404)

    def serve(self) -> web.Application:
        app, admin = web.Application(), "/admin/oauth2/auth/requests"
        app.router.add_get("/oauth2/auth", self.public)
        app.router.add_put(f"{admin}/login/accept", self.accept_login)
        app.router.add_get(f"{admin}/consent", self.consent)
        app.router.add_put(f"{admin}/consent/accept", self.accept_consent)
        app.router.add_route("*", "/{tail:.*}", self.elsewhere)
        return app


@dataclass
class World:
    door: TestClient[Any, Any]
    hydra: ScriptedHydra
    bindings: FakeBindingStore
    registry: FakeIdentityRegistry
    topology: FakeTopologySource

    async def ask(
        self, headers: dict[str, str] | None = None, **changed: Any,
    ) -> tuple[int, dict[str, Any]]:
        async with self.door.post("/v1/sign-in/app", json=request(**changed),
                                  headers=headers) as resp:
            assert resp.headers["Cache-Control"] == "no-store"
            assert not {"Set-Cookie", "Access-Control-Allow-Origin"} & set(resp.headers)
            return resp.status, await resp.json()


def note(**said: Any) -> dict[str, str]:
    return signed_discord_note(KEY, **{
        "application_id": APPLICATION, "user_id": ACCOUNT, "created_at": int(time.time()), **said})


def request(**changed: Any) -> dict[str, Any]:
    whole = {"client_id": APP.client_id, "redirect_uri": APP.redirect_url, "scope": "openid",
             "nonce": "generated-nonce", "code_challenge": "c" * 43,
             "code_challenge_method": "S256", **note(), **changed}
    return {name: value for name, value in whole.items() if value is not None}


def _logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records
            if record.name == "nora.people.app_sign_in"]


@asynccontextmanager
async def _world(app: App = APP) -> AsyncIterator[World]:
    hydra = ScriptedHydra(app)
    bindings, registry = FakeBindingStore(), FakeIdentityRegistry()
    topology = FakeTopologySource(units={UNIT.id: "home"}, workspaces={"home"})
    async with TestClient(TestServer(hydra.serve())) as issuer:
        hydra.url = str(issuer.make_url("")).rstrip("/")
        await bindings.register(
            person=ManagedPerson("person_alpha", PersonLifecycle.ACTIVE, display_name="Alpha"),
            account=ManagedAccount(
                "account-1", "person_alpha", "discord",
                frozenset({Identifier("discord", "user_id", ACCOUNT)}), AccountState.BOUND))
        await registry.ensure_identity(external_id="person_alpha", traits={})
        await bindings.set_membership(
            person_id="person_alpha", scope=UNIT, member=True, source="test")
        client = HydraClient(issuer.session, hydra.url)
        services: Any = SimpleNamespace(
            bindings=bindings, registry=registry, access=IdentityAccess(
                bindings=bindings, topology=topology, registry=registry,
                authority=AuthorityService(
                    bindings, FakeStatementRecord(), FakeGrantStore(), topology)))
        door = build_public_door(
            routes=(), metrics=Metrics(), bindings=bindings, sessions=FakeSessionAuthority(),
            portal_origin=PORTAL, issuer=client, issuer_url=hydra.url, resource_url=PORTAL,
            fresh_proof_seconds=300, statements=FakeStatementRecord(),
            app_sign_in=wire.app_sign_in(services, client, apps=(app, PLAIN),
                                         issuer_url=hydra.url, portal_origin=PORTAL))
        async with TestClient(TestServer(door)) as asked:
            yield World(asked, hydra, bindings, registry, topology)


async def test_a_door_without_an_issuer_has_the_step_and_refuses() -> None:
    door = build_public_door(
        routes=(), metrics=Metrics(), bindings=FakeBindingStore(),
        sessions=FakeSessionAuthority(), portal_origin=PORTAL)
    async with TestClient(TestServer(door)) as asked:
        answer = await asked.post("/v1/sign-in/app", json=request())
        assert (answer.status, await answer.json()) == (403, {"error": "refused"})


async def test_the_holder_of_the_account_is_signed_in_with_the_apps_own_request() -> None:
    async with _world() as world:
        assert await world.ask() == (200, {"code": "ory_ac_1.2"})
        assert world.hydra.told == ["person_alpha", {"name": "Alpha"}]
        assert world.hydra.seen == ["login", "consent", "app"]
        first = world.hydra.asked
        assert {**first, "state": ""} == {
            "client_id": APP.client_id, "response_type": "code", "scope": "openid", "state": "",
            "redirect_uri": APP.redirect_url, "nonce": "generated-nonce",
            "code_challenge": "c" * 43, "code_challenge_method": "S256"}
        # The same note does again, on a walk that shares nothing with the first.
        assert (await world.ask())[0] == 200
        assert world.hydra.asked["state"] != first["state"]


@pytest.mark.parametrize("changed", [
    {"client_id": "example-nobody"},
    {"client_id": PLAIN.client_id, "redirect_uri": PLAIN.redirect_url},  # Discord shows it not
    {"redirect_uri": "https://game.example/enter/back"},
    {"redirect_uri": "https://evil.example/enter/back?in=discord"},
    signed_discord_note(Ed25519PrivateKey.generate(), application_id=APPLICATION,
                        user_id=ACCOUNT, created_at=int(time.time())),
    {"payload": "e30="},
    {"timestamp": "1"},
    note(application_id="100000000000000009"),
    note(user_id="200000000000000009"),
    note(created_at=int(time.time()) - 3700),
], ids=["unknown app", "no setting", "another way back", "another host", "forged", "altered",
        "another time", "another application", "unknown account", "too old"])
async def test_whatever_does_not_fit_is_refused_alike_and_the_issuer_is_never_asked(
    changed: dict[str, Any],
) -> None:
    async with _world() as world:
        assert await world.ask(**changed) == REFUSED
        assert (world.hydra.seen, world.hydra.told) == ([], [])


@pytest.mark.parametrize("changed", [
    {"scope": "openid profile"}, {"scope": None}, {"nonce": None}, {"nonce": "short"},
    {"code_challenge": "c" * 42}, {"code_challenge": f"{'c' * 42};"},
    {"code_challenge_method": "plain"}, {"code_challenge_method": None}, {"payload": None},
    {"timestamp": int(time.time())}, {"audience": "https://nora.example"},
    {"state": "generated-state"},
])
async def test_a_request_no_app_may_make_is_a_bad_one_whoever_sends_it(
    changed: dict[str, Any],
) -> None:
    async with _world() as world:
        assert await world.ask(**changed) == (400, {"error": "bad_request"})
        assert world.hydra.seen == []


@pytest.mark.parametrize("origin", [PORTAL, "https://game.example", "null"])
async def test_a_browser_is_refused_whatever_page_it_is_on(origin: str) -> None:
    async with _world() as world:
        assert (await world.ask({"Origin": origin}))[0] == 403
        assert world.hydra.seen == []
        assert (await world.ask())[0] == 200


async def test_who_nora_does_not_let_in_is_refused_and_who_cannot_be_told_is_unavailable(
) -> None:
    async with _world() as world:
        async def lives(lifecycle: PersonLifecycle) -> None:
            await world.bindings.set_lifecycle(person_id="person_alpha", lifecycle=lifecycle)

        await lives(PersonLifecycle.SUSPENDED)
        assert await world.ask() == REFUSED
        await lives(PersonLifecycle.ACTIVE)
        world.registry.identities["person_alpha"]["state"] = "inactive"
        assert await world.ask() == REFUSED
        world.registry.identities["person_alpha"]["state"] = "active"
        world.registry.down = True
        assert await world.ask() == UNAVAILABLE
        world.registry.down = False
        world.bindings.down = True
        assert await world.ask() == UNAVAILABLE
        world.bindings.down = False
        assert world.hydra.seen == []

        world.topology.down = True  # which unit the member list is of cannot be read
        assert await world.ask() == UNAVAILABLE
        world.topology.down = False
        assert (await world.ask())[0] == 200
        await world.bindings.set_membership(
            person_id="person_alpha", scope=UNIT, member=False, source="test")
        assert await world.ask() == REFUSED


async def test_an_account_that_was_unlinked_lets_nobody_in_though_the_person_is_a_member() -> None:
    async with _world() as world:
        account = world.bindings.accounts["account-1"]
        world.bindings.accounts["account-1"] = replace(account, state=AccountState.REVOKED)
        assert await world.ask() == REFUSED
        assert world.hydra.seen == []
        world.bindings.accounts["account-1"] = account
        assert (await world.ask())[0] == 200


@pytest.mark.parametrize("ending", ["suspended", "unlinked", "store away"])
async def test_who_holds_the_account_is_asked_again_before_the_app_is_told(ending: str) -> None:
    async with _world() as world:
        async def meanwhile() -> None:
            if ending == "suspended":
                await world.bindings.set_lifecycle(
                    person_id="person_alpha", lifecycle=PersonLifecycle.SUSPENDED)
            elif ending == "unlinked":
                account = world.bindings.accounts["account-1"]
                world.bindings.accounts["account-1"] = replace(
                    account, person_id="person_beta", revision=account.revision + 1)
                world.bindings.people["person_beta"] = ManagedPerson(
                    "person_beta", PersonLifecycle.ACTIVE)
                await world.registry.ensure_identity(external_id="person_beta", traits={})
            else:
                world.bindings.down = True

        world.hydra.during_login = meanwhile
        assert await world.ask() == (UNAVAILABLE if ending == "store away" else REFUSED)
        assert world.hydra.told == ["person_alpha"]  # and never a consent


@pytest.mark.parametrize("client", [
    {"client_id": "another"}, {"subject_type": "public"},
    {"grant_types": ["authorization_code", "refresh_token"]},
    {"redirect_uris": [APP.redirect_url, "https://game.example/other"]},
    {"grant_types": ["urn:ietf:params:oauth:grant-type:device_code"], "redirect_uris": []},
])
async def test_a_client_that_is_not_the_entry_is_refused_as_in_the_browser_and_logged(
    client: dict[str, Any], caplog: pytest.LogCaptureFixture,
) -> None:
    async with _world() as world:
        world.hydra.client = client
        assert await world.ask() == REFUSED
        assert world.hydra.told == ["person_alpha"]
    assert _logged(caplog) == ["sign-in to the app example-game is refused: its client at the "
                               "issuer is not what [api.apps] says"]


async def test_what_could_not_be_told_is_logged_by_the_app_and_a_refused_person_is_not(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with _world() as world:
        world.registry.down = True
        assert await world.ask() == UNAVAILABLE
        world.registry.down = False
        world.topology.down = True
        assert await world.ask() == UNAVAILABLE
        world.topology.down = False
        world.hydra.leads = {"login": "{portal}/sign-in/issuer/login"}
        assert await world.ask() == UNAVAILABLE
        world.hydra.refuses_all = True
        assert await world.ask() == UNAVAILABLE
        assert [line.partition(" is unavailable: ")[2] for line in _logged(caplog)] == [
            "holder-unread", "RuntimeError", "issuer-led-astray:login_challenge", "status:500"]
        caplog.clear()
        assert await world.ask(**note(user_id="200000000000000009")) == REFUSED
        assert await world.ask(client_id="example-nobody") == REFUSED
        assert _logged(caplog) == []


BACK = "https://game.example/enter/back?in=discord"


@pytest.mark.parametrize(("step", "leads_to"), [
    ("login", "{hydra}/sign-in/issuer/login?login_challenge=lc"),
    ("login", "{portal}/sign-in/issuer/error?error=invalid_client&login_challenge=lc"),
    ("login", "{portal}.evil.example/sign-in/issuer/login?login_challenge=lc"),
    ("login", "{portal}/sign-in/issuer/login?login_challenge=lc&login_challenge=other"),
    ("login", "{portal}/sign-in/issuer/login"),
    ("after_login", "{hydra}/evil?login_verifier=lv"),
    ("after_login", "{hydra}/oauth2/auth/../evil?login_verifier=lv"),
    ("after_login", "http://evil.example/oauth2/auth?login_verifier=lv"),
    ("consent", "{hydra}/evil?consent_challenge=cc"),
    ("consent", "{portal}/sign-in/issuer/login?login_challenge=lc"),
    ("after_consent", "{hydra}/evil?consent_verifier=cv"),
    ("app", "https://evil.example/enter/back?in=discord&code=c&state={state}"),
    ("app", "https://game.example/other?in=discord&code=c&state={state}"),
    ("app", "https://game.example/enter/back?code=c&state={state}"),
    ("app", BACK + "&code=c&state=another-state"),
    ("app", BACK + "&code=c&state={state}&state=another"),
    ("app", BACK + "&code=c"),
    ("app", BACK + "&code=c&code=d&state={state}"),
    ("app", BACK + "&error=server_error&state={state}"),
    ("app", BACK + "&state={state}&code=c#d"),
])
async def test_an_issuer_that_leads_elsewhere_is_unavailable_and_not_followed(
    step: str, leads_to: str, caplog: pytest.LogCaptureFixture,
) -> None:
    async with _world() as world:
        world.hydra.leads = {step: leads_to}
        assert await world.ask() == UNAVAILABLE
        assert not [seen for seen in world.hydra.seen if seen.startswith("elsewhere")]
    [said] = _logged(caplog)
    assert said.startswith("sign-in to the app example-game is unavailable: issuer-led-astray:")
    assert "evil" not in said and "=" not in said


async def test_an_issuer_too_slow_for_the_whole_way_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    async def for_ever() -> None:
        await asyncio.Event().wait()

    async with _world() as world:
        monkeypatch.setattr("nora.people.app.app_sign_in.WALK_SECONDS", 0.05)
        world.hydra.during_login = for_ever
        assert await world.ask() == UNAVAILABLE
    assert _logged(caplog) == ["sign-in to the app example-game is unavailable: issuer-slow"]


async def test_nothing_of_a_sign_in_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("DEBUG", logger="nora")
    async with _world() as world:
        given = note()
        assert (await world.ask(**given))[0] == 200
        world.registry.down = True
        assert await world.ask(**given) == UNAVAILABLE
    said = "\n".join(record.getMessage() for record in caplog.records)
    assert not [secret for secret in (
        ACCOUNT, "person_alpha", "ory_ac_1", *given.values()) if secret in said], said
