"""`row_history` and its trigger: every in-place table is append-only in
system time (migration `0068`).

Against a real Postgres, because the property lives in the database: a
trigger, a partial unique index and a migration's backfill. What each test
pins:

- the migrated database's triggers are EXACTLY `HISTORY_TABLES` (a table
  dropped from the migration's list, or added to the module's without a
  migration, is a history nothing records);
- every table in the schema is classified exactly once;
- one row's chain: insert, update, a no-op upsert, delete, re-insert — each
  a version, each closed by the next, one open at a time;
- `as_of` answers from the chain, and a hidden (deleted) row is not held;
- the capture switch the snapshot seeds under records nothing;
- the backfill: rows that predate `0068` get the versions their own columns
  prove (a note's revisions and retirement, a reminder's pending and fired
  states, a cancelled reminder never outstanding).
"""

from __future__ import annotations

import itertools
import json
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa

from nora.infra.sql import create_sql_engine
from nora.infra.sql.history import (
    APPEND_ONLY,
    CAPTURE_SETTING,
    DEFERRED,
    HISTORY_TABLES,
    NOT_RESTORED,
    append_only_as_of,
    as_of,
)
from nora.infra.sql.schema import METADATA


@pytest.fixture
async def engine(clean_pg_url: str) -> AsyncIterator[Any]:
    eng = create_sql_engine(clean_pg_url)
    try:
        yield eng
    finally:
        await eng.dispose()


async def _now(engine: Any) -> datetime:
    async with engine.connect() as conn:
        return (await conn.execute(sa.text("SELECT clock_timestamp()"))).scalar_one()


async def _held(engine: Any, table: str, at: datetime) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    async with engine.connect() as conn:
        async for part in as_of(conn, table, at):
            out.extend(part)
    return out


async def _chain(engine: Any, table: str) -> list[Any]:
    async with engine.connect() as conn:
        return list((await conn.execute(sa.text(
            "SELECT id, op, image, recorded_at, superseded_at, superseded_by "
            "FROM row_history WHERE table_name = :t ORDER BY id"
        ), {"t": table})).all())


def test_every_table_is_classified_exactly_once() -> None:
    groups = [set(HISTORY_TABLES), set(APPEND_ONLY), set(DEFERRED), set(NOT_RESTORED)]
    classified = set().union(*groups)
    assert classified == set(METADATA.tables), (
        f"unclassified: {sorted(set(METADATA.tables) - classified)}; "
        f"unknown: {sorted(classified - set(METADATA.tables))}"
    )
    assert sum(len(g) for g in groups) == len(classified), "a table is in two groups"


@pytest.mark.asyncio
async def test_the_migrated_triggers_are_exactly_history_tables(engine: Any) -> None:
    async with engine.connect() as conn:
        rows = (await conn.execute(sa.text(
            "SELECT c.relname, t.tgargs FROM pg_trigger t "
            "JOIN pg_class c ON c.oid = t.tgrelid "
            "WHERE t.tgname = 'nora_row_history' AND NOT t.tgisinternal"
        ))).all()
    installed = {
        name: tuple(a.decode() for a in bytes(args).split(b"\x00") if a)
        for name, args in rows
    }
    assert installed == HISTORY_TABLES


@pytest.mark.asyncio
async def test_one_rows_chain_is_every_version_it_held(engine: Any) -> None:
    """Insert, update, a no-op upsert, delete, re-insert — on the real store."""
    upsert = (
        "INSERT INTO tag_debounce_state (platform, conversation_id, last_allowed_at) "
        "VALUES ('signal', 'g1', :v) ON CONFLICT (platform, conversation_id) "
        "DO UPDATE SET last_allowed_at = excluded.last_allowed_at"
    )
    moments: list[datetime] = []
    async with engine.begin() as conn:
        await conn.execute(sa.text(upsert), {"v": 1})
    moments.append(await _now(engine))
    async with engine.begin() as conn:
        await conn.execute(sa.text(upsert), {"v": 2})
    moments.append(await _now(engine))
    async with engine.begin() as conn:
        # writes nothing new: the same value, and `updated_at` is not moved
        await conn.execute(sa.text(
            "UPDATE tag_debounce_state SET last_allowed_at = last_allowed_at"
        ))
    async with engine.begin() as conn:
        await conn.execute(sa.text("DELETE FROM tag_debounce_state"))
    moments.append(await _now(engine))
    async with engine.begin() as conn:
        await conn.execute(sa.text(upsert), {"v": 3})
    moments.append(await _now(engine))

    chain = await _chain(engine, "tag_debounce_state")
    assert [r.op for r in chain] == ["insert", "update", "delete", "insert"]
    assert [r.image["last_allowed_at"] for r in chain] == [1, 2, 2, 3]
    for version, following in itertools.pairwise(chain):
        assert version.superseded_by == following.id
        assert version.superseded_at == following.recorded_at
    assert chain[-1].superseded_at is None

    held = [[r["last_allowed_at"] for r in await _held(engine, "tag_debounce_state", m)]
            for m in moments]
    assert held == [[1], [2], [], [3]]


