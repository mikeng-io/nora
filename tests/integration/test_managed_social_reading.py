"""Social reading in a Nora whose people are held by the managed identity service.

Built by the real `build_dependencies` over Postgres, which holds each person's choice; one local
HTTP server stands in for the Ory listeners. `policy.toml` names nobody."""

# ruff: noqa: F811 - pytest resolves imported fixtures by name.

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from aiohttp import web
from aiohttp.test_utils import TestServer
from sqlalchemy.ext.asyncio import create_async_engine

from nora.app.composition import Dependencies, build_dependencies
from nora.app.composition_stores import identity_backend
from nora.app.startup import StartupError
from nora.config.identity import IdentityBackendConfig, ManagedOryConfig
from nora.domain.identity import Identifier
from nora.domain.managed import (
    AccountState,
    ManagedAccount,
    ManagedMembership,
    ManagedPerson,
    MembershipState,
    PersonLifecycle,
    room_scope_id,
)
from nora.domain.management import Scope, ScopeKind
from nora.domain.social_stream import Account, Member, SocialItem
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema_recognition import PERSON_CONSENT
from nora.infra.sql.social_choice_store import SqlSocialChoiceStore
from nora.obs.metrics import Metrics
from nora.policy import load_policy
from tests.builders import override_config
from tests.test_composition import cfg, owned_dependencies  # noqa: F401

READER, OTHER = "generated-reader", "generated-other"
IGIDS = {READER: "10000001", OTHER: "10000002"}
SEEN = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
POLICY = (
    'default = "deny"\n[[conversations]]\nplatform = "signal"\nid = "generated-room"\n'
    'label = "Generated Room"\nunit = "generated-unit"\npersons = "*"\n'
)


@dataclass
class SignIn:
    """The sign-in service: what it holds of whom, whom it was asked about, and whether it
    answers for anybody it knows."""

    social: dict[str, bool] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)
    down: bool = False


def _ory(sign_in: SignIn) -> web.Application:
    async def identity(request: web.Request) -> web.Response:
        person = request.match_info["id"]
        sign_in.asked.append(person)
        if person not in sign_in.social:
            return web.json_response({}, status=404)
        if sign_in.down:
            return web.json_response({}, status=503)
        return web.json_response({
            "id": f"kratos-{person}", "external_id": person, "state": "active",
            "traits": {"display_name": person, "social": sign_in.social[person]}})

    async def denied(request: web.Request) -> web.Response:
        tuples = (await request.json())["tuples"]
        return web.json_response({"results": [{"allowed": False} for _ in tuples]})

    async def no_entries(request: web.Request) -> web.Response:
        return web.json_response({"relation_tuples": []})

    app = web.Application()
    app.router.add_get("/admin/identities/by/external/{id}", identity)
    app.router.add_post("/relation-tuples/batch/check", denied)
    app.router.add_get("/relation-tuples", no_entries)
    return app


@dataclass
class Managed:
    deps: Dependencies
    sign_in: SignIn
    cfg: Any

    async def choose(self, person: str, *, reading: bool) -> None:
        await self.deps.managed_services.bindings.set_social(
            (person,), reading=reading, set_by=person)

    async def forget_choice(self, person: str) -> None:
        async with self.deps.social_poller._store._engine.begin() as conn:
            await conn.execute(sa.delete(PERSON_CONSENT).where(
                PERSON_CONSENT.c.person_id == person))

    async def collected(self) -> Any:
        """Whom the composed collector would poll, asked as its tick asks."""
        assert self.deps.social_poller is not None
        return await self.deps.social_poller._roster()

    def stores(self) -> dict[str, Any]:
        assert self.deps.social_poller is not None
        return {"collector": self.deps.social_poller._store,
                "social_read": self.deps.engagement._tool_registry._deps.social_web.social_items}

    async def captions(self, store: Any, *people: str) -> set[str]:
        items = await store.items_of(
            unit="generated-unit", persons=people, start=SEEN - timedelta(days=1),
            end=SEEN + timedelta(days=1), limit=10)
        return {item.caption for item in items}


@pytest.fixture
async def managed(cfg, tmp_path) -> AsyncIterator[Managed]:
    (tmp_path / "policy.toml").write_text(POLICY)
    sign_in = SignIn()
    async with TestServer(_ory(sign_in)) as server:
        url = str(server.make_url("")).rstrip("/")
        made = override_config(cfg, {
            "identity": IdentityBackendConfig(backend="managed", managed=ManagedOryConfig(
                kratos_admin_url=url, kratos_public_url=url,
                keto_read_url=url, keto_write_url=url)),
            "social.instagram.enabled": True, "social.poll.enabled": True,
        })
        deps = await build_dependencies(made)
        room = Scope(ScopeKind.ROOM, room_scope_id("signal", "generated-room"))
        for person, igid in IGIDS.items():
            await deps.managed_services.bindings.register(
                person=ManagedPerson(person, PersonLifecycle.ACTIVE, display_name=person),
                account=ManagedAccount(
                    str(uuid4()), person, "instagram",
                    frozenset({Identifier("instagram", "igid", igid)}), AccountState.BOUND),
                membership=ManagedMembership(
                    person, room, MembershipState.MEMBER, "generated-test"))
            await deps.social_poller._store.insert_item(
                SocialItem(network="instagram", item_id=igid, account=igid, kind="post",
                           taken_at=SEEN, expires_at=None, caption=f"by {person}", alt_text=None,
                           media=()),
                person=person, origin="poll", seen_at=SEEN, media_ref="a" * 64)
        try:
            sign_in.asked.clear()
            yield Managed(deps, sign_in, made)
        finally:
            await deps.managed_session.close()


