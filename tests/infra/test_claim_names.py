"""A claim's short name on real Postgres: stored with it, read as it is, and gone with it."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.access import IdentityAccess
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.migrations_runner import alembic_config, run_migrations
from nora.memory import wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.domain.claim_label import ClaimLabel
from tests.infra.test_graph_propose import claim_payload, propose, wake_scope
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import AT, DM, OTHER, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

LABEL = {"short_name": "Bakery job", "attribute": "work", "value": "A bakery"}
SHOWN = {"origin_room": f"signal:{ROOM}", "exposure": "external", "identities": [PERSON]}


async def _labels(scenario) -> dict[str, tuple]:
    c = CLAIM.c
    async with scenario.engine.connect() as conn:
        rows = await conn.execute(sa.select(c.id, c.state, c.short_name, c.attribute, c.value))
        return {row.id: tuple(row)[1:] for row in rows}


async def _read(scenario) -> dict[str, dict]:
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    rows = await wire.subject_claims(scenario.engine, access=access).read(
        unit=UNIT, viewer=PERSON, viewer_rooms=frozenset({("signal", ROOM)}))
    return {row["id"]: row for row in rows}


async def test_a_name_is_stored_with_its_claim_and_its_correction_has_only_its_own(scenario):
    await scenario.item("observed-source")
    with wake_scope("observed-source"):
        first = await propose(scenario, [claim_payload(**LABEL)])
        [stored] = first["operations"]
        assert (await _labels(scenario))[stored["id"]] == ("live", "Bakery job", "work", "A bakery")
        second = await propose(scenario, [
            {**claim_payload(content="Left the bakery"), "op": "revise", "base": stored["id"]}])
    [revised] = second["operations"]
    assert (await _labels(scenario))[revised["id"]] == ("live", None, None, None)


async def test_a_forgotten_claim_takes_its_name_and_value_with_it(scenario):
    await scenario.claim("kept", **SHOWN, **LABEL)
    await scenario.claim("hidden", **SHOWN, **LABEL)
    await scenario.claim("erased", **SHOWN, **LABEL)
    assert {row["short_name"] for row in (await _read(scenario)).values()} == {"Bakery job"}
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
    await intake.forget(unit=UNIT, author=PERSON, targets=("hidden",), at=AT)
    await intake.forget(unit=UNIT, author=PERSON, targets=("erased",), at=AT, delete_now=True)
    assert set(await _read(scenario)) == {"kept"}
    assert (await _labels(scenario))["erased"] == ("tombstoned", None, None, None)


async def test_only_claims_people_may_read_and_that_still_stand_are_named(scenario):
    await scenario.claim("fact", **SHOWN)
    await scenario.claim("theirs", **{**SHOWN, "identities": [OTHER]})
    await scenario.claim("direct", **{**SHOWN, "origin_room": f"signal:{DM}"})
    await scenario.claim("named", **SHOWN, **LABEL)
    await scenario.claim("internal", **{**SHOWN, "exposure": "internal"})
    await scenario.claim("lesson", **SHOWN, part="lesson")
    await scenario.claim("retired", **SHOWN, state="retired")
    await scenario.claim("forgotten", **SHOWN)
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
    await intake.forget(unit=UNIT, author=PERSON, targets=("forgotten",), at=AT)
    found = await wire.SqlUnnamedClaims(scenario.engine).unnamed(100)
    assert {claim.id for claim in found} == {"fact", "theirs", "direct"}
    # Each may be read by other people, so none is asked about beside another.
    assert len({claim.audience for claim in found}) == 3


async def test_naming_leaves_alone_what_changed_meanwhile_and_what_search_holds(scenario):
    await scenario.claim("fact", **SHOWN)
    await scenario.claim("corrected", **SHOWN, state="superseded")
    await scenario.claim("named", **SHOWN, **LABEL)
    search = sa.select(GRAPH_SEARCH).where(GRAPH_SEARCH.c.graph_id == "fact")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).values(embedding_model="fixture"))
        before = (await conn.execute(search)).one()
    late = ClaimLabel("Too late")
    store = wire.SqlUnnamedClaims(scenario.engine)
    assert await store.name(UNIT, {
        "fact": ClaimLabel("Bakery job", "work", "A bakery"), "corrected": late, "named": late,
    }) == 1
    labels = await _labels(scenario)
    assert labels["fact"] == ("live", "Bakery job", "work", "A bakery")
    assert (labels["corrected"][1], labels["named"][1]) == (None, "Bakery job")
    async with scenario.engine.connect() as conn:
        assert (await conn.execute(search)).one() == before


def test_a_stored_claim_stays_and_has_no_name_yet(clean_pg_url: str) -> None:
    run_migrations(clean_pg_url)
    engine = sa.create_engine(make_url(clean_pg_url).set(drivername="postgresql+psycopg"))
    names = sa.text("SELECT id, short_name FROM claim")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO registry (id, unit, kind) VALUES ('c', 'u', 'claim')"))
            conn.execute(sa.text(
                "INSERT INTO claim (id, unit, kind, basis, reasoning, confidence, exposure, "
                "writer, state, part, content, short_name) VALUES ('c', 'u', 'claim', "
                "'inferred', 'told', 'high', 'external', 'fixture', 'live', 'fact', '\"x\"', 'n')"))
        command.downgrade(alembic_config(clean_pg_url), "0213_channel_category")
        command.upgrade(alembic_config(clean_pg_url), "0214_claim_short_name")
        with engine.connect() as conn:
            assert conn.execute(names).all() == [("c", None)]
    finally:
        engine.dispose()
