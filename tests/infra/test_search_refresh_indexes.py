"""A write that refreshes search finds its rows by index, however large the graph is."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves the imported scenario fixture.
import pytest
import sqlalchemy as sa

from tests.infra.test_retrieval_scope import UNIT, scenario  # noqa: F401

_READ = ("registry", "messages", "graph_search", "graph_exchange", "claim")


async def _scans(conn) -> dict[str, int]:
    rows = await conn.execute(sa.text(
        "SELECT relname, seq_scan FROM pg_stat_xact_user_tables WHERE relname = ANY(:names)",
    ), {"names": list(_READ)})
    return dict(rows.tuples().all())


@pytest.mark.parametrize(("table", "key", "change"), [
    ("claim", "id", "confidence = 'low'"),
    ("graph_exchange", "graph_id", "text = 'Generated words changed'"),
])
async def test_a_trigger_refresh_scans_no_whole_table(scenario, table, key, change) -> None:
    await scenario.claim("fact")
    await scenario.exchange("talk")
    row = "fact" if table == "claim" else "talk"
    async with scenario.engine.begin() as conn:
        # Small tables would be scanned anyway: this leaves a scan only where no index can serve.
        await conn.execute(sa.text("SET LOCAL enable_seqscan = off"))
        before = await _scans(conn)
        done = await conn.execute(sa.text(
            f"UPDATE {table} SET {change} WHERE unit = :unit AND {key} = :row",  # noqa: S608
        ), {"unit": UNIT, "row": row})
        assert done.rowcount == 1
        assert await _scans(conn) == before


async def test_no_trigger_passes_its_bare_table_name_to_the_refresh(scenario) -> None:
    async with scenario.engine.connect() as conn:
        bare = (await conn.scalars(sa.text(
            "SELECT proname FROM pg_proc WHERE prosrc ~ "
            r"'nora_graph_search_refresh\([^;]*TG_TABLE_NAME\s*\)'",
        ))).all()
    assert bare == []
