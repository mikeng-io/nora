"""A tracked or searchable write finds its rows by index, however large the graph is."""

from __future__ import annotations

# ruff: noqa: F811 - pytest resolves the imported scenario fixture.
import re

import pytest
import sqlalchemy as sa

from tests.infra.test_retrieval_scope import UNIT, scenario  # noqa: F401

_READ = ("registry", "messages", "graph_search", "graph_exchange", "claim")


async def _scans(conn) -> dict[str, int]:
    rows = await conn.execute(sa.text(
        "SELECT relname, seq_scan FROM pg_stat_xact_user_tables WHERE relname = ANY(:names)",
    ), {"names": list(_READ)})
    return dict(rows.all())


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


async def test_no_trigger_looks_a_row_up_by_its_bare_table_name(scenario) -> None:
    """A cast to `text` alone keeps the C collation, so only the named collation will do."""
    async with scenario.engine.connect() as conn:
        bodies = dict((await conn.execute(sa.text(
            "SELECT proname, prosrc FROM pg_proc WHERE prosrc ~ 'TG_TABLE_NAME'",
        ))).all())
    named = 'TG_TABLE_NAME::text COLLATE "default"'
    lookups = {
        name: re.findall(
            r"(?:nora_graph_search_refresh\([^;]*?|table_name = )(TG_TABLE_NAME[^,);\n]*?)"
            r"(?= AND |\)|,)", body,
        ) for name, body in bodies.items()
    }
    found = {name: set(uses) for name, uses in lookups.items() if uses}
    assert found == {
        "nora_graph_search_sync": {named}, "nora_episode_search_sync": {named},
        "nora_row_history": {named},
    }
