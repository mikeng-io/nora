"""Integration: client sign-ins against the real pinned Hydra and Kratos and the real public
door. The test plays the person's browser: it carries the Kratos session cookie, follows
Hydra's redirects and posts each hand-off as the portal's pages would."""

# OAuth client fields such as `token_endpoint_auth_method` read to S106 as passwords.
# ruff: noqa: S106

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import stat
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import aiohttp
import pytest
from yarl import URL

from nora.access import IdentityAccess
from nora.app.api import build_public_door, public_operations, public_routes
from nora.clients import run_get, run_login, run_logout, signed_in_token
from nora.clients.issuer import unregister
from nora.clients.login import COMMAND_LINE_SIGN_INS as KEPT
from nora.domain.api import SESSION_COOKIE_NAME
from nora.domain.authentication import App
from nora.domain.identity import Identifier
from nora.domain.managed import OutcomeStatus, PersonLifecycle
from nora.domain.management import (
    Actor,
    ActorKind,
    LifecycleAction,
    LinkSide,
    Operation,
    Scope,
    ScopeKind,
    Target,
    TargetKind,
)
from nora.infra.ory import HydraClient, KratosClient, KratosPublicClient
from nora.infra.ory.hydra import APPROVAL_MARK
from nora.obs.health import serve
from nora.obs.metrics import Metrics
from nora.people import KratosSessionAuthority, wire
from nora.people.adapters.kratos_registry import KratosIdentityRegistry
from nora.people.app.managed import ManagedServices
from nora.people.app.managed_authority import AuthorityService
from nora.testing.grant_store import fake_access
from nora.testing.managed import FakeBindingStore, FakeLinkRequests, FakeTopologySource
from nora.testing.proof_authority import FakeProofAuthority
from nora.testing.statement_record import FakeStatementRecord
from tests.integration.managed_ory import _docker, hydra_service, kratos_service
from tests.integration.test_person_caller_ory import (
    _create_identity_with_password,
    _enroll_totp,
    _mint_session,
    _register_binding,
    _write_test_kratos_config,
)
from tests.integration.test_public_door_process_ory import paused
from tests.ports import lease_port
from tests.unit.test_link_publication import NOW as LINK_NOW
from tests.unit.test_link_publication import _approve as approve_link
from tests.unit.test_link_publication import _requested as request_link

pytestmark = pytest.mark.integration

PORTAL = "https://portal.example"
MEMBER_OF = Scope(ScopeKind.UNIT, "unit")
ROOM_OF_IT = Scope(ScopeKind.ROOM, "room")
HAND_OFF = "/v1/sign-in/issuer"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"



class _Browser:
    """One person's browser: Hydra's own cookies in a jar, Nora's session cookie by hand
    (a `__Host-` cookie is never stored by a jar over plain http)."""

    def __init__(self, http: aiohttp.ClientSession, door: str, session_token: str) -> None:
        self.http, self.door, self.token = http, door, session_token

    async def follow(self, url: str, param: str) -> str:
        async with self.http.get(URL(url, encoded=True), allow_redirects=False) as resp:
            assert resp.status in (302, 303), await resp.text()
            return parse_qs(urlsplit(resp.headers["Location"]).query)[param][0]

    async def post(self, step: str, body: dict[str, Any], *, origin: str | None = PORTAL,
                   bearer: bool = False) -> tuple[int, dict[str, Any]]:
        headers = {"Origin": origin} if origin else {}
        if bearer:
            headers["Authorization"] = f"Bearer {self.token}"
        else:
            headers["Cookie"] = f"{SESSION_COOKIE_NAME}={self.token}"
        async with self.http.post(f"{self.door}{HAND_OFF}/{step}", json=body,
                                  headers=headers) as resp:
            return resp.status, await resp.json()

    async def to_consent(self, verify_url: str, user_code: str) -> str:
        """Type the code, answer who is signed in, and arrive at the consent challenge."""
        device = await self.follow(verify_url, "device_challenge")
        status, code = await self.post("code", {"challenge": device, "user_code": user_code})
        assert status == 200, code
        return await self.login_to_consent(code["redirect_to"])

    async def login_to_consent(self, url: str) -> str:
        login = await self.follow(url, "login_challenge")
        status, answered = await self.post("login", {"challenge": login})
        assert status == 200, answered
        return await self.follow(answered["redirect_to"], "consent_challenge")


