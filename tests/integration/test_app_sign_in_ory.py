"""Integration: an app the installation names signs somebody in as a plain OpenID Connect relying
party, against the real pinned Hydra and Kratos and the real public door. The test plays the app
and each person's browser, as `test_client_sign_in_ory.py` does for the command line."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp
import jwt
import pytest

from nora.domain.authentication import App
from nora.domain.managed import (
    OperationJournalState,
    OperationRecord,
    OutcomeStatus,
    PersonLifecycle,
)
from nora.domain.management import Scope
from nora.infra.ory import HydraClient, KratosPublicClient
from nora.people.app.client_sign_in_cleanup import YES_HELD_BACK, ClientSignInCleanup
from nora.people.domain.sessions import CLEAR_CLIENT_SIGN_INS
from nora.testing.managed import RECORDED_AT
from scripts import komodo_deploy
from tests.integration.test_client_sign_in_ory import (
    MEMBER_OF,
    ROOM_OF_IT,
    _Browser,
    _World,
    _world,
    pytestmark,
)
from tests.integration.test_public_door_process_ory import paused

__all__ = ["pytestmark"]

GAME = App("example-game", "Example Game", "https://game.example/enter",
           "https://game.example/enter/back", timedelta(hours=12))
OTHER = App("example-wiki", "Example Wiki", "https://wiki.example/", "https://wiki.example/back")
VERIFIER = "generated-verifier-0123456789-0123456789-0123456789"
CHALLENGE = base64.urlsafe_b64encode(
    hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


def registration(app: App) -> dict[str, Any]:
    return {"client_id": app.client_id, "client_name": app.name,
            "redirect_uris": [app.redirect_url], "grant_types": ["authorization_code"],
            "response_types": ["code"], "scope": "openid", "subject_type": "pairwise",
            "token_endpoint_auth_method": "none",
            "authorization_code_grant_access_token_lifespan": f"{app.stay.seconds}s"}


def _register(world: _World, app: App) -> None:
    """What docs/operations/ory.md has the operator run."""
    subprocess.run(  # noqa: S603 — fixed docker argv, an owned container
        ["docker", "exec", "-i", world.hydra.container, "hydra", "import", "oauth2-client",
         "--endpoint", "http://127.0.0.1:4445"], check=True, capture_output=True, timeout=60,
        input=json.dumps([registration(app)]).encode())


@asynccontextmanager
async def _browsing(world: _World, person: _Browser) -> AsyncIterator[_Browser]:
    """The person at a browser of their own, which holds what the issuer gives it."""
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as http:
        yield _Browser(http, world.server, person.token)


def _asks(world: _World, app: App, **changed: str | None) -> str:
    """Where the app sends a browser to sign in."""
    asked = {"client_id": app.client_id, "response_type": "code", "scope": "openid",
             "redirect_uri": app.redirect_url, "state": "generated-state", "nonce": "generated-n",
             "code_challenge": CHALLENGE, "code_challenge_method": "S256", **changed}
    return f"{world.hydra.public_url}/oauth2/auth?" + urlencode(
        {name: value for name, value in asked.items() if value is not None})


async def _lands(browser: _Browser, url: str) -> tuple[str, dict[str, str]]:
    """Where the issuer sends the browser on to, and what it says there."""
    async with browser.http.get(url, allow_redirects=False) as resp:
        assert resp.status in (302, 303), await resp.text()
        where = urlsplit(resp.headers["Location"])
    said = {name: values[0] for name, values in parse_qs(where.query).items()}
    return f"{where.scheme}://{where.netloc}{where.path}", said


async def _consent(browser: _Browser, url: str) -> str:
    """What the consent page is given, once the login page has said who is signed in."""
    _, asked = await _lands(browser, url)
    status, answered = await browser.post("login", {"challenge": asked["login_challenge"]})
    assert status == 200, answered
    where, asked = await _lands(browser, answered["redirect_to"])
    assert "consent_challenge" in asked, (where, asked)
    return asked["consent_challenge"]


async def _code(world: _World, browser: _Browser, app: App) -> str:
    """The code the app gets once the two pages have handed on what the issuer gave them."""
    consent = await _consent(browser, _asks(world, app))
    status, answered = await browser.post("consent", {"challenge": consent})
    assert (status, set(answered)) == (200, {"redirect_to"}), answered
    where, said = await _lands(browser, answered["redirect_to"])
    assert (where, said["state"]) == (app.redirect_url, "generated-state")
    return said["code"]


async def _token(world: _World, app: App, **sent: str) -> tuple[int, dict[str, Any]]:
    async with world.http.post(f"{world.hydra.public_url}/oauth2/token", data={
            "client_id": app.client_id, **sent}) as resp:
        return resp.status, await resp.json()


async def _enter(world: _World, browser: _Browser, app: App) -> tuple[dict[str, Any], dict]:
    """One whole sign-in: what the ID token says, checked as an app does, and all it got."""
    status, got = await _token(
        world, app, grant_type="authorization_code", code=await _code(world, browser, app),
        redirect_uri=app.redirect_url, code_verifier=VERIFIER)
    assert status == 200, got
    async with world.http.get(
            f"{world.hydra.public_url}/.well-known/openid-configuration") as resp:
        issuer = await resp.json()
    async with world.http.get(issuer["jwks_uri"]) as resp:
        keys = jwt.PyJWKSet.from_dict(await resp.json())
    key = keys[jwt.get_unverified_header(got["id_token"])["kid"]]
    claims = jwt.decode(got["id_token"], key, algorithms=["RS256"], audience=app.client_id,
                        issuer=world.hydra.public_url, leeway=5)
    assert claims["nonce"] == "generated-n"
    return claims, got


async def _accepted_without_nora(world: _World, consent: str) -> str:
    """Where the issuer sends the browser once a consent is accepted that Nora would refuse."""
    async with world.http.put(
            f"{world.hydra.admin_url}/admin/oauth2/auth/requests/consent/accept",
            params={"consent_challenge": consent}, json={"grant_scope": ["openid"]}) as resp:
        return str((await resp.json())["redirect_to"])


@pytest.mark.parametrize("own", [False, True], ids=["together", "apart"])
async def test_the_issuer_signs_people_in_from_the_portals_origin_and_from_a_host_of_its_own(
    tmp_path: Path, own: bool,
) -> None:
    portal = "https://portal.example"
    settings = {"identity": {"managed": {"hydra_admin_url": "http://hydra:4445"}}, "api": {
        "public": {"portal_origin": portal, "url": portal, **(
            {"issuer_url": "https://auth.example"} if own else {})}}}
    issuer = komodo_deploy.installed_issuer(settings)
    assert issuer is not None
    async with _world(tmp_path, apps=(GAME,), portal=portal,
                      told=issuer.environment()) as world, _browsing(world, world.alpha) as alpha:
        _register(world, GAME)
        await world.bindings.set_display_name(person_id="person_alpha", display_name="Alpha")

        async def follow(url: str) -> tuple[str, dict[str, str]]:
            """A tunnel in front ends https and leads each host here; the issuer sees its own."""
            assert url.startswith(f"{issuer.url}/oauth2/auth?"), url
            return await _lands(alpha, url.replace(issuer.url, world.hydra.public_url, 1))

        async def hand_on(page: str, step: str, asked: dict[str, str]) -> str:
            assert page == f"{portal}/sign-in/issuer/{step}"
            status, answered = await alpha.post(
                step, {"challenge": asked[f"{step}_challenge"]}, origin=portal)
            assert status == 200, answered
            return str(answered["redirect_to"])

        asked = _asks(world, GAME).replace(world.hydra.public_url, issuer.url, 1)
        onward = await hand_on(*_step("login", await follow(asked)))
        onward = await hand_on(*_step("consent", await follow(onward)))
        back, said = await follow(onward)
        assert (back, said["state"]) == (GAME.redirect_url, "generated-state")
        status, got = await _token(
            world, GAME, grant_type="authorization_code", code=said["code"],
            redirect_uri=GAME.redirect_url, code_verifier=VERIFIER)
        assert status == 200, got
        claims = jwt.decode(got["id_token"], options={"verify_signature": False})
        assert (claims["iss"], claims["name"]) == (issuer.url, "Alpha")
        async with world.http.get(
                f"{world.hydra.public_url}/.well-known/openid-configuration") as resp:
            stated = await resp.json()
        assert [stated[name] for name in ("issuer", "authorization_endpoint", "token_endpoint")
                ] == [issuer.url, f"{issuer.url}/oauth2/auth", f"{issuer.url}/oauth2/token"]


def _step(name: str, landed: tuple[str, dict[str, str]]) -> tuple[str, str, dict[str, str]]:
    return landed[0], name, landed[1]


async def _held_consents(world: _World) -> list[Any]:
    async with world.http.get(f"{world.hydra.admin_url}/admin/oauth2/auth/sessions/consent",
                              params={"subject": "person_alpha"}) as resp:
        held: list[Any] = await resp.json()
        return held


async def test_an_app_learns_who_somebody_is_and_nothing_more(tmp_path: Path) -> None:
    async with _world(tmp_path, apps=(GAME, OTHER)) as world, \
            _browsing(world, world.alpha) as alpha, _browsing(world, world.beta) as beta:
        for app in (GAME, OTHER):
            _register(world, app)
        for person, name in (("person_alpha", "Alpha"), ("person_beta", "Beta")):
            await world.bindings.set_display_name(person_id=person, display_name=name)

        claims, got = await _enter(world, alpha, GAME)
        assert claims["name"] == "Alpha"
        assert set(claims) == {"iss", "aud", "sub", "name", "nonce", "exp", "iat", "auth_time",
                               "at_hash", "rat", "jti", "sid"}
        assert (got["scope"], "refresh_token" in got) == ("openid", False)
        # Neither token can be read for the person's id, whatever part of it is opened.
        parts = [*got["id_token"].split(".")[:2], *got["access_token"].split(".")]
        opened = [base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)) for part in parts
                  if not part.startswith("ory_at_")]
        assert b"person_alpha" not in b"".join(opened) and "person_alpha" not in json.dumps(got)

        # The same number the next time; another for another person, and at another app.
        again, _ = await _enter(world, alpha, GAME)
        someone, _ = await _enter(world, beta, GAME)
        elsewhere, _ = await _enter(world, alpha, OTHER)
        assert again["sub"] == claims["sub"] and again["sid"] != claims["sid"]
        assert len({claims["sub"], someone["sub"], elsewhere["sub"]}) == 3
        assert (someone["name"], elsewhere["name"]) == ("Beta", "Alpha")

        # Its token is nobody at Nora's door, though the issuer says that it lives.
        assert (await world.introspect(got["access_token"]))["active"] is True
        assert await world.status_with(got["access_token"]) == 401
        async with world.http.get(f"{world.server}/v1/management/client-sign-ins", headers={
                "Authorization": f"Bearer {world.alpha.token}"}) as resp:
            assert (resp.status, (await resp.json())["payload"]["items"]) == (200, [])
        for _ in range(40):  # nor does the issuer keep it among what the person approved
            if not (held := await _held_consents(world)):
                break
            await asyncio.sleep(0.25)
        assert held == []

        # Any other way back, client, scope or audience gets no code, and no page asks anybody.
        nobody = App("example-nobody", "Example Game", GAME.url, GAME.redirect_url)
        for url, where, why in (
            (_asks(world, GAME, redirect_uri="https://game.example/enter/other"),
             "http://127.0.0.1:4455/sign-in/issuer/error", "invalid_request"),
            (_asks(world, nobody), "http://127.0.0.1:4455/sign-in/issuer/error", "invalid_client"),
            (_asks(world, GAME, scope="openid offline_access"), GAME.redirect_url, "invalid_scope"),
            (_asks(world, GAME, scope="openid profile"), GAME.redirect_url, "invalid_scope"),
            (_asks(world, GAME, audience=world.server), GAME.redirect_url, "invalid_request"),
        ):
            landed, said = await _lands(alpha, url)
            assert (landed, said["error"], "code" in said) == (where, why, False)
        unproven = _asks(world, GAME, code_challenge=None, code_challenge_method=None)
        for url in (unproven,
                    _asks(world, GAME, code_challenge=VERIFIER, code_challenge_method="plain"),
                    _asks(world, GAME).replace(CHALLENGE, f"{CHALLENGE};x")):
            consent = await _consent(alpha, url)
            assert await alpha.post("consent", {"challenge": consent}) == (
                403, {"error": "refused"})
        # Nor does the issuer itself give a code without the challenge, whoever consented.
        consent = await _consent(alpha, unproven)
        landed, said = await _lands(alpha, await _accepted_without_nora(world, consent))
        assert (landed, said["error"], "code" in said) == (
            GAME.redirect_url, "invalid_request", False)

        # A code is worth nothing without its proof key, and nothing can be renewed.
        code = await _code(world, alpha, GAME)
        stolen = await _token(world, GAME, grant_type="authorization_code", code=code,
                              redirect_uri=GAME.redirect_url, code_verifier="x" * 50)
        renewed = await _token(world, GAME, grant_type="refresh_token",
                               refresh_token=got["access_token"])
        assert [(status, body["error"]) for status, body in (stolen, renewed)] == [
            (400, "invalid_grant"), (400, "unauthorized_client")]


async def test_an_app_is_told_of_nobody_without_a_current_membership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _world(tmp_path, apps=(GAME,)) as world, _browsing(world, world.alpha) as alpha:
        _register(world, GAME)

        async def member(scope: Scope, is_member: bool) -> None:
            await world.bindings.set_membership(
                person_id="person_alpha", scope=scope, member=is_member, source="test")

        async def asked() -> tuple[int, dict[str, Any]]:
            return await alpha.post(
                "consent", {"challenge": await _consent(alpha, _asks(world, GAME))})

        await member(ROOM_OF_IT, True)
        await member(MEMBER_OF, False)
        assert await _code(world, alpha, GAME)  # one that is left is enough, whichever it is
        await member(ROOM_OF_IT, False)
        assert await asked() == (403, {"error": "refused"})  # the last one has ended
        world.bindings.memberships.clear()
        assert await asked() == (403, {"error": "refused"})  # and there never was one

        await member(MEMBER_OF, True)
        with monkeypatch.context() as unread:
            unread.setattr(world.bindings, "memberships_for", AsyncMock(side_effect=OSError))
            assert await asked() == (503, {"error": "unavailable"})
        world.topology.down = True  # nor when it cannot be read which unit it is of
        assert await asked() == (503, {"error": "unavailable"})
        world.topology.down = False
        # One list that can be placed is enough, whatever becomes of another.
        world.topology.unlisted = {ROOM_OF_IT.id}
        world.bindings.memberships.clear()  # so that the one that cannot is read first
        await member(ROOM_OF_IT, True)
        await member(MEMBER_OF, True)
        assert await _code(world, alpha, GAME)
        await member(MEMBER_OF, False)
        assert await asked() == (503, {"error": "unavailable"})
        await member(ROOM_OF_IT, False)
        await member(MEMBER_OF, True)
        named = world.topology.units.pop(MEMBER_OF.id)  # a unit the settings no longer name
        assert await asked() == (403, {"error": "refused"})
        world.topology.units[MEMBER_OF.id] = named
        assert await _code(world, alpha, GAME)


async def _still_in(world: _World, token: str) -> tuple[int, dict[str, Any]]:
    """What the issuer answers an app that asks about the token of a sign-in."""
    async with world.http.get(f"{world.hydra.public_url}/userinfo",
                              headers={"Authorization": f"Bearer {token}"}) as resp:
        return resp.status, await resp.json()


async def test_an_app_asks_whether_somebody_is_still_in_until_nora_ends_it(tmp_path: Path) -> None:
    async with _world(tmp_path, apps=(GAME, OTHER)) as world, \
            _browsing(world, world.alpha) as alpha, _browsing(world, world.beta) as beta:
        for app in (GAME, OTHER):
            _register(world, app)
        await world.bindings.set_display_name(person_id="person_alpha", display_name="Alpha")
        later = timedelta()
        cleanup = ClientSignInCleanup(
            world.bindings, HydraClient(world.http, world.hydra.admin_url),
            apps=(GAME.client_id, OTHER.client_id), in_a_unit=world.in_a_unit,
            now=lambda: RECORDED_AT + later)

        async def owe(operation_id: str, **ended: Any) -> None:
            await world.bindings.record_operation(OperationRecord(
                operation_id, CLEAR_CLIENT_SIGN_INS, OperationJournalState.PENDING,
                MappingProxyType({"hydra": "pending"}),
                snapshot=MappingProxyType({"person": "person_alpha", **ended})))

        claims, got = await _enter(world, alpha, GAME)
        assert got["expires_in"] in range(43190, 43201)
        assert (await _enter(world, alpha, OTHER))[1]["expires_in"] in range(3590, 3601)
        status, told = await _still_in(world, got["access_token"])
        # The number it knows them by, and the name; the rest is about the sign-in, and nothing new.
        assert status == 200 and {name: told[name] for name in ("sub", "name", "aud")} == {
            "sub": claims["sub"], "name": "Alpha", "aud": [GAME.client_id]}
        assert set(told) == {"sub", "name", "aud", "iss", "iat", "auth_time", "rat"}
        assert "person_alpha" not in json.dumps(told)

        # The end of one membership is nothing to an app while another stands.
        await world.bindings.set_membership(
            person_id="person_alpha", scope=ROOM_OF_IT, member=True, source="test")
        await world.bindings.set_membership(
            person_id="person_alpha", scope=MEMBER_OF, member=False, source="test")
        await owe("one-list", left=True)
        assert len(await cleanup.reconcile()) == 1
        assert (await _still_in(world, got["access_token"]))[0] == 200

        # The last one ends every sign-in of theirs at every app, and nobody else's.
        elsewhere = (await _enter(world, alpha, OTHER))[1]["access_token"]
        somebody = (await _enter(world, beta, GAME))[1]["access_token"]
        consent = await _consent(alpha, _asks(world, GAME))
        _, answered = await alpha.post("consent", {"challenge": consent})
        await world.bindings.set_membership(
            person_id="person_alpha", scope=ROOM_OF_IT, member=False, source="test")
        await owe("last-list", left=True)
        with paused(world.hydra.container):
            assert await cleanup.reconcile() == ()  # carried on once the issuer answers
        assert await cleanup.reconcile() == ()
        assert [(await _still_in(world, token))[0] for token in (
            got["access_token"], elsewhere, somebody)] == [401, 401, 200]

        # A yes they had held back until now is brought back, and lasts until the second ending.
        code = (await _lands(alpha, answered["redirect_to"]))[1]["code"]
        _, late = await _token(world, GAME, grant_type="authorization_code", code=code,
                               redirect_uri=GAME.redirect_url, code_verifier=VERIFIER)
        assert (await _still_in(world, late["access_token"]))[0] == 200
        later = YES_HELD_BACK
        assert len(await cleanup.reconcile()) == 1
        assert [(await _still_in(world, token))[0] for token in (
            late["access_token"], somebody)] == [401, 200]

        # An app keeps a sign-in of its own: the end of the browser's session is nothing to it.
        ended = await KratosPublicClient(world.http, world.kratos_url).logout(world.beta.token)
        assert ended.status is OutcomeStatus.COMPLETE
        assert await world.status_with(world.beta.token) == 401
        assert (await _still_in(world, somebody))[0] == 200


async def test_only_the_registered_app_and_the_person_who_was_asked_get_through(
    tmp_path: Path,
) -> None:
    async with _world(tmp_path, apps=(GAME,)) as world, \
            _browsing(world, world.alpha) as alpha, _browsing(world, world.beta) as beta:
        _register(world, GAME)

        async def refused(url: str, client_id: str) -> None:
            consent = await _consent(alpha, url)
            assert await alpha.post("consent", {"challenge": consent}) == (
                403, {"error": "refused"}), url
            # Nor is it one a person could approve as a client sign-in.
            assert await alpha.post("decision", {
                "challenge": consent, "client_id": client_id, "approve": True}) == (
                    403, {"error": "refused"})

        # A client that registered itself in the app's clothes has another id.
        dressed = await world.register(
            client_name=GAME.name, grant_types=["authorization_code"], response_types=["code"],
            redirect_uris=[GAME.redirect_url], scope="openid", subject_type="pairwise",
            token_endpoint_auth_method="none", audience=[])  # noqa: S106 — a method's name
        await refused(_asks(world, App(dressed["client_id"], *(GAME.name, GAME.url,
                                                              GAME.redirect_url))),
                      dressed["client_id"])

        # The app's own registration, once it could learn or do more than an app, is no app.
        async with world.http.get(
                f"{world.hydra.admin_url}/admin/clients/{GAME.client_id}") as resp:
            registered = await resp.json()
        for wider in ({"subject_type": "public"},
                      {"subject_type": "public", "access_token_strategy": "jwt"},
                      {"grant_types": ["authorization_code", "refresh_token"]},
                      {"authorization_code_grant_id_token_lifespan": "8760h"},
                      # Nor one whose token lives longer than the entry says, or less long.
                      {"authorization_code_grant_access_token_lifespan": "13h"},
                      {"authorization_code_grant_access_token_lifespan": None}, {}):
            async with world.http.put(
                    f"{world.hydra.admin_url}/admin/clients/{GAME.client_id}",
                    json={**registered, **wider}) as resp:
                assert resp.status == 200, await resp.text()
            if wider:
                await refused(_asks(world, GAME), GAME.client_id)
        assert await _code(world, alpha, GAME)  # as it was registered, it gets through again
        # An access token that can be read would hold the person's id: the issuer itself lets no
        # client that is told a number have one, so no check of Nora's stands for it.
        async with world.http.put(
                f"{world.hydra.admin_url}/admin/clients/{GAME.client_id}",
                json={**registered, "access_token_strategy": "jwt"}) as resp:
            assert resp.status == 400 and "pairwise is not supported" in await resp.text()

        # Somebody else signed in half-way cannot finish what alpha began.
        consent = await _consent(alpha, _asks(world, GAME))
        assert await beta.post("consent", {"challenge": consent}) == (403, {"error": "refused"})
        assert (await alpha.post("consent", {"challenge": consent}, bearer=True))[0] == 401
        assert (await alpha.post("consent", {"challenge": consent},
                                 origin="https://game.example"))[0] == 403

        # Beta was lured to the page of a sign-in that alpha's browser began: beta's gets no code.
        login = await alpha.follow(_asks(world, GAME), "login_challenge")
        status, answered = await beta.post("login", {"challenge": login})
        assert status == 200
        landed, said = await _lands(beta, answered["redirect_to"])
        assert "code" not in said and "consent_challenge" not in said, (landed, said)

        # Somebody suspended is nobody at the next sign-in; an issuer that is away refuses no one.
        login = await alpha.follow(_asks(world, GAME), "login_challenge")
        await world.bindings.set_lifecycle(
            person_id="person_alpha", lifecycle=PersonLifecycle.SUSPENDED)
        assert (await alpha.post("login", {"challenge": login}))[0] == 401
        with paused(world.hydra.container):
            assert await beta.post("login", {"challenge": login}) == (
                503, {"error": "unavailable"})
