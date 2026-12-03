"""The autonomous journey's production-wake finalization.

Each produced wake gets the same canonical finalization the
recorded-wake runner uses — session events, effects inside the case's
execution boundary, state diff — and the evidence gate every judge door
shares.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from nora.infra.sql.cognitive_graph_schema import GRAPH_STIMULUS, GRAPH_STIMULUS_CLAIM
from nora.infra.sql.schema import MESSAGES
from nora.subject.effects import (
    frozen_reads,
    graph_wake_effect,
    observed_effects,
    read_effects,
)
from nora.subject.eval_evidence import read_events, validate_events
from nora.subject.journey import message_from_dict
from scripts.cognition_loop import state as state_mod
from scripts.cognition_loop.accounting import _canonical_outcome
from scripts.cognition_loop.availability import availability
from scripts.cognition_loop.cases import Expectation
from scripts.cognition_loop.judges import evidence_gap, judge_expectation
from scripts.cognition_loop.trajectory import session_events, wake_trajectory
from scripts.cognition_loop.verdicts import ERROR, ExpectationVerdict


def _freeze_wake(output: Path, index: int, wake: Any, session_id: Any,
                 egress: dict[str, Any], diff: Any, trajectory: dict[str, Any],
                 expectations: list[dict[str, Any]], state_after: Any, *,
                 unit: str, batch: dict[str, Any] | None,
                 no_session: str | None, step_error: tuple[str, str] | None,
                 prior_links: set[str] | None) -> dict[str, Any]:
    """The production wake's private evidence file and its report row."""
    from scripts.cognition_loop.run import _freeze_wake as freeze_row

    return freeze_row(
        output, index, wake["id"],
        SimpleNamespace(wake_id=wake["id"], forced=None),
        int(wake["at_ms"]), str(wake["reason"]), session_id, egress, True,
        diff, trajectory, expectations, state_after, None,
        unit=unit, batch=batch, no_session=no_session,
        step_error=step_error, prior_links=prior_links)


def _wake_error(output: Path, index: int, wake: Any, *, step: str,
                message: str, unit: str, batch: dict[str, Any] | None = None,
                no_session: str | None = None,
                trajectory: dict[str, Any] | None = None) -> dict[str, Any]:
    from scripts.cognition_loop.run import _wake_error as error_row

    return error_row(
        output, index, wake["id"], int(wake["at_ms"]), str(wake["reason"]),
        None, step=step, message=message, unit=unit, batch=batch,
        no_session=no_session, trajectory=trajectory)


async def _judge(judges: Any, models: tuple[str, str],
                 expectations: list[Expectation], index: int, diff: Any,
                 after: Any, trajectory: dict[str, Any],
                 earlier_wakes: tuple) -> list[dict[str, Any]]:
    rows = []
    for expectation in expectations:
        if expectation.wake != index:
            continue
        try:
            verdict_obj = await judge_expectation(
                judges, models, expectation, diff, after, trajectory, earlier_wakes)
        except Exception as exc:  # noqa: BLE001 — a judge failure is ERROR, not a crash
            verdict_obj = ExpectationVerdict(
                verdict=ERROR, answers=(), detail=f"judge: {exc!r}")
        rows.append({
            "expectation": {
                "polarity": expectation.polarity,
                "kind": expectation.kind,
                "text": expectation.text,
            },
            "verdict": verdict_obj.verdict,
            "detail": verdict_obj.detail,
            "verdict_obj": verdict_obj,
            "answers": [asdict(a) for a in verdict_obj.answers],
        })
    return rows


