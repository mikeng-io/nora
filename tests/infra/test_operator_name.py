"""Only the main process writes in the operator's name: each login of an install, as the host makes
it, tries what its rights on the tables would let it do."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.managed import OPERATOR_ACTOR
from nora.infra.sql.engine import create_sql_engine
from tests.process_logins import own_logins

ASK = ("SELECT nora_ask_connection(:id, 'pause_connection', :who, "
       "'{\"subject\": \"telegram\"}'::jsonb)")
#: A row of each table that says who asked, and the column that says it.
ROWS = {
    "setting_request": ("person_id", "INSERT INTO setting_request (person_id, id, name) "
                        "VALUES (:who, cast(:id AS uuid), 'llm.model')"),
    "managed_operation": ("actor", "INSERT INTO managed_operation (operation_id, kind, state, "
                          "actor) VALUES (:id, 'set_price', 'complete', :who)"),
    "memory_operation": ("actor", "INSERT INTO memory_operation (actor, id, kind, unit, subject, "
                         "digest, outcome) VALUES (:who, cast(:id AS uuid), 'correction', "
                         "'generated', 'claim:x', repeat('0', 64), 'complete')"),
    "feature_change": ("person_id", "INSERT INTO feature_change (id, person_id, feature, "
                       "turned_on) VALUES (cast(:id AS uuid), :who, 'gallery', true)"),
    "credential_event": ("process", "INSERT INTO credential_event (service, name, version, act, "
                         "process) VALUES ('telegram', 'token', :id, 'open', :who)"),
}
#: The tables that the door and a bridge may write in. In the others a bridge has no right at all.
MAY = {
    "door": set(ROWS),
    "telegram_bridge": {"memory_operation"},
}
#: Those whose rows the door and a bridge may also change, so that the name alone is refused.
CHANGED = {"managed_operation", "memory_operation"}


@pytest.fixture
async def logins(clean_pg_url: str) -> AsyncIterator[dict[str, AsyncEngine]]:
    owner = create_sql_engine(clean_pg_url)
    with own_logins(clean_pg_url) as made:
        engines = {"owner": owner} | {
            name: create_sql_engine(made[name]) for name in ("main", *MAY)}
        try:
            yield engines
        finally:
            for engine in engines.values():
                await engine.dispose()


async def _do(engine: AsyncEngine, statement: str, **values: Any) -> int:
    async with engine.begin() as conn:
        return (await conn.execute(sa.text(statement), values)).rowcount


async def _refused(engine: AsyncEngine, statement: str, **values: Any) -> str:
    with pytest.raises(DBAPIError) as refused:
        await _do(engine, statement, **values)
    assert getattr(refused.value.orig, "sqlstate", None) == "42501", statement
    return str(refused.value.orig)


@pytest.mark.parametrize("process", MAY)
@pytest.mark.parametrize("table", ROWS)
async def test_no_other_login_writes_or_changes_a_row_of_the_operator(
    logins: dict[str, AsyncEngine], process: str, table: str,
) -> None:
    column, insert = ROWS[table]
    engine, theirs, hers = logins[process], str(uuid4()), str(uuid4())
    said = await _refused(engine, insert, id=str(uuid4()), who=OPERATOR_ACTOR)
    await _do(logins["main"], insert, id=theirs, who=OPERATOR_ACTOR)
    if table not in MAY[process]:
        return
    # It is the name that is refused: the same row of a person is written.
    assert "what the operator did" in said
    other = "'telegram-bridge'" if table == "credential_event" else "'alice'"
    await _do(engine, insert, id=hers, who=other.strip("'"))
    if table not in CHANGED:
        return
    named = f"{column} = '{OPERATOR_ACTOR}'"
    changes = [f"UPDATE {table} SET {column} = {other} WHERE {named}",  # noqa: S608
               f"UPDATE {table} SET {named} WHERE {column} = {other}"]  # noqa: S608
    if table != "managed_operation":  # which no process may delete from
        changes.append(f"DELETE FROM {table} WHERE {named}")  # noqa: S608
    for change in changes:
        assert "what the operator did" in await _refused(engine, change), change
    assert await _do(logins["main"], changes[0]) == 1


async def test_a_waiting_setting_of_the_operator_keeps_what_it_asks_for(
    logins: dict[str, AsyncEngine],
) -> None:
    await _do(logins["main"], ROWS["setting_request"][1], id=str(uuid4()), who=OPERATOR_ACTOR)
    for process in MAY:
        for column, value in (("name", "'web.port'"), ("value", "'1'"), ("state", "'undone'")):
            await _refused(
                logins[process], f"UPDATE setting_request SET {column} = {value}")  # noqa: S608
    assert await _do(logins["main"], "UPDATE setting_request SET state = 'taken'") == 1


async def test_only_the_main_process_asks_for_a_connection_as_the_operator(
    logins: dict[str, AsyncEngine],
) -> None:
    said = await _refused(logins["door"], ASK, id="forged", who=OPERATOR_ACTOR)
    assert "asks for the operator" in said
    await _refused(logins["telegram_bridge"], ASK, id="forged", who=OPERATOR_ACTOR)
    await _do(logins["door"], ASK, id="hers", who="alice")
    await _do(logins["main"], ASK, id="theirs", who=OPERATOR_ACTOR)
    async with logins["owner"].connect() as conn:
        rows = await conn.execute(sa.text(
            "SELECT operation_id, actor FROM managed_operation ORDER BY operation_id"))
    assert [tuple(row) for row in rows] == [("hers", "alice"), ("theirs", OPERATOR_ACTOR)]
