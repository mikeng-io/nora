"""`turn_on_feature` and `turn_off_feature` at the public door over the record in Postgres: who may
switch the gallery, and what everybody's web app is then told."""

from __future__ import annotations

import asyncio
import functools
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from nora.app.api import build_public_door, public_routes
from nora.app.feature_api import feature_operations_route
from nora.app.installation_api import installation_item
from nora.app.setup_api import Setup
from nora.app.status_api import RecordedHealth, recorded_parts
from nora.domain.api import FreshProofStep, MissingProof, ProofWay
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.features import FEATURE_CHANGE, SqlFeatures
from nora.infra.sql.health_history import SqlHealthHistory
from nora.infra.sql.setup_reads import SqlSetupReads
from nora.music.wire import person_names
from nora.people import looks_after_primary, read_by_management
from tests.process_logins import own_logins
from tests.web.test_management_reach_api import World, _h, _seeded

OPERATIONS = "/v1/management/operations"
ON, OFF = "turn_on_feature", "turn_off_feature"


@dataclass
class Door:
    client: Any
    engine: Any
    fresh: dict[str, bool] = field(default_factory=lambda: {"is": True})

    async def switch(
        self, person: str, kind: str, id_: str = "", feature: str = "gallery",
    ) -> tuple[int, dict[str, Any]]:
        response = await self.client.post(OPERATIONS, headers=_h(person), json={
            "id": id_ or str(uuid.uuid4()), "kind": kind, "subject": feature})
        return response.status, await response.json()

    async def get(self, path: str, person: str) -> dict[str, Any]:
        response = await self.client.get(path, headers=_h(person))
        body: dict[str, Any] = await response.json()
        return body

    async def told(self, person: str = "carol") -> list[str]:
        """The features somebody's web app is told are on."""
        [item] = (await self.get("/v1/system/installations", person))["payload"]["items"]
        features: list[str] = item["features"]
        return features

    async def shown(self) -> dict[str, Any]:
        """How the gallery stands under Manage."""
        [item] = (await self.get("/v1/system/setups", "unitadmin"))["payload"]["items"]
        [feature] = item["features"]
        return dict(feature)


@pytest.fixture
async def door(
    clean_pg_url: str, aiohttp_client: Any, tmp_path: Path, example_config: Any,
) -> AsyncIterator[Door]:
    with own_logins(clean_pg_url) as logins:
        engine, its_own = create_sql_engine(clean_pg_url), create_sql_engine(logins["door"])
        try:
            yield await _open(engine, SqlFeatures(its_own), aiohttp_client, tmp_path,
                              example_config)
        finally:
            for one in (its_own, engine):
                await one.dispose()


async def _open(
    engine: Any, features: SqlFeatures, aiohttp_client: Any, tmp_path: Path, example_config: Any,
) -> Door:
    world: World = await _seeded(tmp_path)
    made = Door(None, engine)

    async def _missing(_caller: Any) -> MissingProof | None:
        return None if made.fresh["is"] else MissingProof(
            FreshProofStep.SECOND_FACTOR, (ProofWay.PASSKEY,))

    health = RecordedHealth(recorded_parts(example_config), SqlHealthHistory(engine))
    routes = public_routes(
        bindings=world.bindings, sessions=world.sessions, topology=world.topology,
        authority=world.authority, installation=installation_item(example_config),
        features=features, setup=Setup.from_config(
            example_config, world.policy, health, SqlSetupReads(engine), features=features,
            names=person_names(world.bindings.person)))
    operations = (feature_operations_route(features, fresh_proof=_missing, by_management=(
        functools.partial(read_by_management, topology=world.topology, authority=world.authority,
                          manages=looks_after_primary))),)
    made.client = await aiohttp_client(build_public_door(
        routes=routes, metrics=world.metrics, bindings=world.bindings, sessions=world.sessions,
        operations=operations))
    return made