def _evidence_causes(ctx: dict[str, Any], subset: list[dict[str, Any]],
                     trajectory: dict[str, Any], *, scope: Any,
                     session_id: Any,
                     earlier_wakes: tuple) -> list[str]:
    """Invalidations for one wake's canonical evidence, before any judge request."""
    causes: list[str] = []
    wake, outcome = ctx["wake"], ctx["outcome"]
    if (not isinstance(wake, dict) or type(wake.get("id")) not in (int, str)
            or type(wake.get("at_ms")) is not int
            or not isinstance(wake.get("reason"), str)):
        causes.append("wake_identity_invalid")
    elif wake.get("unit") != scope.unit:
        causes.append("foreign_wake_unit")
    if not isinstance(outcome, dict) or outcome.get("outcome") != "closed":
        causes.append("wake_outcome_not_closed")
    receipt = validate_events(subset, require_terminal=False)
    if receipt["status"] != "PASS":
        causes.extend(f"capture_{cause}" for cause in receipt["causes"])
    if ctx.get("pass_id") is not None and trajectory["final_response"]["status"] != "observed":
        causes.append("final_response_unobserved")
    if observed_effects(trajectory.get("effects")):
        state, _ref = _canonical_outcome(
            trajectory, unit=scope.unit,
            wake_id=wake.get("id") if isinstance(wake, dict) else None,
            session_id=session_id)
        if state != "closed":
            causes.append(f"settlement_{state}")
    # The one prerequisite every judge door shares — this wake's evidence
    # and the whole earlier history its judges would inherit.
    causes.extend(evidence_gap(trajectory, earlier_wakes))
    return causes


async def _finalize(index: int, ctx: dict[str, Any], *, subject: Any,
                    scope: Any, output: Path, judges: Any, models: tuple[str, str],
                    expectations: list[Expectation], earlier_wakes: tuple,
                    prior_links: set[str], egress: dict[str, Any],
                    evidence_path: Path, before: Any) -> dict[str, Any]:
    """Canonical finalization for one production wake, then validity and both judges."""
    wake, outcome = ctx["wake"], ctx["outcome"]
    session_id = outcome["session_id"]
    no_session = (outcome["detail"] or "empty agenda") if session_id is None else None
    events = read_events(evidence_path)
    pass_id = ctx.get("pass_id")
    subset = (_pass_events(events, pass_id)
              if pass_id is not None else
              session_events(events, session_id=session_id) if session_id is not None else [])
    before_tokens = ctx.get("tokens")
    tokens = (subject.deps.metrics.get("nora_cognition_unit_tokens_total")
              - before_tokens) if before_tokens is not None else None
    trajectory = wake_trajectory(
        subset, wake_id=wake["id"], session_id=session_id,
        tokens=tokens or None)
    trajectory["at_ms"] = int(wake["at_ms"])
    trajectory["unit"] = scope.unit
    trajectory["unit_rooms"] = list(scope.rooms)
    trajectory["availability"] = availability(subject.cfg, trajectory)
    # One cut: effects, snapshot and diff share a REPEATABLE READ
    # transaction, so a commit landing mid-measurement cannot tear the
    # image the judges read.
    async with frozen_reads(ctx["engine"]) as reads:
        trajectory["effects"] = await read_effects(
            reads, since=ctx["boundary"], unit=scope.unit,
            rooms=scope.rooms, profile_keys=scope.profile_keys, events=subset)
        if pass_id is not None:
            claim = await graph_wake_effect(reads, pass_id)
            if claim is not None and claim["row"]["unit"] == scope.unit:
                trajectory["effects"]["items"].append(claim)
                trajectory["settlement"] = {"status": "observed", "ref": claim["ref"]}
        after = await state_mod.snapshot(
            cast(AsyncEngine, reads), unit=scope.unit, rooms=scope.rooms,
            profile_keys=scope.profile_keys,
            now_ms=int(subject.deps.clock().timestamp() * 1000),
            metrics=subject.deps.metrics)
    diff = state_mod.diff(before, after)
    causes = _evidence_causes(
        ctx, subset, trajectory, scope=scope, session_id=session_id,
        earlier_wakes=earlier_wakes)
    step_error = ("evidence", "; ".join(causes)) if causes else None
    rows = ([] if step_error is not None else await _judge(
        judges, models, expectations, index, diff, after,
        trajectory, earlier_wakes))
    return _freeze_wake(
        output, index, wake, session_id, egress, diff, trajectory, rows,
        after, unit=scope.unit, batch=ctx["batch"], no_session=no_session,
        step_error=step_error, prior_links=prior_links)


