"""Integration: an app that Discord shows signs people in through the real pinned Hydra by the note
Discord signed, as the same person the browser would have signed in. The test plays Discord, with a
key it made, and the app's own server."""

from __future__ import annotations

import time
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nora.config_api import AppConfig
from nora.domain.authentication import DiscordApplication
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.infra.ory import HydraClient
from tests.builders import override_config
from tests.fakes import signed_discord_note
from tests.integration.managed_ory import hydra_service
from tests.integration.public_door_world import ROOM, door_config, door_world, ory
from tests.integration.test_app_sign_in_ory import (
    CHALLENGE,
    GAME,
    OTHER,
    VERIFIER,
    _browsing,
    _enter,
    _held_consents,
    _register,
    _still_in,
    _token,
)
from tests.integration.test_client_sign_in_ory import PORTAL, _World, _world, pytestmark
from tests.integration.test_public_door_process_ory import paused

__all__ = ["ory", "pytestmark"]

KEY = Ed25519PrivateKey.generate()
APPLICATION, ACCOUNT = "100000000000000001", "200000000000000002"
SHOWN = replace(GAME, discord=DiscordApplication(
    APPLICATION, KEY.public_key().public_bytes_raw()))
PAGES = {name: f"{PORTAL}/sign-in/issuer/{page}" for name, page in (
    ("URLS_LOGIN", "login"), ("URLS_CONSENT", "consent"), ("URLS_ERROR", "error"))}


async def _ask(
    http: aiohttp.ClientSession, door: str, *, user_id: str = ACCOUNT, **changed: Any,
) -> tuple[int, dict[str, Any]]:
    """What the app's server sends Nora for whoever opened the app inside Discord."""
    async with http.post(f"{door}/v1/sign-in/app", json={
            "client_id": SHOWN.client_id, "redirect_uri": SHOWN.redirect_url, "scope": "openid",
            "nonce": "generated-n", "code_challenge": CHALLENGE, "code_challenge_method": "S256",
            **signed_discord_note(KEY, application_id=APPLICATION, user_id=user_id,
                                  created_at=int(time.time())), **changed}) as resp:
        return resp.status, await resp.json()


async def _exchange(world: _World, code: str, verifier: str = VERIFIER) -> tuple[int, Any]:
    return await _token(world, SHOWN, grant_type="authorization_code", code=code,
                        redirect_uri=SHOWN.redirect_url, code_verifier=verifier)


async def _sessions(world: _World) -> int:
    async with world.http.get(f"{world.server}/v1/management/sessions", headers={
            "Authorization": f"Bearer {world.alpha.token}"}) as resp:
        assert resp.status == 200
        return len((await resp.json())["payload"]["items"])


