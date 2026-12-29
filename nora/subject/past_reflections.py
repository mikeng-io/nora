"""Read which reflections a saved database holds, and the id each has at another instant."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from nora.infra.sql import create_readonly_sql_engine
from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS_CLAIM
from nora.memory import WakeClaim, WakeGroup
from nora.subject.eval_evidence import EvidenceError


@dataclass(frozen=True)
class StimulusKey:
    """What of a stimulus names it in a pass id."""

    kind: str
    graph_id: str
    occurrence: str


@dataclass(frozen=True)
class PastReflection:
    pass_id: str
    claimed: datetime
    keys: tuple[StimulusKey, ...]

    def id_at(self, unit: str, instant: datetime) -> str:
        """The id a reflection of the shared rooms has when it takes these up at `instant`."""
        return WakeClaim(WakeGroup(unit, None), self.keys, instant, "settled").pass_id  # type: ignore[arg-type]


async def closed_reflections(
    url: str, unit: str, since: datetime, until: datetime,
) -> list[PastReflection]:
    """Every closed reflection of the unit's shared rooms taken up in `[since, until)`."""
    c = GRAPH_STIMULUS_CLAIM.c
    engine = create_readonly_sql_engine(url)
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(
                sa.select(c.pass_id, c.claimed, c.kind, c.graph_id, c.occurrence, c.state).where(
                    c.unit == unit, c.claimant == "wake", c.claimed >= since, c.claimed < until,
                    c.pass_id.is_not(None)))).all()
    except (sa.exc.SQLAlchemyError, OSError) as exc:
        raise EvidenceError(f"saved reflections unavailable ({type(exc).__name__})") from None
    finally:
        await engine.dispose()
    found: dict[str, list[Any]] = {}
    for row in rows:
        found.setdefault(row.pass_id, []).append(row)
    past = [
        PastReflection(pass_id, claims[0].claimed, tuple(
            StimulusKey(row.kind, row.graph_id, row.occurrence) for row in claims))
        for pass_id, claims in found.items() if all(row.state == "closed" for row in claims)
    ]
    # A direct room's pass, and one that has lost a claim since, does not answer to this id.
    return [one for one in past if one.id_at(unit, one.claimed) == one.pass_id]