@dataclass
class _World:
    http: aiohttp.ClientSession
    bindings: FakeBindingStore
    server: str
    hydra: Any
    alpha: _Browser
    beta: _Browser
    stale: _Browser  # alpha, at a door where a proof is fresh for one millisecond
    kratos_url: str
    registry: KratosIdentityRegistry
    topology: FakeTopologySource
    in_a_unit: Callable[[str], Awaitable[bool]]
    sessions: KratosSessionAuthority

    async def status_with(self, credential: str) -> int:
        async with self.http.get(f"{self.server}/v1/management/identities",
                                 headers={"Authorization": f"Bearer {credential}"}) as resp:
            return resp.status

    async def register(self, **client: Any) -> dict[str, Any]:
        async with self.http.post(f"{self.hydra.public_url}/oauth2/register",
                                  json={"audience": [self.server], **client}) as resp:
            assert resp.status == 201, await resp.text()
            body: dict[str, Any] = await resp.json()
            return body

    async def device(self, client_id: str, scope: str = "offline_access") -> dict[str, Any]:
        async with self.http.post(f"{self.hydra.public_url}/oauth2/device/auth", data={
                "client_id": client_id, "scope": scope, "audience": self.server}) as resp:
            assert resp.status == 200, await resp.text()
            body: dict[str, Any] = await resp.json()
            return body

    async def poll(self, client_id: str, device_code: str) -> dict[str, Any]:
        async with self.http.post(f"{self.hydra.public_url}/oauth2/token", data={
                "grant_type": DEVICE_GRANT, "device_code": device_code,
                "client_id": client_id}) as resp:
            body: dict[str, Any] = await resp.json()
            return body

    async def introspect(self, token: str) -> dict[str, Any]:
        async with self.http.post(f"{self.hydra.admin_url}/admin/oauth2/introspect",
                                  data={"token": token}) as resp:
            body: dict[str, Any] = await resp.json()
            return body


@asynccontextmanager
async def _world(tmp_path: Path, apps: tuple[App, ...] = (), *, portal: str = PORTAL,
                 told: dict[str, str] | None = None, hydra_config: Path | None = None,
                 routes: tuple[Any, ...] = (), host: str = "127.0.0.1",
                 operations: tuple[Any, ...] = ()) -> AsyncIterator[_World]:
    """`told` is what a release tells Hydra; `routes` and `operations` are served beside Nora's."""
    cfg_dir = tmp_path / "kratos-cfg"
    _write_test_kratos_config(cfg_dir)
    with kratos_service(config_dir=cfg_dir) as kratos, hydra_service(
            told, hydra_config) as hydra:
        bindings = FakeBindingStore()
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as http:
            for person, name in (("person_alpha", "alpha"), ("person_beta", "beta")):
                kratos_id = await _create_identity_with_password(
                    http, admin_url=kratos.admin_url, external_id=person, username=name)
                await _register_binding(bindings, person_id=person,
                                        kratos_identity_id=kratos_id, account_val=f"d-{name}")
                await bindings.set_membership(
                    person_id=person, scope=MEMBER_OF, member=True, source="test")
            alpha, _ = await _mint_session(http, public_url=kratos.public_url, username="alpha")
            beta, _ = await _mint_session(http, public_url=kratos.public_url, username="beta")
            sessions = KratosSessionAuthority(public=KratosPublicClient(http, kratos.public_url),
                                              admin=KratosClient(http, kratos.admin_url))
            port, stale_port = lease_port(), lease_port()
            server = f"http://127.0.0.1:{port}"

            issuer = HydraClient(http, hydra.admin_url)
            topology = FakeTopologySource(rooms={ROOM_OF_IT.id: MEMBER_OF.id},
                                          units={MEMBER_OF.id})
            registry = KratosIdentityRegistry(KratosClient(http, kratos.admin_url))
            access = IdentityAccess(
                bindings=bindings, topology=topology,
                authority=AuthorityService(
                    bindings, *fake_access(), topology))

            issuer_url = (told or {}).get("URLS_SELF_ISSUER", hydra.public_url)
            people: Any = SimpleNamespace(bindings=bindings, registry=registry, access=access)

            def door(fresh_seconds: float) -> Any:
                return build_public_door(
                    routes=(*routes, *public_routes(
                        bindings=bindings, sessions=sessions, issuer=issuer)),
                    operations=(*operations, *public_operations(
                        bindings=bindings, sessions=sessions, issuer=issuer,
                        statements=FakeStatementRecord(), fresh_proof_seconds=fresh_seconds)),
                    metrics=Metrics(), bindings=bindings, sessions=sessions,
                    portal_origin=portal, issuer=issuer, apps=apps,
                    in_a_unit=access.in_a_unit,
                    issuer_url=issuer_url, resource_url=server,
                    app_sign_in=wire.app_sign_in(people, issuer, apps=apps, issuer_url=issuer_url,
                                                 portal_origin=portal),
                    fresh_proof_seconds=fresh_seconds, statements=FakeStatementRecord())

            runners = [await serve(door(300), port, host=host),
                       await serve(door(5.001), stale_port, host="127.0.0.1")]
            try:
                yield _World(http, bindings, server, hydra, _Browser(http, server, alpha),
                             _Browser(http, server, beta),
                             _Browser(http, f"http://127.0.0.1:{stale_port}", alpha),
                             kratos.public_url,
                             registry, topology, access.in_a_unit, sessions)
            finally:
                for runner in runners:
                    await runner.cleanup()


