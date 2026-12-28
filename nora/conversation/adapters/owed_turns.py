"""The turns a person's portal lines are owed, read from the durable `turn` rows that run them:
one select by owner and line id, which takes no lock a runner holds."""

from __future__ import annotations

from collections.abc import Mapping
from typing import get_args

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.conversation.domain.direct_transcript import OwedTurn
from nora.domain.lineage import PORTAL
from nora.domain.turn_step import NO_MODEL, TurnStep
from nora.infra.sql.bridge_store import WORK_TERMINAL
from nora.infra.sql.schema import BRIDGE_WORK, DEPLOY_REVISION


class SqlOwedTurns:
    """`OwedTurns` on `bridge_work`: a portal line's turn names it by `message_row_id`, and its
    room's holder by `conversation_id`, as the intake recorded them."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def newest(
        self, owners: frozenset[str], line_ids: frozenset[int],
    ) -> Mapping[int, OwedTurn]:
        if not owners or not line_ids:
            return {}
        work = BRIDGE_WORK.c
        line = work.payload["message_row_id"].astext
        step = work.result["step"]
        d = DEPLOY_REVISION.c
        model = sa.select(d.settings["llm.model"].astext).order_by(
            d.started_at.desc(), d.id.desc()).limit(1).scalar_subquery()
        query = (
            sa.select(
                line.label("line"), work.id,
                ((work.state == "running") & (work.leased_until > sa.func.now())).label("working"),
                work.state.in_(sorted(WORK_TERMINAL)).label("ended"),
                # An earlier run's step stays on the row; only this run's is where she is now.
                sa.case((step["generation"].as_integer() == work.generation, step["at"].astext))
                .label("step"),
                # The row says it until its next claim, and her last start sooner that she has one.
                sa.func.coalesce((work.result["waiting_for"].astext == NO_MODEL) & (model == ""),
                                 sa.false()).label("lacks_model"),
            )
            .where(work.kind == "turn", work.platform == PORTAL, work.account_key == PORTAL,
                   work.conversation_id.in_(sorted(owners)),
                   line.in_(sorted(str(row_id) for row_id in line_ids)))
            .ext(distinct_on(line)).order_by(line, work.id.desc())
        )
        async with self._engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        return {int(row.line): OwedTurn(
            id=row.id, working=bool(row.working), ended=row.ended,
            step=row.step if row.step in get_args(TurnStep) else None,
            lacks_model=row.lacks_model) for row in rows}
