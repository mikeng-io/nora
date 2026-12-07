"""Body-free census projection for graph-wake diagnostics."""

from typing import Any

import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM
from nora.infra.sql.graph_revocations import graph_visible, visible_message_parent
from nora.infra.sql.schema import MESSAGES
from nora.subject.effects import frozen_reads

_STIMULUS_KEY = ("unit", "kind", "graph_id", "occurrence")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _latest(values: list[Any]) -> Any:
    present = [value for value in values if value is not None]
    return max(present) if present else None


async def wake_census_read(
    engine: Any,
) -> tuple[list[dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    """One SQL read of the wake census and its body-free diagnostic projection."""
    claim = GRAPH_STIMULUS_CLAIM.alias("claim")
    stimulus = GRAPH_STIMULUS.alias("stimulus")
    key_match = sa.and_(*(stimulus.c[name] == claim.c[name] for name in _STIMULUS_KEY))
    origin_match = sa.and_(MESSAGES.c.unit == claim.c.unit,
                           MESSAGES.c.graph_id == claim.c.graph_id, visible_message_parent())
    stmt = (sa.select(
        claim.c.unit, claim.c.pass_id, claim.c.kind, claim.c.graph_id, claim.c.occurrence,
        claim.c.state, claim.c.attempts, claim.c.claimed, claim.c.settled,
        stimulus.c.source, stimulus.c.eligible_at, stimulus.c.recorded_at,
        MESSAGES.c.id.label("origin_row_id"), MESSAGES.c.platform_message_id,
        graph_visible(stimulus).label("stimulus_visible"),
    ).select_from(claim.join(stimulus, key_match).outerjoin(MESSAGES, origin_match))
     .where(claim.c.claimant == "wake")
     .order_by(claim.c.claimed, claim.c.unit, claim.c.pass_id,
               claim.c.kind, claim.c.graph_id, claim.c.occurrence))
    async with engine.connect() as conn:
        rows = [dict(row) for row in (await conn.execute(stmt)).mappings().all()]

    claims: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    passes: dict[tuple[str, str], list[dict[str, Any]]] = {}
    origins: dict[tuple[str, str, str, str, str], set[tuple[int, str | None]]] = {}
    for row in rows:
        pass_key = (row["unit"], row["pass_id"])
        stimulus_key = (*pass_key, row["kind"], row["graph_id"], row["occurrence"])
        if stimulus_key not in claims:
            claims[stimulus_key] = row
            passes.setdefault(pass_key, []).append(row)
        if row["origin_row_id"] is not None:
            origins.setdefault(stimulus_key, set()).add(
                (row["origin_row_id"], row["platform_message_id"]))

    ledger: list[dict[str, Any]] = []
    projections: dict[tuple[str, str], dict[str, Any]] = {}
    for (unit, pass_id), pass_rows in passes.items():
        claimed = min(row["claimed"] for row in pass_rows)
        settled = _latest([row["settled"] for row in pass_rows])
        closed = all(row["state"] == "closed" for row in pass_rows)
        ledger.append({
            "id": pass_id, "unit": unit, "claimed": claimed, "settled": settled,
            "closed": closed, "at_ms": int(claimed.timestamp() * 1000),
            "reason": "graph_wake",
        })
        stimuli = []
        visible_rows = [row for row in pass_rows if row["stimulus_visible"]]
        for row in visible_rows:
            stimulus_key = (unit, pass_id, row["kind"], row["graph_id"], row["occurrence"])
            candidates = origins.get(stimulus_key, set())
            origin = ("unavailable" if len(candidates) != 1 else {
                "row_id": next(iter(candidates))[0],
                "platform_message_id": next(iter(candidates))[1],
            })
            stimuli.append({
                "kind": row["kind"],
                "key": {"graph_id": row["graph_id"], "occurrence": row["occurrence"]},
                "source": row["source"],
                "eligible_at": _iso(row["eligible_at"]),
                "recorded_at": _iso(row["recorded_at"]),
                "claim": {
                    "state": row["state"], "attempts": row["attempts"],
                    "claimed": _iso(row["claimed"]), "settled": _iso(row["settled"]),
                },
                "origin": origin,
            })
        projections[(unit, pass_id)] = {
            "unit": unit,
            "pass_id": pass_id,
            "claimed": _iso(min((row["claimed"] for row in visible_rows), default=None)),
            "settled": _iso(_latest([row["settled"] for row in visible_rows])),
            "claim_states": sorted({row["state"] for row in pass_rows}),
            "attempts": sum(int(row["attempts"]) for row in pass_rows),
            "stimuli": stimuli,
        }
    return ledger, projections


async def wake_wait_diagnostic(engine: Any, unit: str) -> dict[str, Any]:
    """One unit's wake passes and its stimuli no wake has claimed, body-free.

    Both reads share one REPEATABLE READ cut: a claim committed between
    them must not drop its stimulus from both lists.
    """
    async with frozen_reads(engine) as cut:
        return await _wait_diagnostic(cut, unit)


async def _wait_diagnostic(engine: Any, unit: str) -> dict[str, Any]:
    _, projections = await wake_census_read(engine)
    stimulus = GRAPH_STIMULUS.alias("stimulus")
    claim = GRAPH_STIMULUS_CLAIM.alias("claim")
    claimed = sa.and_(claim.c.claimant == "wake",
                      *(stimulus.c[name] == claim.c[name] for name in _STIMULUS_KEY))
    stmt = (sa.select(stimulus.c.kind, stimulus.c.graph_id, stimulus.c.occurrence,
                      stimulus.c.source, stimulus.c.eligible_at, stimulus.c.recorded_at)
            .select_from(stimulus.outerjoin(claim, claimed))
            .where(stimulus.c.unit == unit, claim.c.pass_id.is_(None), graph_visible(stimulus))
            .order_by(stimulus.c.eligible_at, stimulus.c.kind, stimulus.c.graph_id,
                      stimulus.c.occurrence))
    async with engine.connect() as conn:
        rows = (await conn.execute(stmt)).mappings().all()
    return {
        "unit": unit,
        "passes": [projection for (owner, _), projection in projections.items()
                   if owner == unit],
        "unclaimed_stimuli": [{
            "kind": row["kind"],
            "key": {"graph_id": row["graph_id"], "occurrence": row["occurrence"]},
            "source": row["source"],
            "eligible_at": _iso(row["eligible_at"]),
            "recorded_at": _iso(row["recorded_at"]),
        } for row in rows],
    }