async def test_the_gallery_is_off_until_it_is_switched_on_and_then_everybody_is_told(
    door: Door,
) -> None:
    assert (await door.told(), await door.shown()) == (
        [], {"id": "gallery", "on": False, "changed_by": None, "changed_at": None})
    id_ = str(uuid.uuid4())
    status, said = await door.switch("unitadmin", ON, id_)
    assert (status, said["outcome"]) == (200, "complete")
    assert (await door.told("carol"), await door.told("unitadmin")) == (["gallery"], ["gallery"])
    shown = await door.shown()
    assert (shown["on"], shown["changed_by"], shown["changed_at"]) == (
        True, {"id": "unitadmin", "name": "Unitadmin"}, said["payload"]["recorded_at"])
    assert (await door.get(f"{OPERATIONS}/{id_}", "unitadmin"))["payload"] == said["payload"]

    await door.switch("wsadmin", OFF)
    assert (await door.told(), (await door.shown())["changed_by"]["id"]) == ([], "wsadmin")
    # Both changes stay on record, each with who made it.
    async with door.engine.connect() as conn:
        rows = (await conn.execute(sa.select(
            FEATURE_CHANGE.c.person_id, FEATURE_CHANGE.c.turned_on,
        ).order_by(FEATURE_CHANGE.c.number))).all()
    assert [tuple(row) for row in rows] == [("unitadmin", True), ("wsadmin", False)]


async def test_only_whoever_looks_after_the_primary_unit_switches_a_feature(door: Door) -> None:
    for person in ("spaceadmin", "roomadmin", "viewer", "bob"):
        status, said = await door.switch(person, ON)
        assert (status, said["outcome"], said["payload"]) == (200, "denied", None), person
        assert (await door.get("/v1/system/setups", person))["outcome"] == "nothing_found"
        # Nobody is asked to prove who they are for what is not theirs to do.
        door.fresh["is"] = False
        assert (await door.switch(person, ON))[1].get("outcome") == "denied", person
        door.fresh["is"] = True
    assert await door.told() == []


@pytest.mark.parametrize("kind", [ON, OFF])
async def test_a_switch_needs_fresh_proof_either_way(door: Door, kind: str) -> None:
    await door.switch("unitadmin", OFF if kind == ON else ON)
    before = await door.told()
    door.fresh["is"] = False
    status, said = await door.switch("unitadmin", kind)
    assert (status, said.get("error"), await door.told()) == (403, "fresh_proof_required", before)


async def test_a_switch_sent_again_changes_nothing_that_was_changed_since(door: Door) -> None:
    id_ = str(uuid.uuid4())
    _, first = await door.switch("unitadmin", ON, id_)
    await door.switch("unitadmin", OFF)
    _, again = await door.switch("unitadmin", ON, id_)
    assert (again["outcome"], again["payload"], await door.told()) == (
        "complete", first["payload"], [])
    _, other = await door.switch("unitadmin", OFF, id_)
    assert (other["outcome"], other["payload"]["reason"]) == ("rejected", "operation_conflict")
    # An id is its actor's own: from somebody else it is another operation.
    assert (await door.get(f"{OPERATIONS}/{id_}", "wsadmin"))["outcome"] == "nothing_found"
    assert (await door.switch("wsadmin", ON, id_))[1]["outcome"] == "complete"
    assert await door.told() == ["gallery"]


async def test_a_feature_nobody_knows_is_neither_switched_nor_told(door: Door) -> None:
    assert (await door.switch("unitadmin", ON, feature="unknown"))[0] == 400
    async with door.engine.begin() as conn:
        await conn.execute(sa.insert(FEATURE_CHANGE).values(
            id=uuid.uuid4(), person_id="unitadmin", feature="unknown", turned_on=True))
    assert await door.told() == []


async def test_where_the_record_cannot_be_read_no_app_shows_it_and_manage_does_not_say_off(
    door: Door,
) -> None:
    await door.switch("unitadmin", ON)
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("DROP TABLE feature_change"))
    found = await door.get("/v1/system/installations", "carol")
    [item] = found["payload"]["items"]
    assert (found["outcome"], item["features"], bool(item["timezone"])) == ("ok", [], True)
    assert (found["from"]["complete"], found["from"]["failed"]) == (False, ["system.features"])
    assert (await door.get("/v1/system/setups", "unitadmin"))["outcome"] == "unavailable"


async def test_a_record_that_does_not_answer_holds_no_app_up(
    door: Door, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("nora.app.installation_api._FEATURES_SECONDS", 0.2)
    await door.switch("unitadmin", ON)
    async with door.engine.begin() as conn:
        await conn.execute(sa.text("LOCK TABLE feature_change IN ACCESS EXCLUSIVE MODE"))
        async with asyncio.timeout(10):
            found = await door.get("/v1/system/installations", "carol")
    [item] = found["payload"]["items"]
    assert (item["features"], bool(item["timezone"]), found["from"]["failed"]) == (
        [], True, ["system.features"])
    monkeypatch.setattr("nora.app.installation_api._FEATURES_SECONDS", 60.0)
    assert await door.told() == ["gallery"]