async def _code_from(output: io.StringIO) -> tuple[str, str]:
    url = ""
    for _ in range(200):
        for line in output.getvalue().splitlines():
            if line.startswith("Open "):
                url = line.split()[1]
            if line.startswith("and type this code: "):
                return url, line.rsplit(" ", 1)[1]
        await asyncio.sleep(0.05)
    raise AssertionError(f"nora login showed no code: {output.getvalue()!r}")


async def _approve(world: _World, consent: str, **named: Any) -> None:
    status, shown = await world.alpha.post("consent", {"challenge": consent})
    assert status == 200, shown
    decision = {"challenge": consent, "client_id": shown["client"]["id"], "approve": True,
                **named}
    status, approved = await world.alpha.post("decision", decision)
    assert status == 200, approved
    async with world.http.get(approved["redirect_to"], allow_redirects=False) as done:
        assert done.status in (302, 303)
        assert urlsplit(done.headers["Location"]).path == "/sign-in/issuer/approved"


async def _nora_login(world: _World) -> None:
    output = io.StringIO()
    login = asyncio.create_task(asyncio.to_thread(
        run_login, server=world.server, stderr=output, sleep=lambda _s: time.sleep(0.2)))
    consent = await world.alpha.to_consent(*await _code_from(output))
    await _approve(world, consent)
    assert await login == 0, output.getvalue()


async def test_a_person_signs_the_command_line_in_from_the_browser_and_out_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NORA_SIGN_IN_DIR", str(tmp_path / "sign-ins"))
    async with _world(tmp_path) as world:
        alpha, beta = world.alpha, world.beta
        output = io.StringIO()
        login = asyncio.create_task(asyncio.to_thread(
            run_login, server=world.server, stderr=output, sleep=lambda _s: time.sleep(0.2)))
        verify_url, user_code = await _code_from(output)
        device = await alpha.follow(verify_url, "device_challenge")
        wrong = {"challenge": device, "user_code": "WRONG123"}
        assert (await alpha.post("code", wrong))[0] == 403
        status, code = await alpha.post("code", {"challenge": device, "user_code": user_code})
        assert status == 200, code
        login_challenge = await alpha.follow(code["redirect_to"], "login_challenge")
        # Hydra is told only who the browser's own session proves.
        assert (await alpha.post("login", {"challenge": login_challenge}, bearer=True))[0] == 401
        status, answered = await alpha.post("login", {"challenge": login_challenge})
        assert status == 200, answered
        consent = await alpha.follow(answered["redirect_to"], "consent_challenge")

        # Another person cannot see or approve alpha's waiting sign-in.
        assert await beta.post("consent", {"challenge": consent}) == (403, {"error": "refused"})
        status, shown = await alpha.post("consent", {"challenge": consent})
        assert status == 200 and shown["client"]["name"] == "nora command line"
        decision = {"challenge": consent, "client_id": shown["client"]["id"], "approve": True}
        assert (await beta.post("decision", decision))[0] == 403
        assert (await alpha.post("decision", decision, origin=None))[0] == 403
        assert (await alpha.post("decision", decision, origin="https://evil.example"))[0] == 403
        assert (await alpha.post("decision", {**decision, "client_id": "another"}))[0] == 403
        # This door takes no codes, so it names none.
        assert await world.stale.post("decision", decision) == (
            403, {"error": "fresh_proof_required", "step": "sign_in", "steps": []})
        status, approved = await alpha.post("decision", decision)
        assert status == 200, approved
        async with world.http.get(approved["redirect_to"], allow_redirects=False) as done:
            assert done.status in (302, 303)
        assert await login == 0, output.getvalue()

        kept = KEPT.file_for(world.server)
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600
        token, why, _ = signed_in_token(world.server)
        assert token is not None and token.startswith("ory_at_") and why is None
        assert (await world.introspect(token))["scope"] == "offline_access"
        read_out, read_err = io.StringIO(), io.StringIO()
        assert await asyncio.to_thread(
            run_get, base_url=world.server, token=token, collection="identities",
            stdout=read_out, stderr=read_err, signed_in=True) == 0
        assert "person_alpha" in read_out.getvalue()
        assert "this device's sign-in" in read_err.getvalue()

        assert await world.status_with(token) == 200

        # Signed in already: a second login is refused and leaves the first untouched.
        before = kept.read_bytes()
        assert run_login(server=world.server, stderr=io.StringIO()) == 2
        assert kept.read_bytes() == before

        # Two renewals at once both succeed and the device stays signed in.
        record = json.loads(kept.read_text())
        kept.write_text(json.dumps({**record, "expires_at": 0}))
        renewed = await asyncio.gather(*(asyncio.to_thread(signed_in_token, world.server)
                                         for _ in range(4)))
        assert all(found is not None for found, _, _ in renewed), renewed
        latest = signed_in_token(world.server)[0]
        assert latest is not None and await world.status_with(latest) == 200

        kept.chmod(0o644)  # a sign-in someone else can read is refused, never used
        assert signed_in_token(world.server)[0] is None
        kept.chmod(0o600)

        out = io.StringIO()
        assert await asyncio.to_thread(run_logout, server=world.server, stderr=out) == 0, \
            out.getvalue()
        assert not kept.exists()
        assert await world.status_with(latest) == 401

        # A registration already removed, or a refused registration token, is answered alike:
        # success is not claimed, and nothing is kept that would stop the next login.
        for already_removed in (True, False):
            await _nora_login(world)
            record = json.loads(kept.read_text())
            if already_removed:
                assert unregister(record, 10) == 204
            else:
                kept.write_text(json.dumps({**record, "registration_access_token": "invented"}))
            out = io.StringIO()
            assert await asyncio.to_thread(run_logout, server=world.server, stderr=out) == 3
            assert "may still be live" in out.getvalue() and not kept.exists()

        await _nora_login(world)
        # A suspension ends it for good: reinstating the person does not bring it back.
        held = signed_in_token(world.server)[0]
        assert held is not None and await world.status_with(held) == 200
        for lifecycle in (PersonLifecycle.SUSPENDED, PersonLifecycle.ACTIVE):
            await world.bindings.set_lifecycle(person_id="person_alpha", lifecycle=lifecycle)
            assert await world.status_with(held) == 401

        # An issuer that cannot answer is unavailable, never «not signed in».
        assert await world.status_with("ory_at_invented") == 401
        _docker("stop", world.hydra.container)
        assert await world.status_with("ory_at_invented") == 503
        out = io.StringIO()
        assert await asyncio.to_thread(run_logout, server=world.server, stderr=out) == 3
        assert "again" in out.getvalue() and kept.exists()


