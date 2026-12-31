"""Who writes the settings, what is asked of them and the switches of the features: each login of an
install, as the host makes it and as the migration leaves one that was made before."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator, Mapping
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.managed import OPERATOR_ACTOR
from nora.infra.sql.engine import create_sql_engine, create_sync_engine
from nora.infra.sql.features import SqlFeatures
from nora.infra.sql.migrations_runner import alembic_config
from nora.infra.sql.process_logins import PROCESSES
from nora.infra.sql.setting_requests import SqlSettingRequests
from tests.process_logins import own_logins

BEFORE = "0252_operator_at_the_door"
#: A person's row for each table; the operation is there for the setting to name.
GIVEN = """
INSERT INTO managed_operation (operation_id, kind, state) VALUES ('given', 'generated', 'complete');
INSERT INTO setting (name, text_value, operation_id) VALUES ('llm.model', 'generated', 'given');
INSERT INTO setting_request (person_id, id, name) VALUES ('alice', gen_random_uuid(), 'llm.model');
INSERT INTO feature_change (person_id, id, feature, turned_on)
    VALUES ('alice', gen_random_uuid(), 'gallery', true)
"""
WRITES = {
    ("setting", "INSERT"): "INSERT INTO setting (name, text_value, operation_id) "
                           "VALUES ('web.port', 'forged', 'given')",
    ("setting", "UPDATE"): "UPDATE setting SET text_value = 'forged'",
    ("setting", "DELETE"): "DELETE FROM setting",
    ("setting_request", "INSERT"): "INSERT INTO setting_request (person_id, id, name) "
                                   "VALUES ('bob', gen_random_uuid(), 'llm.model')",
    ("setting_request", "UPDATE"): "UPDATE setting_request SET state = 'undone'",
    ("setting_request", "DELETE"): "DELETE FROM setting_request",
    ("feature_change", "INSERT"): "INSERT INTO feature_change (person_id, id, feature, turned_on) "
                                  "VALUES ('bob', gen_random_uuid(), 'gallery', true)",
    ("feature_change", "UPDATE"): "UPDATE feature_change SET turned_on = false",
    ("feature_change", "DELETE"): "DELETE FROM feature_change",
}
MAY = {
    "main": {("setting", "INSERT"), ("setting", "UPDATE"), ("setting", "DELETE"),
             ("setting_request", "INSERT"), ("setting_request", "UPDATE"),
             ("feature_change", "INSERT")},
    "door": {("setting_request", "INSERT"), ("feature_change", "INSERT")},
}
#: What the door may not say of a row it adds, each beside the columns that it may give.
FORGED = {
    "the newest switch": "INSERT INTO feature_change (number, person_id, id, feature, turned_on) "
                         "OVERRIDING SYSTEM VALUE VALUES (1000000, 'bob', "
                         "gen_random_uuid(), 'gallery', true)",
    "when it was switched": "INSERT INTO feature_change (person_id, id, feature, turned_on, "
                            "changed_at) VALUES ('bob', gen_random_uuid(), 'gallery', true, now())",
    "what became of it": "INSERT INTO setting_request (person_id, id, name, state) "
                         "VALUES ('bob', gen_random_uuid(), 'llm.model', 'complete')",
    "when it was asked": "INSERT INTO setting_request (person_id, id, name, asked_at) "
                         "VALUES ('bob', gen_random_uuid(), 'llm.model', 'infinity')",
}
END = "SELECT nora_end_late_setting_request(:who, :id)"


def _written(url: str, writes: Mapping[Any, str]) -> set[Any]:
    """What of `writes` this login can do, each tried and taken back. Only a refusal is no."""
    engine, done = create_sync_engine(url), set[Any]()
    try:
        for write, statement in writes.items():
            with engine.connect() as conn:
                try:
                    met = conn.execute(sa.text(statement)).rowcount
                except DBAPIError as exc:
                    if getattr(exc.orig, "sqlstate", None) != "42501":
                        raise
                else:
                    assert met == 1, "a statement that met no row shows nothing"
                    done.add(write)
    finally:
        engine.dispose()
    return done


@pytest.fixture
def made(clean_pg_url: str) -> Iterator[dict[str, str]]:
    owner = create_sync_engine(clean_pg_url)
    with owner.begin() as conn:
        conn.exec_driver_sql(GIVEN)
    owner.dispose()
    with own_logins(clean_pg_url) as logins:
        yield logins


@pytest.mark.parametrize("process", PROCESSES)
def test_each_login_writes_only_what_its_process_does(made: dict[str, str], process: str) -> None:
    assert _written(made[process], WRITES) == MAY.get(process, set())


@pytest.mark.parametrize("migrated", [False, True])
def test_the_door_forges_no_part_of_what_it_adds(
    clean_pg_url: str, made: dict[str, str], migrated: bool,
) -> None:
    if migrated:
        command.downgrade(alembic_config(clean_pg_url), BEFORE)
        assert _written(made["door"], FORGED) == set(FORGED)
        command.upgrade(alembic_config(clean_pg_url), "head")
    assert _written(made["door"], FORGED) == set()


def test_the_migration_closes_an_install_whose_logins_were_there(
    clean_pg_url: str, made: dict[str, str],
) -> None:
    command.downgrade(alembic_config(clean_pg_url), BEFORE)
    assert {process: _written(made[process], WRITES) for process in PROCESSES} == {
        process: set(WRITES) for process in PROCESSES}
    command.upgrade(alembic_config(clean_pg_url), "head")
    assert {process: _written(made[process], WRITES) for process in PROCESSES} == {
        process: MAY.get(process, set()) for process in PROCESSES}


def test_the_way_back_gives_nothing_where_no_logins_were_made(clean_pg_url: str) -> None:
    command.downgrade(alembic_config(clean_pg_url), BEFORE)
    engine = create_sync_engine(clean_pg_url)
    try:
        with engine.connect() as conn:
            assert not conn.scalar(sa.text(
                "SELECT bool_or(has_table_privilege('nora_process', name, 'INSERT')) "
                "FROM unnest(ARRAY['setting', 'setting_request', 'feature_change']) name"))
    finally:
        engine.dispose()
    command.upgrade(alembic_config(clean_pg_url), "head")


@pytest.fixture
async def engines(clean_pg_url: str) -> AsyncIterator[dict[str, AsyncEngine]]:
    with own_logins(clean_pg_url) as logins:
        made = {"owner": create_sql_engine(clean_pg_url)} | {
            name: create_sql_engine(logins[name]) for name in ("main", "door", "telegram_bridge")}
        try:
            yield made
        finally:
            for engine in made.values():
                await engine.dispose()


async def _run(engine: AsyncEngine, statement: str, **values: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(statement), values)


async def _asked(engine: AsyncEngine, person: str) -> UUID:
    id_ = uuid4()
    await SqlSettingRequests(engine).ask_setting(
        id_, person_id=person, name="llm.model", value="new/model", seen=None)
    return id_


async def _state(engine: AsyncEngine, id_: UUID, person: str = "alice") -> str:
    found = await SqlSettingRequests(engine).setting_request(id_, person_id=person)
    assert found is not None
    return found.state


async def test_the_door_ends_a_request_only_once_nobody_took_it_in_time(
    engines: dict[str, AsyncEngine],
) -> None:
    door, late = engines["door"], "UPDATE setting_request SET asked_at = now() - interval '31 s'"
    waiting = await _asked(door, "alice")
    assert await _state(door, waiting) == "asked"
    await _run(engines["owner"], late)
    assert await _state(door, waiting) == "undone"

    taken = await _asked(door, "alice")
    assert (await SqlSettingRequests(engines["main"]).take_request()) is not None
    await _run(engines["owner"], late)
    assert await _state(door, taken) == "taken"


@pytest.mark.parametrize(("process", "who"), [
    ("door", OPERATOR_ACTOR), ("telegram_bridge", OPERATOR_ACTOR), ("telegram_bridge", "alice")])
async def test_nobody_ends_a_request_that_is_not_theirs_to_end(
    engines: dict[str, AsyncEngine], process: str, who: str,
) -> None:
    id_ = await _asked(engines["main"], who)
    await _run(engines["owner"], "UPDATE setting_request SET asked_at = now() - interval '1 h'")
    with pytest.raises(DBAPIError) as refused:
        await _run(engines[process], END, who=who, id=id_)
    assert getattr(refused.value.orig, "sqlstate", None) == "42501"
    # Read as it stands: the store's own read would end it.
    async with engines["owner"].connect() as conn:
        assert await conn.scalar(sa.text("SELECT state FROM setting_request")) == "asked"


async def test_both_doors_switch_a_feature_and_tell_of_it(engines: dict[str, AsyncEngine]) -> None:
    for name, person, on in (("door", "alice", True), ("main", OPERATOR_ACTOR, False)):
        store, id_ = SqlFeatures(engines[name]), uuid4()
        for _ in range(2):  # asked for again, it is the same change
            said = await store.change_feature(
                id_, person_id=person, feature="gallery", turned_on=on)
            assert (said.person_id, said.turned_on) == (person, on)
        assert await store.newest_changes() == {"gallery": said}
