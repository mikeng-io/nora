"""How long 200,000 stored readings take to register. It measures the machine as well, so it runs
by name alone (`NAMED_TEST_FILES`)."""

from __future__ import annotations

from time import monotonic

import sqlalchemy as sa

from nora.infra.sql.schema import SOURCE_HEALTH
from nora.memory.app.register_stored_rows import RegisterStoredRows
from tests.infra.test_register_stored_rows import (
    AT,
    SqlStoredRows,
    _probes,
    _rollup_registration,
    engine,  # noqa: F401 - the fixture
)


async def test_places_200000_generated_readings_within_120_seconds(
    engine, record_property,  # noqa: F811 - the fixture
):
    await _probes(engine, 200_000)
    start = monotonic()
    report = await RegisterStoredRows(SqlStoredRows(engine, _rollup_registration().scope)).run()
    elapsed = monotonic() - start
    record_property("registration_seconds", f"{elapsed:.3f}")
    assert report["source_health"].registered == 200_000
    async with engine.connect() as conn:
        count = await conn.scalar(sa.select(sa.func.count()).select_from(SOURCE_HEALTH).where(
            SOURCE_HEALTH.c.units.is_not(None), SOURCE_HEALTH.c.recorded_at == AT,
        ))
    assert count == 200_000
    assert elapsed < 120, f"registration took {elapsed:.1f}s"
