"""Who writes the journal's rows of a changed setting, from which the web app tells who set it: each
login of an install, as the host makes it and as the migration leaves one that was made before."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType

import pytest
from alembic import command
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.app.settings import Change, change_settings, import_settings
from nora.domain.managed import OperationJournalState, OperationRecord, OutcomeStatus
from nora.infra.list_prices import Price
from nora.infra.sql.engine import create_sql_engine, create_sync_engine
from nora.infra.sql.managed_identity import SqlBindingStore
from nora.infra.sql.migrations_runner import alembic_config
from nora.infra.sql.prices import SqlPrices
from nora.infra.sql.process_logins import PROCESSES
from nora.infra.sql.setting_reads import CHANGES_OF_SETTINGS, SqlSettingReads
from tests.infra.test_setting_writers import _written
from tests.infra.test_settings_store import GENERATED, _write
from tests.process_logins import own_logins

BEFORE = "0253_setting_writers"
KINDS = ("change_settings", "import_settings")
#: The rows that are there, each with its kind for its id, and that of a person's own operation.
GIVEN = "; ".join(
    f"INSERT INTO managed_operation (operation_id, kind, state, actor) "  # noqa: S608
    f"VALUES ('{kind}', '{kind}', 'complete', 'person:alice')" for kind in (*KINDS, "grant_access"))
OF_SETTINGS = {
    (kind, what): statement for kind in KINDS for what, statement in {
        "add": "INSERT INTO managed_operation (operation_id, kind, state, actor) "  # noqa: S608
               f"VALUES ('forged', '{kind}', 'complete', 'person:other')",
        "say another did it": "UPDATE managed_operation SET actor = 'person:other' "  # noqa: S608
                              f"WHERE operation_id = '{kind}'",
        "make it another kind": "UPDATE managed_operation SET kind = 'grant_access' "  # noqa: S608
                                f"WHERE operation_id = '{kind}'",
        "make another one of it": f"UPDATE managed_operation SET kind = '{kind}' "  # noqa: S608
                                  "WHERE operation_id = 'grant_access'",
        "delete": f"DELETE FROM managed_operation WHERE operation_id = '{kind}'",  # noqa: S608
    }.items()}
#: No process has the right to delete from the journal.
WITHOUT_DELETE = {write for write in OF_SETTINGS if write[1] != "delete"}
OF_PEOPLE = {
    "add": "INSERT INTO managed_operation (operation_id, kind, state, actor) "
           "VALUES ('hers', 'end_session', 'pending', 'person:alice')",
    "change": "UPDATE managed_operation SET state = 'incomplete' "
              "WHERE operation_id = 'grant_access'",
    "price": "INSERT INTO managed_operation (operation_id, kind, state, actor) "
             "VALUES ('price', 'set_price', 'complete', 'person:alice')",
}


@pytest.fixture
def logins(clean_pg_url: str) -> Iterator[dict[str, str]]:
    owner = create_sync_engine(clean_pg_url)
    with owner.begin() as conn:
        conn.exec_driver_sql(GIVEN)
    owner.dispose()
    with own_logins(clean_pg_url) as made:
        yield made


@pytest.fixture
async def engines(logins: dict[str, str]) -> AsyncIterator[dict[str, AsyncEngine]]:
    made = {name: create_sql_engine(logins[name]) for name in ("main", "door")}
    try:
        yield made
    finally:
        for engine in made.values():
            await engine.dispose()


def test_every_kind_that_is_told_as_a_change_of_a_setting_is_tried_here() -> None:
    assert {kind for kind, of in CHANGES_OF_SETTINGS.items() if of == "setting"} == set(KINDS)


@pytest.mark.parametrize("process", PROCESSES)
def test_only_the_main_process_writes_what_was_done_to_a_setting(
    logins: dict[str, str], process: str,
) -> None:
    assert _written(logins[process], OF_SETTINGS) == (
        WITHOUT_DELETE if process == "main" else set())
    assert _written(logins[process], OF_PEOPLE) == (
        set(OF_PEOPLE) if process in ("main", "door") else set())


@pytest.mark.parametrize("process", ["main", "door", "telegram_bridge", "presence"])
def test_the_rule_holds_where_a_login_has_every_right_on_the_table(
    clean_pg_url: str, logins: dict[str, str], process: str,
) -> None:
    """And where it puts itself in the catalog as the table's owner, by a table of its own."""
    owner, login = create_sync_engine(clean_pg_url), make_url(logins[process]).username
    with owner.begin() as conn:
        conn.exec_driver_sql(f"GRANT INSERT, UPDATE, DELETE ON managed_operation TO {login}")
    owner.dispose()
    assert _written(logins[process], OF_PEOPLE) == set(OF_PEOPLE)
    engine = create_sync_engine(logins[process])
    try:
        for statement in OF_SETTINGS.values():
            with engine.connect() as conn:
                conn.exec_driver_sql("SET LOCAL search_path = pg_temp, pg_catalog, public")
                conn.exec_driver_sql("CREATE TEMP TABLE pg_class (oid oid, relowner oid)")
                conn.exec_driver_sql(
                    "INSERT INTO pg_temp.pg_class SELECT 'public.managed_operation'::regclass, oid "
                    "FROM pg_catalog.pg_roles WHERE rolname = current_user")
                if process == "main":
                    assert conn.exec_driver_sql(statement).rowcount == 1, statement
                    continue
                with pytest.raises(DBAPIError, match="records who changed a setting") as refused:
                    conn.exec_driver_sql(statement)
                assert getattr(refused.value.orig, "sqlstate", None) == "42501", statement
    finally:
        engine.dispose()