def _member(person: str) -> Member:
    return Member(person=person, account=Account(id=IGIDS[person]))


async def test_the_collector_sees_the_people_of_noras_record(managed: Managed) -> None:
    assert await managed.collected() == (_member(OTHER), _member(READER))
    # Their pictures are looked at on their unit's budget; a person of no unit is never looked at.
    assert await managed.deps.social_perception._units_of(READER) == ("generated-unit",)
    for name, store in managed.stores().items():
        assert await managed.captions(store, READER) == {f"by {READER}"}, name
    assert managed.sign_in.asked == [], "the sign-in service is asked nothing about it"


async def test_somebody_who_turned_reading_off_is_neither_collected_nor_read(
    managed: Managed,
) -> None:
    await managed.choose(READER, reading=False)
    assert await managed.collected() == (_member(OTHER),)
    for name, store in managed.stores().items():
        assert await managed.captions(store, READER, OTHER) == {f"by {OTHER}"}, name
        waiting = await store.unperceived(since=SEEN, limit=10)
        assert [item.person for item in waiting] == [OTHER], name


async def test_choices_that_are_not_on_record_read_nobody_and_say_so(
    managed: Managed,
) -> None:
    for person in IGIDS:
        await managed.forget_choice(person)
    assert await managed.collected() is None  # unreadable, never «nobody»
    for store in managed.stores().values():
        with pytest.raises(RuntimeError, match="no poster's choice could be read"):
            await managed.captions(store, READER)


async def test_a_start_takes_the_choices_over_first_or_does_not_start(
    managed: Managed, tmp_path: Path,
) -> None:
    for person in IGIDS:
        await managed.forget_choice(person)
    managed.sign_in.social = {READER: False, OTHER: True}
    managed.sign_in.down = True

    async def start(**how: Any) -> None:
        wired = await identity_backend(
            load_policy(tmp_path / "policy.toml"), managed.cfg, Metrics(), None, **how)
        await wired.managed.session.close()
        await wired.database.engine.dispose()

    with pytest.raises(StartupError, match="was not taken over"):
        await start(record=True)
    managed.sign_in.down = False
    await start(record=False)  # another process leaves it to her
    assert await managed.collected() is None  # nobody was guessed

    await start(record=True)
    assert await managed.collected() == (_member(OTHER),)


async def test_a_reading_of_somebody_who_is_off_wakes_nobody(managed: Managed) -> None:
    await managed.choose(READER, reading=False)
    store = managed.stores()["collector"]
    for person, igid in IGIDS.items():
        await store.record_perception(
            network="instagram", item_id=igid, person=person, units=("generated-unit",),
            origin="poll", outcome="ok", calls=1, at=SEEN)
    raised = await SqlGraphStimuli(store._engine).read("generated-unit")
    assert {row.identity for row in raised if row.occurrence == "media_reading"} == {OTHER}


async def test_a_reading_nobody_may_raise_yet_is_not_recorded_and_so_is_read_again(
    managed: Managed,
) -> None:
    store = managed.stores()["collector"]
    reading = {"network": "instagram", "item_id": IGIDS[READER], "person": READER,
               "units": ("generated-unit",), "origin": "poll", "outcome": "ok", "calls": 1,
               "at": SEEN}
    await managed.forget_choice(READER)
    with pytest.raises(RuntimeError, match="choice could not be read"):
        await store.record_perception(**reading)

    await managed.choose(READER, reading=True)
    waiting = await store.unperceived(since=SEEN, limit=10)
    assert READER in {item.person for item in waiting}
    await store.record_perception(**reading)
    raised = await SqlGraphStimuli(store._engine).read("generated-unit")
    assert {row.identity for row in raised if row.occurrence == "media_reading"} == {READER}


async def test_a_read_the_managed_store_never_asked_for_raises() -> None:
    """A reader added to the base store alone fails here loudly, never with everybody in it."""
    async def nobody(among: Any) -> frozenset[str]:
        return frozenset()

    store = SqlSocialChoiceStore(create_async_engine("postgresql+psycopg://"), social_off=nobody)
    with pytest.raises(RuntimeError, match="never asked"):
        store._readable()
