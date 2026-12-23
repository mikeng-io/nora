"""The caller's own choice about their social accounts being read, on the public door."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nora.access import SocialPreferenceUnavailableError
from nora.app.api import build_public_door, public_operations, public_routes
from nora.domain.authentication import PersonSession, SessionProof
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedPerson,
    Outcome,
    PersonLifecycle,
)
from nora.obs.metrics import Metrics
from nora.people import ManagedServices, wire
from nora.testing.grant_store import FakeGrantStore
from nora.testing.managed import (
    FakeBindingStore,
    FakeIdentityRegistry,
    FakeLinkRequests,
    FakeTopologySource,
)
from nora.testing.managed_registry import unavailable_outcome
from nora.testing.session_authority import FakeSessionAuthority
from nora.testing.statement_record import FakeStatementRecord

ADA, BEA = "ada-token-synthetic", "bea-token-synthetic"
OFF, ON = "turn_off_social_reading", "turn_on_social_reading"


class _Registry(FakeIdentityRegistry):
    """The shared fake that stops answering a write after `writes_left` of them, and never
    answers for an id in `unasked`."""

    writes_left: int | None = None

    def __init__(self) -> None:
        super().__init__()
        self.unasked: set[str] = set()

    async def identity_traits(
        self, *, external_id: str,
    ) -> tuple[Outcome, Mapping[str, Any] | None]:
        if external_id in self.unasked:
            return unavailable_outcome(), None
        return await super().identity_traits(external_id=external_id)

    async def set_social(self, *, external_id: str, enabled: bool) -> Outcome:
        if self.writes_left == 0:
            return unavailable_outcome()
        if self.writes_left is not None:
            self.writes_left -= 1
        return await super().set_social(external_id=external_id, enabled=enabled)


class _World:
    def __init__(self) -> None:
        self.bindings, self.registry = FakeBindingStore(), _Registry()
        self.sessions = FakeSessionAuthority()
        self.services = ManagedServices(
            self.bindings, FakeStatementRecord(), FakeGrantStore(), FakeTopologySource(),
            self.registry, FakeLinkRequests())
        self.client: Any = None

    async def admit(self, name: str, token: str, *, proved: timedelta) -> None:
        await self.registry.ensure_identity(
            external_id=name, traits={"display_name": name, "social": True})
        await self.bindings.register(
            person=ManagedPerson(name, PersonLifecycle.ACTIVE, display_name=name),
            account=ManagedAccount(
                account_id=f"acct-{name}", person_id=name, platform="signal",
                identifiers=frozenset({Identifier("signal", "uuid", f"sig-{name}")}),
                state=AccountState.BOUND))
        at = datetime.now(UTC) - proved
        self.sessions.admitted.add(name)
        self.sessions.mint(token, PersonSession(
            f"sess-{name}", name, at, at + timedelta(days=1), ("code",),
            proofs=(SessionProof(at, second_factor=False),)))

    async def do(self, kind: str, *, operation_id: str | None = None, token: str = ADA) -> Any:
        resp = await self.client.post(
            "/v1/management/operations", headers={"Authorization": f"Bearer {token}"},
            json={"id": operation_id or str(uuid.uuid4()), "kind": kind})
        body = await resp.json()
        return resp.status, body.get("outcome", body.get("error"))

    async def shown(self, *, token: str = ADA) -> Any:
        resp = await self.client.get("/v1/management/identities",
                                     headers={"Authorization": f"Bearer {token}"})
        return (await resp.json())["payload"]["items"][0]["social_reading"]


async def _world(aiohttp_client: Any, *, proved: timedelta = timedelta(0)) -> _World:
    world = _World()
    await world.admit("ada", ADA, proved=proved)
    await world.admit("bea", BEA, proved=timedelta(0))
    social = wire.own_choices(world.services)
    world.client = await aiohttp_client(build_public_door(
        routes=public_routes(bindings=world.bindings, sessions=world.sessions, social=social),
        operations=public_operations(bindings=world.bindings, sessions=world.sessions,
                                     social=social, statements=world.services.statements,
                                     fresh_proof_seconds=300),
        metrics=Metrics(), bindings=world.bindings, sessions=world.sessions))
    return world


async def test_off_is_what_every_reader_of_the_choice_then_finds_and_only_the_holders(
    aiohttp_client: Any,
) -> None:
    world = await _world(aiohttp_client)
    assert await world.shown() == {"state": "on", "since": None}
    assert await world.do(OFF) == (200, "complete")
    assert await world.shown() == {"state": "off", "since": None}
    assert await world.services.access.social_off("ada") is True
    assert await world.shown(token=BEA) == {"state": "on", "since": None}
    assert await world.do(ON) == (200, "complete")
    assert await world.services.access.social_off("ada") is False


async def test_off_needs_no_fresh_proof_and_on_does(aiohttp_client: Any) -> None:
    world = await _world(aiohttp_client, proved=timedelta(hours=2))
    assert await world.do(OFF) == (200, "complete")
    assert await world.do(ON) == (403, "fresh_proof_required")
    assert (await world.shown())["state"] == "off"


async def test_on_reaches_an_id_that_was_linked_while_off(aiohttp_client: Any) -> None:
    world = await _world(aiohttp_client)
    await world.registry.ensure_identity(external_id="ada-before", traits={"social": False})
    world.bindings.aliases["ada-before"] = "ada"
    assert (await world.shown())["state"] == "off"
    assert await world.do(ON) == (200, "complete")
    assert (await world.shown())["state"] == "on"


async def test_on_that_stopped_part_way_is_uncertain_and_the_person_still_off(
    aiohttp_client: Any,
) -> None:
    world = await _world(aiohttp_client)
    await world.registry.ensure_identity(external_id="ada-before", traits={"social": False})
    world.bindings.aliases["ada-before"] = "ada"
    world.registry.writes_left = 1
    assert await world.do(ON) == (503, "uncertain")
    assert (await world.shown())["state"] == "off"


async def test_an_id_the_registry_never_held_leaves_the_choice_to_what_the_person_chose(
    aiohttp_client: Any,
) -> None:
    world = await _world(aiohttp_client)
    world.bindings.aliases["ada-imported"] = "ada"
    assert await world.shown() is None  # nothing chosen by herself: as before
    assert await world.do(ON) == (200, "complete")
    assert (await world.shown())["state"] == "on"
    assert await world.do(OFF) == (200, "complete")
    assert (await world.shown())["state"] == "off"


async def test_an_id_that_could_not_be_asked_keeps_the_choice_unknown(aiohttp_client: Any) -> None:
    world = await _world(aiohttp_client)
    world.bindings.aliases["ada-imported"] = "ada"
    assert await world.do(ON) == (200, "complete")
    world.registry.unasked.add("ada-imported")
    assert await world.shown() is None
    with pytest.raises(SocialPreferenceUnavailableError):
        await world.services.access.social_off("ada")


async def test_an_off_that_did_not_reach_the_store_is_applied_when_sent_again(
    aiohttp_client: Any,
) -> None:
    world = await _world(aiohttp_client)
    world.registry.writes_left = 0
    sent = str(uuid.uuid4())
    assert await world.do(OFF, operation_id=sent) == (503, "unavailable")
    assert (await world.shown())["state"] == "on"
    world.registry.writes_left = None
    assert await world.do(OFF, operation_id=sent) == (200, "complete")
    assert (await world.shown())["state"] == "off"
    assert await world.do(ON) == (200, "complete")
    # The same id again is the old off, told from its record and never done a second time.
    assert await world.do(OFF, operation_id=sent) == (200, "complete")
    assert (await world.shown())["state"] == "on"


async def test_a_choice_that_cannot_be_read_is_null_and_can_still_be_turned_off(
    aiohttp_client: Any,
) -> None:
    world = await _world(aiohttp_client)
    del world.registry.identities["ada"]["traits"]["social"]
    assert await world.shown() is None
    assert await world.do(OFF) == (200, "complete")
    assert (await world.shown())["state"] == "off"
    world.registry.down = True
    assert await world.shown() is None


async def test_somebody_suspended_cannot_ask(aiohttp_client: Any) -> None:
    world = await _world(aiohttp_client)
    await world.bindings.set_lifecycle(person_id="ada", lifecycle=PersonLifecycle.SUSPENDED)
    assert (await world.do(OFF))[0] == 401