def test_the_tables_owner_writes_it_without_being_a_superuser(
    clean_pg_url: str, logins: dict[str, str],
) -> None:
    engine, login = create_sync_engine(clean_pg_url), make_url(logins["presence"]).username
    try:
        for statement in OF_SETTINGS.values():
            with engine.connect() as conn:  # never committed: it owns the table for this one write
                conn.exec_driver_sql(f"ALTER TABLE managed_operation OWNER TO {login}")
                conn.exec_driver_sql(f"SET LOCAL ROLE {login}")
                assert conn.exec_driver_sql(statement).rowcount == 1, statement
    finally:
        engine.dispose()


def test_the_migration_closes_an_install_whose_logins_were_there(
    clean_pg_url: str, logins: dict[str, str],
) -> None:
    def door() -> tuple[set[object], set[object]]:
        return _written(logins["door"], OF_SETTINGS), _written(logins["door"], OF_PEOPLE)

    command.downgrade(alembic_config(clean_pg_url), BEFORE)
    assert door() == (WITHOUT_DELETE, set(OF_PEOPLE))
    command.upgrade(alembic_config(clean_pg_url), "head")
    assert door() == (set(), set(OF_PEOPLE))
    assert _written(logins["main"], OF_SETTINGS) == WITHOUT_DELETE


async def test_the_main_process_imports_and_changes_settings_and_the_door_tells_who(
    engines: dict[str, AsyncEngine], example_config_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GENERATED_KEY", "generated")
    main, path = engines["main"], example_config_path
    _write(path, GENERATED)
    await import_settings(main, path, operation_id="brought", actor=None)
    _write(path, dict.fromkeys(GENERATED), source="database")
    await change_settings(
        main, path, [Change("llm.model", "new/model", "generated/model")],
        operation_id="changed", actor="person:alice")
    stored, who = await SqlSettingReads(engines["door"]).settings_now()
    assert (stored["llm.model"], who["llm.model"].by) == ("new/model", "person:alice")
    assert who["search.provider"].by is None


async def test_the_door_carries_out_what_it_did_before(engines: dict[str, AsyncEngine]) -> None:
    bindings, prices = SqlBindingStore(engines["door"]), SqlPrices(engines["door"])
    for state in (OperationJournalState.PENDING, OperationJournalState.COMPLETE):
        record = OperationRecord(
            "of-alice", "end_session", state, MappingProxyType({}), actor="person:alice")
        write = (bindings.record_operation if state is OperationJournalState.PENDING
                 else bindings.update_operation)
        assert (await write(record)).status is OutcomeStatus.COMPLETE
    price = Price("a/model", "USD", Decimal(1), Decimal(1), Decimal(2))
    for one in (price, None):
        done = await prices.change_price(
            "a/model", one, operation_id=f"price-{one is None}", actor="person:alice")
        assert done.refused is None
