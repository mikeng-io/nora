"""What a round of the statistics asks the database when nothing is new."""

from __future__ import annotations

from collections import Counter

import sqlalchemy as sa

from nora.infra.sql.engine import create_sql_engine
from nora.infra.sql.schema import ROLLUP_DAYBOOK, ROLLUP_RESPONSE, ROLLUP_TIE
from tests.infra.rollup_fixtures import RollupFixture

_DAY = 86_400_000
_START = 1_790_000_000_000
_DAYS = 6


async def test_a_run_with_nothing_new_asks_nothing_per_stored_row(clean_pg_url):
    """The work follows what is new: no statement repeats once per settled row, and nothing is
    written to the registry, where even an unchanged entry would dirty its page every round."""
    engine = create_sql_engine(clean_pg_url)
    record = RollupFixture(engine, people=("a", "b"))
    for day in range(_DAYS):
        at = _START + day * _DAY
        await record.message("signal", at, person="a")
        await record.message("signal", at + 1_000, person="b", quoted_ts=at)
        await record.message("discord", at + 2_000, is_nora=1)
    through = _START + (_DAYS + 1) * _DAY
    build = await record.runner.rebuild(through_ms=through)
    await record.runner.run(build_id=build, through_ms=through)
    asked: Counter[str] = Counter()

    def count(_conn, _cursor, statement, *_rest) -> None:
        asked[statement] += 1

    sa.event.listen(engine.sync_engine, "before_cursor_execute", count)
    report = await record.runner.run(build_id=build, through_ms=through)
    sa.event.remove(engine.sync_engine, "before_cursor_execute", count)
    assert not any(n for unit in report.units for n in unit.changes.values())
    for table in (ROLLUP_DAYBOOK, ROLLUP_RESPONSE):  # positive control: rows a read could follow
        assert len(await record.store.rows(table=table, build_id=build)) >= _DAYS
    assert await record.store.rows(table=ROLLUP_TIE, build_id=build)
    assert asked and max(asked.values()) <= len(record.people), asked.most_common(3)
    assert not [statement for statement in asked if statement.startswith("INSERT INTO registry")]
    await engine.dispose()
