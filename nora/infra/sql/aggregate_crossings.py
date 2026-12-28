"""Publish baseline crossings by their registered aggregate identity."""

from collections.abc import Iterable
from datetime import UTC, datetime
from itertools import batched

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.domain.graph_stimuli import GraphStimulus
from nora.domain.mobility import Stay
from nora.infra.sql.aggregate_revocations import aggregate_unavailable
from nora.infra.sql.graph_revocations import graph_visible
from nora.infra.sql.graph_stimuli import SqlGraphStimuli
from nora.infra.sql.schema import PRESENCE_STAYS

#: Stays named in one statement: each takes four of the 32,767 parameters Postgres allows.
_STAYS_A_STATEMENT = 1_000


class SqlAggregateCrossings:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def publish_crossings(
        self, build: int, crossings: Iterable[tuple[str | None, Stay]],
    ) -> None:
        """Raise each unusual stay in the unit for which it is one."""
        table = PRESENCE_STAYS
        named = {(unit, s.subject_id, s.circle_id, s.started_ts, s.ended_ts)
                 for unit, s in crossings if unit is not None}
        if not named:
            return
        async with self._engine.begin() as conn:
            for keys in batched(sorted(named), _STAYS_A_STATEMENT):
                query = sa.select(
                    table.c.graph_id, table.c.unit, table.c.person_id, table.c.ended_ts,
                ).where(
                    table.c.build_id == build, table.c.state == "live",
                    table.c.graph_id.is_not(None),
                    graph_visible(table), ~aggregate_unavailable(table),
                    sa.tuple_(table.c.unit, table.c.subject_id, table.c.circle_id,
                              table.c.started_ts, table.c.ended_ts).in_(keys),
                )
                for row in (await conn.execute(query)):
                    at = datetime.fromtimestamp(row.ended_ts / 1000, UTC)
                    await SqlGraphStimuli.append_in(conn, GraphStimulus(
                        row.unit, "aggregate_crossing", row.graph_id, at, table.name,
                        identity=row.person_id, cues=("baseline_crossed",),
                        occurrence=at.isoformat(),
                    ))
