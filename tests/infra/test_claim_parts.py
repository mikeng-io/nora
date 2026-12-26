"""A claim's parts on real Postgres: stored with it, read as it is, and gone with it."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import command
from sqlalchemy.engine import make_url

from nora.access import IdentityAccess
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_SEARCH
from nora.infra.sql.migrations_runner import alembic_config, run_migrations
from nora.memory import wire
from nora.memory.adapters.memory_intake import SqlMemoryIntake
from nora.memory.domain.claim_parts import ClaimParts
from tests.infra.test_graph_propose import (
    about,
    claim_payload,
    propose,
    topic,
    wake_scope,
)
from tests.infra.test_item_registration import _registration
from tests.infra.test_retrieval_scope import AT, DM, OTHER, PERSON, ROOM, UNIT
from tests.infra.test_retrieval_scope import scenario as scenario

PARTS = {"title": "Bakery job", "summary": "Bakes on weekdays.", "attribute": "work",
         "value": "A bakery"}
SHOWN = {"origin_room": f"signal:{ROOM}", "exposure": "external", "identities": [PERSON]}


async def _parts(scenario) -> dict[str, tuple]:
    c = CLAIM.c
    async with scenario.engine.connect() as conn:
        rows = await conn.execute(sa.select(
            c.id, c.state, c.title, c.summary, c.attribute, c.value))
        return {row.id: tuple(row)[1:] for row in rows}


async def _read(scenario) -> dict[str, dict]:
    access = IdentityAccess(file_persons=scenario.persons, file_policy=scenario.policy)
    rows = await wire.subject_claims(scenario.engine, access=access).read(
        unit=UNIT, viewer=PERSON, viewer_rooms=frozenset({("signal", ROOM)}))
    return {row["id"]: row for row in rows}


async def test_a_correction_keeps_the_value_aloud_and_is_asked_what_it_is_called(scenario):
    await scenario.item("observed-source")
    with wake_scope("observed-source"):
        first = await propose(scenario, [claim_payload(**PARTS)])
        [stored] = first["operations"]
        assert (await _parts(scenario))[stored["id"]] == (
            "live", "Bakery job", "Bakes on weekdays.", "work", "A bakery")
        second = await propose(scenario, [
            {**claim_payload(content="Left the bakery"), "op": "revise", "base": stored["id"]}])
        [revised] = second["operations"]
        named = {"title": "Bakery job", "summary": "It is over."}
        third = await propose(scenario, [{
            **claim_payload(content="Left the bakery", **named), "op": "revise",
            "base": revised["id"], "value": ""}])
    assert (await _parts(scenario))[revised["id"]] == (
        "superseded", None, None, "work", "A bakery")
    assert "without its title and summary" in revised["note"], revised
    assert "still says work: “A bakery”" in revised["note"]
    assert "repair" in second["note"] and "repair" not in third["note"]
    assert (await _parts(scenario))[third["operations"][0]["id"]] == (
        "live", *named.values(), None, None)


async def test_a_release_is_a_subject_with_parts_like_a_person(scenario):
    await scenario.item("observed-source")
    parts = {"title": "Release 8.0.3", "summary": "Built; the client has yet to agree.",
             "attribute": "status", "value": "Waiting for approval"}
    with wake_scope("observed-source"):
        told = await propose(scenario, [
            {**topic("release"), "name": "Release 8.0.3"},
            claim_payload(content="The release is built and waits.", about=[about("release")],
                          **parts)])
    assert told["status"] == "ok"
    [stored] = (await _parts(scenario)).values()
    assert stored == ("live", *parts.values())


async def test_a_forgotten_claim_takes_its_name_and_value_with_it(scenario):
    await scenario.claim("kept", **SHOWN, **PARTS)
    await scenario.claim("hidden", **SHOWN, **PARTS)
    await scenario.claim("erased", **SHOWN, **PARTS)
    await scenario.claim("plan", **SHOWN, part="situation", places=[{"name": "Cedar Hall"}])
    assert {row["title"] for row in (await _read(scenario)).values()} == {"Bakery job", None}
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
    await intake.forget(unit=UNIT, author=PERSON, targets=("hidden",), at=AT)
    await intake.forget(
        unit=UNIT, author=PERSON, targets=("erased", "plan"), at=AT, delete_now=True)
    assert set(await _read(scenario)) == {"kept"}
    assert (await _parts(scenario))["erased"] == ("tombstoned", None, None, None, None)
    async with scenario.engine.connect() as conn:
        assert await conn.scalar(sa.select(CLAIM.c.places).where(CLAIM.c.id == "plan")) is None


async def test_only_what_still_stands_and_lacks_a_part_is_due(scenario):
    whole = {**PARTS, "part": "situation", "attribute": None, "value": None, "sort": "plan"}
    await scenario.claim("fact", **SHOWN)
    await scenario.claim("theirs", **{**SHOWN, "identities": [OTHER]})
    await scenario.claim("direct", **{**SHOWN, "origin_room": f"signal:{DM}"})
    await scenario.claim("unlabelled", **SHOWN, title="Bakery job", summary="Bakes.")
    await scenario.claim("whole", **SHOWN, **PARTS)
    await scenario.claim("whole-situation", **SHOWN, **whole)
    await scenario.claim("unsorted", **SHOWN, **{**whole, "sort": None})
    await scenario.claim("lesson", **SHOWN, part="lesson")
    await scenario.claim("operator", **{**SHOWN, "exposure": "operator"})
    await scenario.claim("retired", **SHOWN, state="retired")
    await scenario.claim("looked-at", **SHOWN, parts_checked_at=AT)
    await scenario.claim("forgotten", **SHOWN)
    intake = SqlMemoryIntake(scenario.engine, _registration(), scenario.graph)
    await intake.forget(unit=UNIT, author=PERSON, targets=("forgotten",), at=AT)
    due = await wire.SqlClaimsToRevise(scenario.engine).to_revise(100)
    found = {claim.id: claim for claim in due}
    assert set(found) == {"fact", "theirs", "direct", "unlabelled", "unsorted"}
    # The first may be read by others than the next two, so it is asked about beside neither.
    assert len({found[key].audience for key in ("fact", "theirs", "direct")}) == 3
    assert found["direct"].room == f"signal:{DM}"


async def test_the_reviser_fills_only_what_is_missing_once_and_changes_nothing_else(scenario):
    await scenario.claim("fact", **SHOWN)
    await scenario.claim("titled", **SHOWN, title="Its own")
    await scenario.claim("corrected", **SHOWN, state="superseded")
    await scenario.claim("unsure", **SHOWN)
    search = sa.select(GRAPH_SEARCH).where(GRAPH_SEARCH.c.graph_id == "fact")
    rest = sa.select(*(c for c in CLAIM.c if c.name not in {*PARTS, "parts_checked_at"})).where(
        CLAIM.c.id == "fact")
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.update(GRAPH_SEARCH).values(embedding_model="fixture"))
        before = (await conn.execute(search)).one(), (await conn.execute(rest)).one()
    store = wire.SqlClaimsToRevise(scenario.engine)
    given = ClaimParts("Bakery job", "Bakes on weekdays.", "work", "A bakery")
    looked_at = {"fact": given, "titled": given, "corrected": given, "unsure": ClaimParts()}
    assert await store.fill(UNIT, looked_at) == 2
    parts = await _parts(scenario)
    assert parts["fact"] == ("live", *PARTS.values())
    assert parts["titled"] == ("live", "Its own", *list(PARTS.values())[1:])
    assert (parts["corrected"][1], parts["unsure"][1]) == (None, None)
    async with scenario.engine.connect() as conn:
        after = (await conn.execute(search)).one(), (await conn.execute(rest)).one()
    assert after == before
    assert await store.to_revise(100) == ()
    late = ClaimParts("Too late")
    assert await store.fill(UNIT, {"fact": late, "unsure": late}) == 0


def test_a_stored_claim_stays_and_has_no_parts_yet(clean_pg_url: str) -> None:
    run_migrations(clean_pg_url)
    engine = sa.create_engine(make_url(clean_pg_url).set(drivername="postgresql+psycopg"))
    parts = sa.text("SELECT id, title FROM claim")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(
                "INSERT INTO registry (id, unit, kind) VALUES ('c', 'u', 'claim')"))
            conn.execute(sa.text(
                "INSERT INTO claim (id, unit, kind, basis, reasoning, confidence, exposure, "
                "writer, state, part, content, title) VALUES ('c', 'u', 'claim', "
                "'inferred', 'told', 'high', 'external', 'fixture', 'live', 'fact', '\"x\"', 'n')"))
        command.downgrade(alembic_config(clean_pg_url), "0214_answers_kept_by_a_restore")
        command.upgrade(alembic_config(clean_pg_url), "0215_claim_parts")
        with engine.connect() as conn:
            assert conn.execute(parts).all() == [("c", None)]
    finally:
        engine.dispose()
