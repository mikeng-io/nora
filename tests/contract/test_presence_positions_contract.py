"""Contract suite for `PresencePositionsStore.read_positions` (fake and real Postgres)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
import sqlalchemy as sa

from nora.domain.presence import PositionTarget, PresenceFix, PresencePositionsStore, WireState
from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.graph_revocation_schema import GRAPH_RESTORE_REVOCATION
from nora.infra.sql.presence import PresenceStore
from nora.infra.sql.schema import PRESENCE_FIXES
from nora.testing.presence import FakePresenceStore


@dataclass
class _Harness:
    store: PresencePositionsStore
    add_fix: Callable[..., Awaitable[int]]
    add_state: Callable[..., Awaitable[None]]
    hide_fix: Callable[[str, int], Awaitable[None]]


def _fix(
    *,
    person_id: str,
    circle_id: str,
    ts: int,
    lat: float = 22.30,
    lng: float = 114.17,
    accuracy_m: float | None = 15.0,
    wire_state: WireState = WireState.LIVE,
    is_driving: bool | None = False,
) -> PresenceFix:
    return PresenceFix(
        circle_id=circle_id,
        person_id=person_id,
        ts=ts,
        lat=lat,
        lng=lng,
        wire_state=wire_state,
        recorded_at=ts,
        accuracy_m=accuracy_m,
        is_driving=is_driving,
        battery=77.0,
        address="Never Returned St",
        speed_kmh=42.0,
        arrived_ms=ts - 60_000,
    )


@pytest.fixture(params=["fake", "sql"])
async def harness(_pg_engine_scope: Any, request: pytest.FixtureRequest) -> Any:
    if request.param == "fake":
        fake = FakePresenceStore()

        async def _add_fix(fix: PresenceFix, *, unit: str | None) -> int:
            return await fake.record_fix(fix=fix, unit=unit)

        async def _add_state(circle_id: str, person_id: str, state: str, at_ms: int) -> None:
            await fake.record_member_state(
                circle_id=circle_id, person_id=person_id, state=state, at_ms=at_ms,
            )

        async def _hide_fix(unit: str, fix_id: int) -> None:
            fake.hide_fix(unit=unit, fix_id=fix_id)

        yield _Harness(fake, _add_fix, _add_state, _hide_fix)
        await fake.aclose()
    else:
        clean_pg_url = request.getfixturevalue("clean_pg_url")
        engine = create_sql_engine(clean_pg_url)
        sql_store = PresenceStore(engine)

        async def _sql_add_fix(fix: PresenceFix, *, unit: str | None) -> int:
            async with engine.begin() as conn:
                row_id = await conn.scalar(
                    sa.insert(PRESENCE_FIXES)
                    .values(
                        circle_id=fix.circle_id,
                        person_id=fix.person_id,
                        unit=unit,
                        ts=fix.ts,
                        lat=fix.lat,
                        lng=fix.lng,
                        accuracy_m=fix.accuracy_m,
                        is_driving=None if fix.is_driving is None else int(fix.is_driving),
                        battery=fix.battery,
                        address=fix.address,
                        speed_kmh=fix.speed_kmh,
                        arrived_ms=fix.arrived_ms,
                        wire_state=fix.wire_state.value,
                        recorded_at=fix.recorded_at,
                    )
                    .returning(PRESENCE_FIXES.c.id)
                )
            assert row_id is not None
            return int(row_id)

        async def _sql_add_state(circle_id: str, person_id: str, state: str, at_ms: int) -> None:
            await sql_store.record_member_state(
                circle_id=circle_id, person_id=person_id, state=state, at_ms=at_ms,
            )

        async def _sql_hide_fix(unit: str, fix_id: int) -> None:
            async with engine.begin() as conn:
                await conn.execute(
                    sa.insert(GRAPH_RESTORE_REVOCATION).values(
                        unit=unit, key_kind="presence_fixes", key_value=str(fix_id),
                    )
                )

        yield _Harness(sql_store, _sql_add_fix, _sql_add_state, _sql_hide_fix)
        await sql_store.aclose()


async def test_admission_unit_circle_hidden_and_former_id_rules(harness: _Harness) -> None:
    # Older admitted fix in unit u1 and shared circle c1.
    await harness.add_fix(
        _fix(person_id="bob", circle_id="c1", ts=10_000, lat=22.10, lng=114.10, accuracy_m=20.0),
        unit="u1",
    )
    # Newer fixes that must all be skipped: rough (>100m), null accuracy, non-live, hidden,
    # wrong unit, null unit, unshared circle.
    await harness.add_fix(
        _fix(person_id="bob", circle_id="c1", ts=20_000, lat=22.20, lng=114.20, accuracy_m=150.0),
        unit="u1",
    )
    await harness.add_fix(
        _fix(person_id="bob", circle_id="c1", ts=21_000, lat=22.21, lng=114.21, accuracy_m=None),
        unit="u1",
    )
    await harness.add_fix(
        _fix(
            person_id="bob", circle_id="c1", ts=22_000, lat=22.22, lng=114.22,
            wire_state=WireState.STALE,
        ),
        unit="u1",
    )
    hidden_id = await harness.add_fix(
        _fix(person_id="bob", circle_id="c1", ts=23_000, lat=22.23, lng=114.23, accuracy_m=10.0),
        unit="u1",
    )
    await harness.hide_fix("u1", hidden_id)
    await harness.add_fix(
        _fix(person_id="bob", circle_id="c1", ts=24_000, lat=22.24, lng=114.24, accuracy_m=10.0),
        unit="u_other",
    )
    await harness.add_fix(
        _fix(person_id="bob", circle_id="c1", ts=25_000, lat=22.25, lng=114.25, accuracy_m=10.0),
        unit=None,
    )
    await harness.add_fix(
        _fix(person_id="bob", circle_id="c_other", ts=26_000, lat=22.26, lng=114.26),
        unit="u1",
    )
    # Alice's newest admitted fix lives under a former id.
    await harness.add_fix(
        _fix(
            person_id="alice-old", circle_id="c1", ts=30_000, lat=22.31, lng=114.31,
            accuracy_m=100.0, is_driving=True,
        ),
        unit="u1",
    )
    await harness.add_state("c1", "bob", "live", 10_000)
    await harness.add_state("c1", "bob", "sharing_off", 25_000)
    await harness.add_state("c1", "alice-old", "live", 30_000)

    result = await harness.store.read_positions([
        PositionTarget("bob", ("bob",), frozenset({"c1"}), frozenset({"u1"})),
        PositionTarget("alice", ("alice", "alice-old"), frozenset({"c1"}), frozenset({"u1"})),
    ])

    bob_fix = result["bob"].fixes["c1"]
    assert bob_fix.ts == 10_000
    assert bob_fix.lat == 22.10
    assert bob_fix.address is None and bob_fix.battery is None and bob_fix.speed_kmh is None
    assert bob_fix.arrived_ms == bob_fix.ts - 60_000
    assert result["bob"].states == {"c1": WireState.SHARING_OFF}

    alice_fix = result["alice"].fixes["c1"]
    assert alice_fix.ts == 30_000
    assert alice_fix.accuracy_m == 100.0
    assert alice_fix.is_driving is True
    assert result["alice"].states == {"c1": WireState.LIVE}


async def test_empty_targets_returns_empty_mapping(harness: _Harness) -> None:
    assert await harness.store.read_positions([]) == {}


async def test_lateral_newest_admitted_across_family_units_circles_and_history(
    harness: _Harness,
) -> None:
    def _lat(step: int) -> float:
        return 10.0 + step * 0.01

    # Seed older history across two family members and two units; newest admitted row
    # lives under former id in unit u2, while newer rough/hidden rows sit on top.
    for idx, ts in enumerate(range(1_000, 10_000, 1_000), start=1):
        await harness.add_fix(
            _fix(person_id="bob", circle_id="c1", ts=ts, lat=_lat(idx), lng=20.0),
            unit="u1",
        )
    await harness.add_fix(
        _fix(person_id="bob", circle_id="c1", ts=15_000, lat=_lat(15), lng=20.0),
        unit="u1",
    )
    await harness.add_fix(
        _fix(person_id="bob-old", circle_id="c1", ts=18_000, lat=_lat(18), lng=20.0),
        unit="u2",
    )
    # Newer non-admitted and hidden fixes on top of bob-old in u2 must be skipped.
    await harness.add_fix(
        _fix(person_id="bob-old", circle_id="c1", ts=19_000, lat=_lat(19), accuracy_m=150.0),
        unit="u2",
    )
    hidden = await harness.add_fix(
        _fix(person_id="bob-old", circle_id="c1", ts=20_000, lat=_lat(20), accuracy_m=10.0),
        unit="u2",
    )
    await harness.hide_fix("u2", hidden)
    # Tie on ts=25_000 in c2 across u1 and u2: higher row id (u2) wins deterministically.
    await harness.add_fix(
        _fix(person_id="bob", circle_id="c2", ts=25_000, lat=_lat(25), lng=20.0),
        unit="u1",
    )
    await harness.add_fix(
        _fix(person_id="bob", circle_id="c2", ts=25_000, lat=_lat(26), lng=20.0),
        unit="u2",
    )
    # Person with only non-admitted fixes produces no fix entry.
    await harness.add_fix(
        _fix(person_id="carol", circle_id="c1", ts=30_000, accuracy_m=500.0),
        unit="u1",
    )

    result = await harness.store.read_positions([
        PositionTarget(
            "bob", ("bob", "bob-old"), frozenset({"c1", "c2"}), frozenset({"u1", "u2"}),
        ),
        PositionTarget("carol", ("carol",), frozenset({"c1"}), frozenset({"u1"})),
    ])

    assert result["bob"].fixes["c1"].ts == 18_000
    assert result["bob"].fixes["c1"].lat == _lat(18)
    assert result["bob"].fixes["c2"].ts == 25_000
    assert result["bob"].fixes["c2"].lat == _lat(26)
    assert result["carol"].fixes == {}


async def test_sql_read_positions_uses_one_connection_and_at_most_two_statements(
    clean_pg_url: str,
) -> None:
    engine = create_sql_engine(clean_pg_url)
    store = PresenceStore(engine)
    connects = 0
    statements: list[str] = []

    def _on_connect(*_args: Any) -> None:
        nonlocal connects
        connects += 1

    def _on_sql(_conn: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        statements.append(statement)

    try:
        async with engine.begin() as conn:
            for idx in range(5):
                pid = f"person-{idx}"
                await conn.execute(
                    sa.insert(PRESENCE_FIXES).values(
                        circle_id="c1",
                        person_id=pid,
                        unit="u1",
                        ts=10_000 + idx,
                        lat=22.3 + idx * 0.01,
                        lng=114.1,
                        accuracy_m=15.0,
                        is_driving=0,
                        wire_state="live",
                        recorded_at=10_000 + idx,
                    )
                )
        for idx in range(5):
            await store.record_member_state(
                circle_id="c1", person_id=f"person-{idx}", state="live", at_ms=10_000 + idx,
            )

        sa.event.listen(engine.sync_engine, "checkout", _on_connect)
        sa.event.listen(engine.sync_engine, "before_cursor_execute", _on_sql)
        try:
            targets = [
                PositionTarget(
                    f"person-{i}", (f"person-{i}",), frozenset({"c1"}), frozenset({"u1"}),
                )
                for i in range(5)
            ]
            result = await store.read_positions(targets)
        finally:
            sa.event.remove(engine.sync_engine, "checkout", _on_connect)
            sa.event.remove(engine.sync_engine, "before_cursor_execute", _on_sql)

        assert len(result) == 5
        assert connects == 1
        assert len(statements) == 2
        assert all("FOR UPDATE" not in sql.upper() for sql in statements)
    finally:
        await store.aclose()
