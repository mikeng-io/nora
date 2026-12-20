"""Shared contract for `StatementRecord` (`FakeStatementRecord` and `SqlStatementRecord`)
plus direct PostgreSQL constraint checks on `access_statement` and `managed_authority_block`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from nora.domain.access_contract import (
    ANYONE,
    Action,
    Effect,
    Identity,
    ResourceAddress,
    ResourceKind,
    Statement,
    authored,
    derived_from,
)
from nora.domain.managed import ManagedError, OutcomeStatus
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema_managed import ACCESS_STATEMENT, MANAGED_AUTHORITY_BLOCK
from nora.infra.sql.statement_record import SqlStatementRecord
from nora.people.domain.statement_record import StatementRecord
from nora.testing.statement_record import FakeStatementRecord

ALICE = Identity("person_alice")
BOB = Identity("person_bob")
WS = ResourceAddress(ResourceKind.WORKSPACE, "default")
UNIT = ResourceAddress(ResourceKind.UNIT, "unit-a")
SPACE = ResourceAddress(ResourceKind.SPACE, "discord/g-1")
ROOM = ResourceAddress(ResourceKind.GROUP_ROOM, "signal/conv-1")
ROSTER_A = derived_from('sync:["discord","g-1"]')
ROSTER_B = derived_from('sync:["signal","conv-1"]')


@pytest.fixture(params=["memory", "sql"])
async def record(request: Any, clean_pg_url: str) -> AsyncIterator[StatementRecord]:
    if request.param == "memory":
        yield FakeStatementRecord()
        return
    engine = create_sql_engine(clean_pg_url)
    try:
        yield SqlStatementRecord(engine)
    finally:
        await engine.dispose()


async def test_add_release_and_idempotent_repeat(record: StatementRecord) -> None:
    s1 = Statement(ALICE, Action.SPEAK, ROOM, Effect.ALLOW, authored())
    s2 = Statement(ANYONE, Action.VIEW, SPACE, Effect.ALLOW, authored())
    assert (await record.change(add=(s1, s2), operation_id="op-1")).status is OutcomeStatus.COMPLETE
    # Repeating the exact same add is harmless (no duplicate rows, no error).
    assert (await record.change(add=(s1, s2), operation_id="op-1")).status is OutcomeStatus.COMPLETE
    assert set(await record.all_statements()) == {s1, s2}

    # Releasing s1 removes only s1; repeating release of an absent row is harmless.
    assert (
        await record.change(release=(s1,), operation_id="op-2")
    ).status is OutcomeStatus.COMPLETE
    assert (
        await record.change(release=(s1,), operation_id="op-2")
    ).status is OutcomeStatus.COMPLETE
    assert set(await record.all_statements()) == {s2}


async def test_distinct_sources_hold_independently(record: StatementRecord) -> None:
    manual = Statement(ALICE, Action.SPEAK, ROOM, Effect.ALLOW, authored())
    synced = Statement(ALICE, Action.SPEAK, ROOM, Effect.ALLOW, ROSTER_A)
    other = Statement(ALICE, Action.SPEAK, ROOM, Effect.ALLOW, ROSTER_B)
    assert (
        await record.change(add=(manual, synced, other), operation_id="op-1")
    ).status is OutcomeStatus.COMPLETE
    assert set(await record.all_statements()) == {manual, synced, other}

    assert (
        await record.change(release=(synced,), operation_id="op-2")
    ).status is OutcomeStatus.COMPLETE
    assert set(await record.all_statements()) == {manual, other}


async def test_narrow_writes_person_and_anyone_blocks_cleared_together(
    record: StatementRecord,
) -> None:
    s_alice = Statement(ALICE, Action.SPEAK, ROOM, Effect.DENY, authored())
    s_open = Statement(ANYONE, Action.SPEAK, ROOM, Effect.ALLOW, authored())
    assert (
        await record.change(add=(s_open,), operation_id="op-1")
    ).status is OutcomeStatus.COMPLETE
    assert await record.blocked_subjects() == frozenset()

    assert (
        await record.change(add=(s_alice,), narrow=(ALICE,), operation_id="op-2")
    ).status is OutcomeStatus.COMPLETE
    assert await record.blocked_subjects() == frozenset({ALICE})

    # Narrowing *anyone* adds the NULL/ANYONE block alongside existing person blocks.
    assert (
        await record.change(release=(s_open,), narrow=(ANYONE,), operation_id="op-3")
    ).status is OutcomeStatus.COMPLETE
    assert await record.blocked_subjects() == frozenset({ALICE, ANYONE})

    # Repeating a narrow for an already-blocked subject is idempotent.
    assert (
        await record.change(narrow=(ALICE, ANYONE), operation_id="op-4")
    ).status is OutcomeStatus.COMPLETE
    assert await record.blocked_subjects() == frozenset({ALICE, ANYONE})

    assert (await record.clear_blocks()).status is OutcomeStatus.COMPLETE
    assert await record.blocked_subjects() == frozenset()


async def test_consolidate_moves_statements_and_blocks_preserving_allow_and_deny(
    record: StatementRecord,
) -> None:
    shared_allow = Statement(ALICE, Action.SPEAK, ROOM, Effect.ALLOW, authored())
    former_dup = Statement(BOB, Action.SPEAK, ROOM, Effect.ALLOW, authored())
    former_deny = Statement(BOB, Action.SPEAK, ROOM, Effect.DENY, authored())
    former_roster = Statement(BOB, Action.VIEW, SPACE, Effect.ALLOW, ROSTER_A)
    open_stmt = Statement(ANYONE, Action.VIEW, ROOM, Effect.ALLOW, authored())

    assert (
        await record.change(
            add=(shared_allow, former_dup, former_deny, former_roster, open_stmt),
            narrow=(BOB, ANYONE),
            operation_id="op-seed",
        )
    ).status is OutcomeStatus.COMPLETE

    assert (
        await record.consolidate(survivor=ALICE.id, former=BOB.id)
    ).status is OutcomeStatus.COMPLETE
    # Consolidate is idempotent on replay.
    assert (
        await record.consolidate(survivor=ALICE.id, former=BOB.id)
    ).status is OutcomeStatus.COMPLETE

    expected = {
        shared_allow,
        Statement(ALICE, Action.SPEAK, ROOM, Effect.DENY, authored()),
        Statement(ALICE, Action.VIEW, SPACE, Effect.ALLOW, ROSTER_A),
        open_stmt,
    }
    assert set(await record.all_statements()) == expected
    assert await record.blocked_subjects() == frozenset({ALICE, ANYONE})


@pytest.mark.parametrize(
    "bad",
    [
        Statement(ANYONE, Action.SPEAK, ROOM, Effect.DENY, authored()),
        Statement(ANYONE, Action.DIRECT, UNIT, Effect.ALLOW, authored()),
        Statement(ANYONE, Action.MANAGE_MEMBERS, UNIT, Effect.ALLOW, authored()),
        Statement(ALICE, Action.DIRECT, ROOM, Effect.ALLOW, authored()),
        Statement(ALICE, Action.DIRECT, SPACE, Effect.ALLOW, authored()),
        Statement(ALICE, Action.DIRECT, WS, Effect.ALLOW, authored()),
        Statement(
            ALICE,
            Action.SPEAK,
            ResourceAddress(ResourceKind.DIRECT_ROOM, ALICE.id),
            Effect.ALLOW,
            authored(),
        ),
    ],
)
async def test_invalid_statements_are_refused(
    record: StatementRecord, bad: Statement
) -> None:
    outcome = await record.change(add=(bad,), operation_id="op-bad")
    assert outcome.status is OutcomeStatus.DENIED
    assert await record.all_statements() == ()


async def test_derived_source_cannot_collide_with_authored(record: StatementRecord) -> None:
    bad = Statement(ALICE, Action.SPEAK, ROOM, Effect.ALLOW, derived_from("authored"))
    with pytest.raises(ManagedError):
        await record.change(add=(bad,), operation_id="op-bad-src")


# ---------------------------------------------------------------------------
# PostgreSQL's own CHECK and NULLS NOT DISTINCT constraints
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "row",
    [
        # Invalid action
        {
            "subject_id": "person_a",
            "action": "member",
            "resource_kind": "group_room",
            "resource_key": "signal/c1",
            "effect": "allow",
            "source": "authored",
            "operation_id": "op-1",
        },
        # Invalid resource_kind (direct_room is never stored as a statement)
        {
            "subject_id": "person_a",
            "action": "speak",
            "resource_kind": "direct_room",
            "resource_key": "person_a",
            "effect": "allow",
            "source": "authored",
            "operation_id": "op-1",
        },
        # Invalid effect
        {
            "subject_id": "person_a",
            "action": "speak",
            "resource_kind": "group_room",
            "resource_key": "signal/c1",
            "effect": "grant",
            "source": "authored",
            "operation_id": "op-1",
        },
        # *anyone* denied
        {
            "subject_id": None,
            "action": "speak",
            "resource_kind": "group_room",
            "resource_key": "signal/c1",
            "effect": "deny",
            "source": "authored",
            "operation_id": "op-1",
        },
        # *anyone* management action
        {
            "subject_id": None,
            "action": "manage_grants",
            "resource_kind": "unit",
            "resource_key": "unit-a",
            "effect": "allow",
            "source": "authored",
            "operation_id": "op-1",
        },
        # *anyone* direct
        {
            "subject_id": None,
            "action": "direct",
            "resource_kind": "unit",
            "resource_key": "unit-a",
            "effect": "allow",
            "source": "authored",
            "operation_id": "op-1",
        },
        # direct allow on workspace (only deny_direct is legal on workspace)
        {
            "subject_id": "person_a",
            "action": "direct",
            "resource_kind": "workspace",
            "resource_key": "default",
            "effect": "allow",
            "source": "authored",
            "operation_id": "op-1",
        },
        # direct on group_room
        {
            "subject_id": "person_a",
            "action": "direct",
            "resource_kind": "group_room",
            "resource_key": "signal/c1",
            "effect": "allow",
            "source": "authored",
            "operation_id": "op-1",
        },
        # blank subject_id
        {
            "subject_id": "   ",
            "action": "speak",
            "resource_kind": "group_room",
            "resource_key": "signal/c1",
            "effect": "allow",
            "source": "authored",
            "operation_id": "op-1",
        },
    ],
)
async def test_postgres_check_constraints_refuse_invalid_rows(
    clean_pg_url: str, row: dict[str, Any]
) -> None:
    engine = create_sql_engine(clean_pg_url)
    try:
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(sa.insert(ACCESS_STATEMENT).values(**row))
    finally:
        await engine.dispose()


async def test_postgres_unique_nulls_not_distinct_blocks_duplicate_anyone_rows(
    clean_pg_url: str,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    try:
        row = {
            "subject_id": None,
            "action": "speak",
            "resource_kind": "group_room",
            "resource_key": "signal/c1",
            "effect": "allow",
            "source": "authored",
            "operation_id": "op-1",
        }
        async with engine.begin() as conn:
            await conn.execute(sa.insert(ACCESS_STATEMENT).values(**row))
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(
                    sa.insert(ACCESS_STATEMENT).values(**{**row, "operation_id": "op-2"})
                )

        # Same NULLS NOT DISTINCT protection on managed_authority_block for *anyone*.
        async with engine.begin() as conn:
            await conn.execute(
                sa.insert(MANAGED_AUTHORITY_BLOCK).values(subject_id=None, operation_id="op-1")
            )
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(
                    sa.insert(MANAGED_AUTHORITY_BLOCK).values(subject_id=None, operation_id="op-2")
                )
    finally:
        await engine.dispose()