def _pass_events(events: list[dict[str, Any]], pass_id: str) -> list[dict[str, Any]]:
    traces = {event["trace_id"] for event in events
              if event.get("trace_id") and (event.get("attributes") or {}).get(
                  "nora.wake.pass_id") == pass_id}
    return ([event for event in events if event.get("trace_id") in traces]
            if len(traces) == 1 else [])


_STIMULUS_KEY = ("unit", "kind", "graph_id", "occurrence")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _latest(values: list[Any]) -> Any:
    present = [value for value in values if value is not None]
    return max(present) if present else None


async def _wake_census_read(
    engine: Any,
) -> tuple[list[dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    """One SQL read of the wake census and its body-free diagnostic projection."""
    claim = GRAPH_STIMULUS_CLAIM.alias("claim")
    stimulus = GRAPH_STIMULUS.alias("stimulus")
    key_match = sa.and_(*(stimulus.c[name] == claim.c[name] for name in _STIMULUS_KEY))
    origin_match = ((MESSAGES.c.unit == claim.c.unit)
                    & (MESSAGES.c.graph_id == claim.c.graph_id))
    stmt = (sa.select(
        claim.c.unit, claim.c.pass_id, claim.c.kind, claim.c.graph_id, claim.c.occurrence,
        claim.c.state, claim.c.attempts, claim.c.claimed, claim.c.settled,
        stimulus.c.source, stimulus.c.eligible_at, stimulus.c.recorded_at,
        MESSAGES.c.id.label("origin_row_id"), MESSAGES.c.platform_message_id,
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
        for row in pass_rows:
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
            "claimed": _iso(claimed),
            "settled": _iso(settled),
            "claim_states": sorted({row["state"] for row in pass_rows}),
            "attempts": sum(int(row["attempts"]) for row in pass_rows),
            "stimuli": stimuli,
        }
    return ledger, projections


def _wake_count_error(*, expected_pass_id: str, new: list[dict[str, Any]], wanted: int,
                      projections: dict[tuple[str, str], dict[str, Any]]) -> ValueError:
    diagnostic = {
        "expected_pass_id": expected_pass_id,
        "unseen_passes": [projections[(row["unit"], row["id"])] for row in new],
    }
    return ValueError(
        f"the step expected exactly one new wake and {len(new)} appeared "
        f"at declared slot {wanted}; wake diagnostic "
        f"{json.dumps(diagnostic, sort_keys=True, separators=(',', ':'))}")


async def _await_wake(driver: Any, *, engine: Any, scope: Any,
                      pending: list[dict[str, Any]], seen_wakes: set[tuple[str, str]],
                      wanted: int, seconds: float) -> tuple[str, str]:
    """Bind this input to its graph pass and reconcile the new population."""
    if not pending or "wake" in pending[-1]:
        raise ValueError("a wake wait requires a new send window")
    ctx = pending[-1]
    event = ctx["event"]
    incoming = ctx["incoming"]
    message_id = message_from_dict(incoming.message).message_id if incoming.message else None
    claim = await driver.wait_graph_claim_closed(
        unit=scope.unit, platform=event["platform"],
        conversation_id=event["conversation_id"],
        platform_message_id=message_id, sent_ms=int(ctx["at_ms"]), seconds=seconds)
    pass_id = claim["pass_id"]
    census, projections = await _wake_census_read(engine)
    new = [row for row in census if (row["unit"], row["id"]) not in seen_wakes]
    if len(new) != 1 or len(seen_wakes - driver.opening_wakes) + 1 != wanted:
        raise _wake_count_error(
            expected_pass_id=pass_id, new=new, wanted=wanted, projections=projections)
    (wake,) = new
    if wake["unit"] != scope.unit or wake["id"] != pass_id or not wake["closed"]:
        raise ValueError("the new wake is not the expected closed graph pass")
    ctx.update(wake=wake, pass_id=pass_id, batch=None,
               outcome={"outcome": "closed", "session_id": None, "detail": "graph pass"})
    return scope.unit, pass_id


__all__ = [
    "_await_wake",
    "_evidence_causes",
    "_finalize",
    "_freeze_wake",
    "_judge",
    "_wake_error",
]