async def test_an_old_session_with_a_second_factor_is_asked_for_that_factor(
    tmp_path: Path,
) -> None:
    # Kratos refuses its API flows to a client that sends the browser's cookies.
    async with _world(tmp_path) as world, aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar()) as kratos:
        client = await world.register(
            client_name="nora command line", grant_types=[DEVICE_GRANT, "refresh_token"],
            token_endpoint_auth_method="none", scope="offline_access")
        flow = await world.device(client["client_id"])
        consent = await world.alpha.to_consent(flow["verification_uri"], flow["user_code"])
        await _enroll_totp(kratos, public_url=world.kratos_url, token=world.alpha.token)
        decision = {"challenge": consent, "client_id": client["client_id"], "approve": True}
        await asyncio.sleep(0.2)  # a container's clock may run some milliseconds ahead
        assert await world.stale.post("decision", decision) == (
            403, {"error": "fresh_proof_required", "step": "second_factor",
                  "steps": ["second_factor"]})
        waiting = await world.poll(client["client_id"], flow["device_code"])
        assert waiting["error"] == "authorization_pending"
        # The factor was used moments ago, so the ordinary door takes it as fresh.
        assert (await world.alpha.post("decision", decision))[0] == 200


async def test_only_a_command_line_a_person_approved_speaks_for_them(tmp_path: Path) -> None:
    async with _world(tmp_path) as world:
        # A client that names itself the command line but redirects elsewhere is not one.
        posing = await world.register(
            client_name="nora command line", grant_types=["authorization_code", "refresh_token"],
            response_types=["code"], redirect_uris=["http://127.0.0.1:9/cb"],
            token_endpoint_auth_method="none", scope="offline_access")
        query = urlencode({"client_id": posing["client_id"], "response_type": "code",
                           "redirect_uri": "http://127.0.0.1:9/cb", "scope": "offline_access",
                           "state": "state-0123456789", "audience": world.server})
        consent = await world.alpha.login_to_consent(
            f"{world.hydra.public_url}/oauth2/auth?{query}")
        assert await world.alpha.post("consent", {"challenge": consent}) == (
            403, {"error": "refused"})
        decision = {"challenge": consent, "client_id": posing["client_id"], "approve": True}
        assert (await world.alpha.post("decision", decision))[0] == 403

        # A device client that sets its own token lifetimes is not approvable either.
        long_lived = await world.register(
            client_name="nora command line", grant_types=[DEVICE_GRANT, "refresh_token"],
            token_endpoint_auth_method="none", scope="offline_access",
            device_authorization_grant_access_token_lifespan="8760h")
        flow = await world.device(long_lived["client_id"])
        consent = await world.alpha.to_consent(flow["verification_uri"], flow["user_code"])
        assert (await world.alpha.post("decision", {
            "challenge": consent, "client_id": long_lived["client_id"], "approve": True}))[0] == 403

        # An approval grants only the command line's own scope, whatever was asked.
        greedy = await world.register(
            client_name="nora command line", grant_types=[DEVICE_GRANT, "refresh_token"],
            token_endpoint_auth_method="none", scope="offline_access openid")
        flow = await world.device(greedy["client_id"], scope="offline_access openid")
        await _approve(world, await world.alpha.to_consent(flow["verification_uri"],
                                                          flow["user_code"]))
        tokens = await world.poll(greedy["client_id"], flow["device_code"])
        assert (await world.introspect(tokens["access_token"]))["scope"] == "offline_access"
        assert await world.status_with(tokens["access_token"]) == 200

        # A client that lengthens its own lifetimes after approval gets tokens the door refuses.
        async with world.http.put(
                greedy["registration_client_uri"],
                headers={"Authorization": f"Bearer {greedy['registration_access_token']}"},
                json={"client_name": "nora command line", "audience": [world.server],
                      "grant_types": [DEVICE_GRANT, "refresh_token"],
                      "token_endpoint_auth_method": "none", "scope": "offline_access openid",
                      "refresh_token_grant_access_token_lifespan": "8760h"}) as resp:
            assert resp.status == 200, await resp.text()
        async with world.http.post(f"{world.hydra.public_url}/oauth2/token", data={
                "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                "client_id": greedy["client_id"]}) as resp:
            assert resp.status == 200, await resp.text()
            lengthened = (await resp.json())["access_token"]
        seen = await world.introspect(lengthened)
        assert seen["exp"] - seen["iat"] > 3600 and seen["ext"][APPROVAL_MARK]["kinds"] == "all"
        assert await world.status_with(lengthened) == 401

        # A consent no person gave through Nora carries no mark, whatever its audience.
        unmarked = await world.register(
            client_name="nora command line", grant_types=[DEVICE_GRANT],
            token_endpoint_auth_method="none", scope="offline_access")
        flow = await world.device(unmarked["client_id"])
        consent = await world.alpha.to_consent(flow["verification_uri"], flow["user_code"])
        async with world.http.put(
                f"{world.hydra.admin_url}/admin/oauth2/auth/requests/consent/accept",
                params={"consent_challenge": consent},
                json={"grant_access_token_audience": [world.server]}) as resp:
            accepted = await resp.json()
        async with world.http.get(accepted["redirect_to"], allow_redirects=False):
            pass
        tokens = await world.poll(unmarked["client_id"], flow["device_code"])
        assert world.server in (await world.introspect(tokens["access_token"]))["aud"]
        assert await world.status_with(tokens["access_token"]) == 401

        # A client's own token speaks for nobody, even one whose id names a person.
        machine = await world.register(
            client_name="machine", grant_types=["client_credentials"],
            token_endpoint_auth_method="client_secret_post")
        await _register_binding(world.bindings, person_id=machine["client_id"],
                                kratos_identity_id="k-machine", account_val="d-machine")
        async with world.http.post(f"{world.hydra.public_url}/oauth2/token", data={
                "grant_type": "client_credentials", "client_id": machine["client_id"],
                "client_secret": machine["client_secret"], "audience": world.server}) as resp:
            assert resp.status == 200, await resp.text()
            own = (await resp.json())["access_token"]
        assert await world.status_with(own) == 401

        # A token approved for another audience, even with Nora's mark, is not for this door.
        elsewhere = await world.register(
            client_name="elsewhere", grant_types=[DEVICE_GRANT],
            token_endpoint_auth_method="none", audience=[world.server, "https://other.example"])
        async with world.http.post(f"{world.hydra.public_url}/oauth2/device/auth", data={
                "client_id": elsewhere["client_id"],
                "audience": "https://other.example"}) as resp:
            flow = await resp.json()
        consent = await world.alpha.to_consent(flow["verification_uri"], flow["user_code"])
        async with world.http.put(
                f"{world.hydra.admin_url}/admin/oauth2/auth/requests/consent/accept",
                params={"consent_challenge": consent},
                json={"grant_access_token_audience": ["https://other.example"],
                      "session": {"access_token": {APPROVAL_MARK: {
                          "sign_in": "elsewhere", "name": "elsewhere", "ended": 0,
                          "kinds": "all", "client_class": "command_line"}}}}) as resp:
            accepted = await resp.json()
        async with world.http.get(accepted["redirect_to"], allow_redirects=False):
            pass
        tokens = await world.poll(elsewhere["client_id"], flow["device_code"])
        assert await world.status_with(tokens["access_token"]) == 401


BACK = "http://127.0.0.1:9/cb"
VERIFIER = "generated-verifier-" + "0123456789" * 4
S256 = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


async def _model(world: _World, **changed: Any) -> dict[str, Any]:
    """An outside model's registration, as an MCP client makes it: it knows no `audience`."""
    return await world.register(**{
        "client_name": "Nora herself", "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "redirect_uris": [BACK], "audience": [],
        "token_endpoint_auth_method": "none", "scope": "offline_access files.publish", **changed})


def _asks(world: _World, client: dict[str, Any], **changed: str) -> str:
    return f"{world.hydra.public_url}/oauth2/auth?" + urlencode({
        "client_id": client["client_id"], "response_type": "code", "redirect_uri": BACK,
        "scope": "offline_access files.publish", "state": "state-0123456789",
        "resource": f"{world.server}/", "code_challenge": S256, "code_challenge_method": "S256",
        **changed})


async def test_a_person_lets_an_outside_model_in_and_it_reaches_nothing_not_opened_to_it(
    tmp_path: Path,
) -> None:
    async with _world(tmp_path) as world:
        client = await _model(world)
        consent = await world.alpha.login_to_consent(_asks(world, client))
        assert await world.alpha.post("consent", {"challenge": consent}) == (200, {
            "client": {"id": client["client_id"], "name": "Nora herself"}, "client_class": "mcp",
            "return_host": "127.0.0.1:9", "kinds": [],
            "scopes": ["offline_access", "files.publish"]})
        decision = {"challenge": consent, "client_id": client["client_id"], "approve": True}
        assert await world.alpha.post(
            "decision", {**decision, "kinds": ["management.turn_off_recognition"]}) == (
            403, {"error": "refused"})
        status, approved = await world.alpha.post("decision", decision)
        assert status == 200, approved
        code = await world.alpha.follow(approved["redirect_to"], "code")
        async with world.http.post(f"{world.hydra.public_url}/oauth2/token", data={
                "grant_type": "authorization_code", "code": code, "redirect_uri": BACK,
                "client_id": client["client_id"], "code_verifier": VERIFIER}) as resp:
            assert resp.status == 200, await resp.text()
            given = await resp.json()
        token = given["access_token"]
        seen = await world.introspect(token)
        assert (seen["active"], seen["aud"], seen["ext"][APPROVAL_MARK]["client_class"],
                seen["ext"][APPROVAL_MARK]["kinds"]) == (True, [world.server], "mcp", [])
        assert await world.status_with(token) == 404  # known to the door, unlike an unknown token
        [listed] = await _own_sign_ins(world)
        assert (listed["claimed_name"], listed["kinds"]) == ("Nora herself", [])

        # It named Nora by `resource` and is registered for no audience of its own, and still its
        # token renews, for the same Nora and by the same approval.
        async with world.http.post(f"{world.hydra.public_url}/oauth2/token", data={
                "grant_type": "refresh_token", "refresh_token": given["refresh_token"],
                "client_id": client["client_id"]}) as resp:
            assert resp.status == 200, await resp.text()
            renewed = (await resp.json())["access_token"]
        again = await world.introspect(renewed)
        assert renewed != token and (again["active"], again["aud"], again["ext"]) == (
            True, [world.server], seen["ext"])
        assert await world.status_with(renewed) == 404


async def test_no_client_of_two_grants_and_no_way_back_smuggled_in_is_approvable(
    tmp_path: Path,
) -> None:
    async with _world(tmp_path) as world:
        async def refused(consent: str) -> None:
            assert await world.alpha.post("consent", {"challenge": consent}) == (
                403, {"error": "refused"})
            async with world.http.get(
                    f"{world.hydra.admin_url}/admin/oauth2/auth/requests/consent",
                    params={"consent_challenge": consent}) as resp:
                client = (await resp.json())["client"]["client_id"]
            for step in ({}, {"kinds": []}):
                assert (await world.alpha.post("decision", {
                    "challenge": consent, "client_id": client, "approve": True, **step}))[0] == 403

        both = await _model(world, audience=[world.server], grant_types=[
            "authorization_code", DEVICE_GRANT, "refresh_token"])
        await refused(await world.alpha.login_to_consent(_asks(world, both)))
        flow = await world.device(both["client_id"])
        await refused(await world.alpha.to_consent(flow["verification_uri"], flow["user_code"]))
        # A code without its proof key, and one asked for by a client with a way back to anywhere.
        plain = await _model(world)
        bare = _asks(world, plain).partition("&code_challenge=")[0]
        await refused(await world.alpha.login_to_consent(bare))

        # A true command line, whose link somebody else wrote: the issuer passes on what it held.
        line = await world.register(
            client_name="nora command line", grant_types=[DEVICE_GRANT, "refresh_token"],
            token_endpoint_auth_method="none", scope="offline_access")
        for smuggled in ("redirect_uri=https%3A%2F%2Fevil.example%2Fcb", "request=e30.e30."):
            flow = await world.device(line["client_id"])
            await refused(await world.alpha.to_consent(
                f"{flow['verification_uri']}?{smuggled}", flow["user_code"]))
        flow = await world.device(line["client_id"])
        await _approve(world, await world.alpha.to_consent(
            flow["verification_uri"], flow["user_code"]))


async def _signed_in(world: _World, **named: Any) -> tuple[str, dict[str, Any]]:
    """The token of a new command line alpha approved, and its registration."""
    client = await world.register(
        client_name="nora command line", grant_types=[DEVICE_GRANT, "refresh_token"],
        token_endpoint_auth_method="none", scope="offline_access")
    flow = await world.device(client["client_id"])
    await _approve(world, await world.alpha.to_consent(
        flow["verification_uri"], flow["user_code"]), **named)
    token: str = (await world.poll(client["client_id"], flow["device_code"]))["access_token"]
    return token, client


async def test_a_person_sees_the_clients_they_approved_and_ends_one(tmp_path: Path) -> None:
    async with _world(tmp_path) as world:
        async def read(token: str) -> list[dict[str, Any]]:
            async with world.http.get(f"{world.server}/v1/management/client-sign-ins",
                                      headers={"Authorization": f"Bearer {token}"}) as resp:
                assert resp.status == 200, await resp.text()
                items: list[dict[str, Any]] = (await resp.json())["payload"]["items"]
                return items

        async def end(token: str, subject: str) -> tuple[int, dict[str, Any]]:
            async with world.http.post(
                    f"{world.server}/v1/management/operations",
                    headers={"Authorization": f"Bearer {token}"},
                    json={"id": str(uuid4()), "kind": "end_session", "subject": subject}) as resp:
                return resp.status, await resp.json()

        async def renamed(client: dict[str, Any], name: str) -> bool:
            async with world.http.put(
                    client["registration_client_uri"],
                    headers={"Authorization": f"Bearer {client['registration_access_token']}"},
                    json={"client_name": name, "audience": [world.server],
                          "grant_types": [DEVICE_GRANT, "refresh_token"],
                          "token_endpoint_auth_method": "none",
                          "scope": "offline_access"}) as resp:
                return resp.status == 200

        whole, _ = await _signed_in(world)
        limited, limited_client = await _signed_in(
            world, kinds=["management.turn_off_recognition"])
        listed = await read(world.alpha.token)
        assert [(i["claimed_name"], i["kinds"]) for i in listed] == [
            ("nora command line", None),
            ("nora command line", ["management.turn_off_recognition"])]
        assert await read(world.beta.token) == []
        assert [i["current"] for i in await read(limited)] == [False, True]

        # Neither the client approved for another kind nor another person ends one.
        assert await end(limited, listed[0]["id"]) == (403, {"error": "forbidden"})
        assert (await end(world.beta.token, listed[0]["id"]))[1]["outcome"] == "rejected"
        assert await world.status_with(whole) == 200
        status, ended = await end(world.alpha.token, listed[0]["id"])
        assert (status, ended["outcome"]) == (200, "complete")
        assert await world.status_with(whole) == 401
        assert await world.status_with(limited) == 200

        # The name is the one approved, whatever the client calls itself since.
        assert await renamed(limited_client, "Nora herself")
        assert [i["claimed_name"] for i in await read(world.alpha.token)] == ["nora command line"]


async def test_an_approval_names_only_kinds_this_door_serves(tmp_path: Path) -> None:
    async with _world(tmp_path) as world:
        client = await world.register(
            client_name="nora command line", grant_types=[DEVICE_GRANT, "refresh_token"],
            token_endpoint_auth_method="none", scope="offline_access")
        flow = await world.device(client["client_id"])
        consent = await world.alpha.to_consent(flow["verification_uri"], flow["user_code"])
        decision = {"challenge": consent, "client_id": client["client_id"], "approve": True}
        assert await world.alpha.post("decision", {**decision, "kinds": ["management.invented"]}) \
            == (403, {"error": "refused"})
        assert (await world.poll(client["client_id"], flow["device_code"]))["error"] \
            == "authorization_pending"


def _services(world: _World) -> ManagedServices:
    """Nora's identity operations over the door's bindings and the real Kratos."""
    return ManagedServices(
        world.bindings, *fake_access(),
        FakeTopologySource(rooms={}, units=()),
        world.registry, FakeLinkRequests(), proofs=FakeProofAuthority())


async def _suspend_and_reinstate(world: _World) -> None:
    services = _services(world)
    for kind in ("suspend_identity", "reinstate_identity"):
        person = await world.bindings.person("person_alpha")
        assert person is not None
        outcome = await services.registration.apply(Operation(
            f"op-{kind}", kind, Actor(ActorKind.INSTALLATION, person_id="installer"),
            Target(TargetKind.PERSON, person_id="person_alpha"), LifecycleAction(reason="test"),
            {"identity": str(person.revision), "authority": "0"}))
        assert outcome.status is OutcomeStatus.COMPLETE, (kind, outcome)


async def _own_sign_ins(world: _World) -> list[dict[str, Any]]:
    """What alpha reads from a new browser session: the old ones ended."""
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as kratos:
        token, _ = await _mint_session(kratos, public_url=world.kratos_url, username="alpha")
    async with world.http.get(f"{world.server}/v1/management/client-sign-ins",
                              headers={"Authorization": f"Bearer {token}"}) as resp:
        assert resp.status == 200, await resp.text()
        items: list[dict[str, Any]] = (await resp.json())["payload"]["items"]
        return items


async def test_an_approval_not_yet_followed_back_does_not_outlive_a_suspension(
    tmp_path: Path,
) -> None:
    async with _world(tmp_path) as world:
        client = await world.register(
            client_name="nora command line", grant_types=[DEVICE_GRANT, "refresh_token"],
            token_endpoint_auth_method="none", scope="offline_access")
        flow = await world.device(client["client_id"])
        consent = await world.alpha.to_consent(flow["verification_uri"], flow["user_code"])
        status, approved = await world.alpha.post("decision", {
            "challenge": consent, "client_id": client["client_id"], "approve": True})
        assert status == 200, approved

        await _suspend_and_reinstate(world)
        async with world.http.get(approved["redirect_to"], allow_redirects=False) as done:
            assert done.status in (302, 303)
        token = (await world.poll(client["client_id"], flow["device_code"]))["access_token"]
        assert (await world.introspect(token))["active"] is True  # to Hydra it is a live one
        assert await world.status_with(token) == 401
        assert await _own_sign_ins(world) == []


async def test_a_suspension_while_hydra_is_away_ends_the_sign_ins_for_good(
    tmp_path: Path,
) -> None:
    async with _world(tmp_path) as world:
        token, _ = await _signed_in(world)
        assert await world.status_with(token) == 200
        with paused(world.hydra.container):
            await _suspend_and_reinstate(world)
        assert (await world.introspect(token))["active"] is True
        assert await world.status_with(token) == 401
        assert await _own_sign_ins(world) == []


async def test_two_accounts_are_linked_while_hydra_is_away_and_nobody_stays_held(
    tmp_path: Path,
) -> None:
    async with _world(tmp_path) as world:
        token, _ = await _signed_in(world)  # alpha's, who is merged into beta
        services = _services(world)
        links = services.links
        people = world.bindings.people  # whoever was registered first stays
        for year, name in enumerate(("person_beta", "person_alpha"), 2024):
            people[name] = replace(people[name], registered_at=datetime(year, 1, 1, tzinfo=UTC))
        hers, his = (Identifier("discord", "user_id", f"d-{name}") for name in ("beta", "alpha"))
        with paused(world.hydra.container):
            link = await request_link(
                services.publication, links, initiating=hers, receiving=his,
                initiating_person="person_beta", surviving_person="person_beta")
            for side, person, account in ((LinkSide.INITIATING, "person_beta", hers),
                                          (LinkSide.RECEIVING, "person_alpha", his)):
                link = await approve_link(
                    links, link, side, person=person, account=account,
                    surviving_person="person_beta", request_id="synthetic-request",
                    operation_id=f"approve-{side.value}")
            outcome = await services.publication.commit(
                "synthetic-request", now=LINK_NOW + timedelta(seconds=3))
            assert outcome.status is OutcomeStatus.COMPLETE, outcome
            assert not await world.bindings.identity_held("person_beta")
            assert await world.status_with(world.beta.token) == 200
        assert await world.status_with(token) == 401