@pytest.mark.asyncio
async def test_a_retired_entry_restores_as_the_live_row_it_was(engine: Any) -> None:
    """`notebook_entry.retired` is written in place by `topic_set_status`: a
    restore at T must hand back the live row T held, not today's retired
    head — the same mutable-head pattern `events` carries."""
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO notebook_entry (id, kind, unit, subject) "
            "VALUES ('generated-entry', 'topic', 'generated-unit', 'racing')"
        ))
    between = await _now(engine)
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "UPDATE notebook_entry SET retired = true WHERE id = 'generated-entry'"
        ))

    [then, now] = [
        await _held(engine, "notebook_entry", m)
        for m in (between, await _now(engine))
    ]
    assert [r["retired"] for r in then] == [False]
    assert [r["retired"] for r in now] == [True]


@pytest.mark.asyncio
async def test_a_second_open_version_is_refused(engine: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO tag_debounce_state (platform, conversation_id, last_allowed_at) "
            "VALUES ('signal', 'g1', 1)"
        ))
    with pytest.raises(sa.exc.IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(sa.text(
                "INSERT INTO row_history (table_name, row_key, op, image, recorded_at) "
                "VALUES ('tag_debounce_state', "
                "'{\"platform\": \"signal\", \"conversation_id\": \"g1\"}', 'insert', "
                "'{}', clock_timestamp())"
            ))


@pytest.mark.asyncio
async def test_capture_off_records_nothing(engine: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        await conn.execute(sa.text(
            "INSERT INTO tag_debounce_state (platform, conversation_id, last_allowed_at) "
            "VALUES ('signal', 'g1', 1)"
        ))
    async with engine.begin() as conn:
        await conn.execute(sa.text(
            "INSERT INTO tag_debounce_state (platform, conversation_id, last_allowed_at) "
            "VALUES ('signal', 'g2', 1)"
        ))
    chain = await _chain(engine, "tag_debounce_state")
    assert [r.image["conversation_id"] for r in chain] == ["g2"]


@pytest.mark.asyncio
async def test_a_truncate_is_refused_unless_capture_is_off(engine: Any) -> None:
    with pytest.raises(sa.exc.DBAPIError, match="would bypass row_history"):
        async with engine.begin() as conn:
            await conn.execute(sa.text("TRUNCATE tag_debounce_state"))
    async with engine.begin() as conn:
        await conn.execute(sa.text(f"SET LOCAL {CAPTURE_SETTING} = 'off'"))
        await conn.execute(sa.text("TRUNCATE tag_debounce_state"))


_MANAGED_ROWS = {
    "managed_person": {"person_id": "generated-history-person", "display_name": "Generated Name"},
    "managed_account": {"account_id": "11111111-1111-4111-8111-111111111199",
                        "person_id": "generated-history-person", "platform": "telegram"},
    "managed_identifier": {"platform": "telegram", "kind": "user_id", "value": "generated-id",
                           "account_id": "11111111-1111-4111-8111-111111111199"},
    "managed_alias": {"former_person_id": "generated-former",
                      "person_id": "generated-history-person"},
    "managed_membership": {"person_id": "generated-history-person", "scope_kind": "room",
                           "scope_id": "generated-room", "state": "member", "source": "generated"},
    "managed_membership_support": {"person_id": "generated-history-person", "scope_kind": "room",
                                   "scope_id": "generated-room", "source": "generated"},
    "managed_operation": {"operation_id": "generated-op", "kind": "generated", "state": "pending"},
    "managed_authority_block": {"subject_id": "generated-history-person",
                                "operation_id": "generated-op"},
    "access_statement": {"subject_id": "generated-history-person", "action": "speak",
                         "resource_kind": "group_room", "resource_key": "signal/generated-room",
                         "effect": "allow", "source": "authored", "operation_id": "generated-op"},
    "managed_identity_hold": {"person_id": "generated-history-person",
                              "operation_id": "generated-op"},
    "managed_link_request": {"request_id": "generated-request", "snapshot": {"state": "pending"}},
    "managed_observation": {"service": "generated", "collection": "generated",
                            "scope_kind": "room", "scope_id": "generated-room", "observed_ms": 1,
                            "operation_id": "generated-op", "effect": "generated"},
    "managed_scoped_name": {"person_id": "generated-history-person", "scope_kind": "room",
                            "scope_id": "generated-room", "nickname": "Generated Nick",
                            "operation_id": "generated-op"},
    "setting": {"name": "generated.setting", "text_value": "generated",
                "operation_id": "generated-op"},
}


@pytest.mark.parametrize("table", list(_MANAGED_ROWS))
async def test_managed_state_remains_readable_at_its_original_instant(engine, table):
    async with engine.begin() as conn:
        if table != "managed_person":
            await conn.execute(METADATA.tables["managed_person"].insert().values(
                **_MANAGED_ROWS["managed_person"]))
        if table == "managed_identifier":
            await conn.execute(METADATA.tables["managed_account"].insert().values(
                **_MANAGED_ROWS["managed_account"]))
        if table in ("managed_scoped_name", "setting"):
            await conn.execute(METADATA.tables["managed_operation"].insert().values(
                **_MANAGED_ROWS["managed_operation"]))
        await conn.execute(METADATA.tables[table].insert().values(**_MANAGED_ROWS[table]))
    before = await _now(engine)
    async with engine.begin() as conn:
        await conn.execute(METADATA.tables[table].delete())
    held = await _held(engine, table, before)
    assert len(held) == 1
    assert all(held[0][k] == v for k, v in _MANAGED_ROWS[table].items())
    assert await _held(engine, table, await _now(engine)) == []
    assert [r.op for r in await _chain(engine, table)] == ["insert", "delete"]


async def test_link_approval_history_keeps_provenance_without_copying_private_nonces(engine):
    from nora.infra.sql.account_links import SqlLinkRequests, _snapshot
    from tests.unit.test_account_linking_state import LEFT, NONCES, NOW, decision, pending, proof

    store = SqlLinkRequests(engine)
    link = pending()
    await store.create(link, nonces=NONCES)
    before = await _now(engine)
    await store.decide(decision(link, LEFT), proof(LEFT), now=NOW + timedelta(seconds=2))
    [prior] = await _held(engine, "managed_link_request", before)
    assert prior["snapshot"] == _snapshot(link)
    current = await store.get(link.request_id)
    assert current is not None and LEFT in current.approved
    [after] = await _held(engine, "managed_link_request", await _now(engine))
    assert after["snapshot"] == _snapshot(current)
    async with engine.connect() as conn:
        history = (await conn.execute(sa.text(
            "SELECT table_name, image FROM row_history WHERE table_name LIKE 'managed_%'"
        ))).all()
        deliveries = (await conn.execute(sa.select(METADATA.tables["managed_link_delivery"]))).all()
        recorded = await conn.scalar(sa.select(
            METADATA.tables["managed_link_decision"].c.recorded_at))
    assert len(deliveries) == 2 and recorded is not None
    async with engine.connect() as conn:
        prior_decisions = [row async for part in append_only_as_of(
            conn, "managed_link_decision", before) for row in part]
        decisions = [row async for part in append_only_as_of(
            conn, "managed_link_decision", await _now(engine)) for row in part]
        sent = [row async for part in append_only_as_of(
            conn, "managed_link_delivery", before) for row in part]
    assert prior_decisions == [] and len(decisions) == 1
    assert {r["nonce"] for r in sent} == set(NONCES.values())
    assert all(nonce not in json.dumps([r.image for r in history]) for nonce in NONCES.values())
    assert not any(r.table_name == "managed_link_delivery" for r in history)