async def test_somebody_is_the_same_by_either_way(tmp_path: Path) -> None:
    async with _world(tmp_path, apps=(SHOWN, OTHER), told=PAGES) as world, \
            _browsing(world, world.alpha) as alpha:
        for app in (SHOWN, OTHER):
            _register(world, app)
        await world.bindings.set_display_name(person_id="person_alpha", display_name="Alpha")
        await world.bindings.register(
            person=world.bindings.people["person_alpha"],
            account=ManagedAccount(
                "acct-inside", "person_alpha", "discord",
                frozenset({Identifier("discord", "user_id", ACCOUNT)}), AccountState.BOUND))
        by_browser, _ = await _enter(world, alpha, SHOWN)
        sessions = await _sessions(world)

        status, answer = await _ask(world.http, world.server)
        assert (status, set(answer)) == (200, {"code"}), answer
        status, got = await _exchange(world, answer["code"])
        assert status == 200, got
        claims = jwt.decode(got["id_token"], options={"verify_signature": False})
        same = ("iss", "aud", "sub", "name", "nonce")
        assert {name: claims[name] for name in same} == {name: by_browser[name] for name in same}
        assert claims["name"] == "Alpha" and set(claims) == set(by_browser)
        assert (got["scope"], got["expires_in"] in range(43190, 43201), "refresh_token" in got) == (
            "openid", True, False)
        status, told = await _still_in(world, got["access_token"])
        assert (status, told["sub"], told["name"]) == (200, claims["sub"], "Alpha")

        # Nothing else came of it: no session, no client sign-in, no caller of Nora's.
        assert await _sessions(world) == sessions
        assert await world.status_with(got["access_token"]) == 401
        async with world.http.get(f"{world.server}/v1/management/client-sign-ins", headers={
                "Authorization": f"Bearer {world.alpha.token}"}) as resp:
            assert (await resp.json())["payload"]["items"] == []
        # Nora ends it as she ends the other.
        await HydraClient(world.http, world.hydra.admin_url).end_app(
            subject="person_alpha", client_id=SHOWN.client_id)
        assert (await _still_in(world, got["access_token"]))[0] == 401
        assert await _held_consents(world) == []

        # The code is for whoever holds the verifier, and once.
        _, answer = await _ask(world.http, world.server)
        status, failed = await _exchange(world, answer["code"], verifier="x" * 50)
        assert (status, failed["error"]) == (400, "invalid_grant")
        _, answer = await _ask(world.http, world.server)
        assert (await _exchange(world, answer["code"]))[0] == 200
        status, failed = await _exchange(world, answer["code"])
        assert (status, failed["error"]) == (400, "invalid_grant")

        # A client that could learn more than the entry says is refused, and an issuer that does
        # not know the app, or does not answer, is no word about anybody.
        client = f"{world.hydra.admin_url}/admin/clients/{SHOWN.client_id}"
        async with world.http.get(client) as resp:
            registered = await resp.json()
        async with world.http.put(client, json={**registered, "subject_type": "public"}) as resp:
            assert resp.status == 200
        assert await _ask(world.http, world.server) == (403, {"error": "refused"})
        async with world.http.delete(client) as resp:
            assert resp.status == 204
        assert await _ask(world.http, world.server) == (503, {"error": "unavailable"})
        with paused(world.hydra.container):
            assert await _ask(world.http, world.server) == (503, {"error": "unavailable"})


async def test_the_doors_own_process_signs_somebody_in_inside_discord_from_its_settings(
    example_config: Any, tmp_path: Path, ory: Any, clean_pg_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", clean_pg_url)
    with hydra_service(PAGES) as hydra:
        cfg = door_config(example_config, tmp_path, ory, url="https://nora.example",
                          issuer_url=hydra.public_url)
        cfg = override_config(cfg, {
            "identity.managed": cfg.identity.managed.model_copy(
                update={"hydra_admin_url": hydra.admin_url}),
            "api.apps": {SHOWN.client_id: AppConfig.model_validate({
                "name": SHOWN.name, "url": SHOWN.url, "redirect_url": SHOWN.redirect_url,
                "stay_seconds": 43200, "discord": {
                    "application_id": APPLICATION,
                    "public_key": KEY.public_key().public_bytes_raw().hex()}})}})
        async with door_world(cfg, clean_pg_url) as world:
            _register(SimpleNamespace(hydra=hydra), SHOWN)  # type: ignore[arg-type]
            managed = world.process.parts.shared.managed
            person = f"inside-{uuid.uuid4().hex[:8]}"
            _, identity = await managed.registry.ensure_identity(
                external_id=person, traits={"display_name": "Inside"})
            await managed.bindings.register(
                person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name="Inside",
                                     kratos_identity_id=identity),
                account=ManagedAccount(
                    str(uuid.uuid4()), person, "discord",
                    frozenset({Identifier("discord", "user_id", ACCOUNT)}), AccountState.BOUND))
            # In no unit yet, so the issuer was asked and Nora said no.
            assert await _ask(world.http, world.base) == (403, {"error": "refused"})
            await managed.bindings.set_membership(
                person_id=person, scope=Scope(ScopeKind.ROOM, room_scope_id(*ROOM)),
                member=True, source="test")
            status, answer = await _ask(world.http, world.base)
            assert status == 200, answer
            async with world.http.post(f"{hydra.public_url}/oauth2/token", data={
                    "client_id": SHOWN.client_id, "grant_type": "authorization_code",
                    "code": answer["code"], "redirect_uri": SHOWN.redirect_url,
                    "code_verifier": VERIFIER}) as resp:
                got = await resp.json()
            assert jwt.decode(got["id_token"], options={
                "verify_signature": False})["name"] == "Inside"
            assert await _ask(world.http, world.base, user_id="200000000000000009") == (
                403, {"error": "refused"})
            await managed.bindings.set_lifecycle(
                person_id=person, lifecycle=PersonLifecycle.SUSPENDED)
            assert await _ask(world.http, world.base) == (403, {"error": "refused"})
