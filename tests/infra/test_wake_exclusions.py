"""A reflection's writes keep the exclusions of the evidence it read."""

import json
from dataclasses import replace
from datetime import timedelta

import pytest
import sqlalchemy as sa

from nora.infra.sql.cognitive_graph_schema import (
    CLAIM,
    CLAIM_SUPPORT,
    EDGE,
    INTENTION,
    LESSON_TALLY,
    REGISTRY,
)
from nora.memory import WakeClosed, wire
from nora.testing.scripted_agent import ScriptedTurn
from tests.infra.test_graph_debrief import opening, wiring
from tests.infra.test_retrieval_scope import AT, UNIT, write_edge
from tests.infra.test_retrieval_scope import scenario as scenario
from tests.infra.test_situation_staleness import intention
from tests.infra.test_wake_claims import ORIGIN
from tests.infra.test_wake_runner import WakeModel, _stored_message, claim, observation, runner


async def _folded_exclusion(scenario, read, excluded):
    target = "fixture-fold-target"
    if read in ("grade", "edge"):
        await scenario.claim(target, part="guess", prediction="Fixture prediction", window_end=AT)
        await scenario.claim("fixture-grade", part="grade", grade="refuted",
                             excluded_identities=[excluded] if read == "grade" else [])
        await write_edge(scenario, "fixture-grade", target, "grades")
        if read == "edge":
            async with scenario.engine.begin() as conn:
                await conn.execute(sa.update(EDGE).where(EDGE.c.src_id == "fixture-grade")
                                   .values(excluded_identities=[excluded]))
        return target, "grade=refuted"
    tally = read != "support"
    await scenario.claim(target, part="lesson" if tally else "fact")
    table, fields = ((LESSON_TALLY, {"support": 2, "contradiction": 1}) if tally else
                     (CLAIM_SUPPORT, {"support_count": 2, "last_evidenced_at": AT}))
    async with scenario.engine.begin() as conn:
        await conn.execute(sa.insert(REGISTRY).values(
            id="fixture-fold", unit=UNIT, kind="aggregate", table_name=table.name,
        ))
        await conn.execute(sa.insert(table).values(
            graph_id="fixture-fold", unit=UNIT, claim_id=target, excluded_identities=[excluded],
            kind="aggregate", basis="computed", writer="fixture", state="live", asserted_at=AT,
            **fields,
        ))
    return target, "support=2, contradiction=1" if tally else "support=2, last evidenced="


@pytest.mark.parametrize("read", [
    "prefetch", "tool", "transcript", "none", "history", "grade", "edge", "tally", "support",
    "revise", "close",
])
async def test_a_unit_wake_never_writes_past_an_exclusion_it_read(scenario, read):
    from tests.infra.test_condition_matcher import _health
    from tests.infra.test_graph_debrief import AUTHORITY, WALL, send
    from tests.infra.test_graph_propose import claim_payload

    excluded = "fixture-excluded"
    await _stored_message(scenario, "source-message", "The fixture report arrived.")
    await scenario.claim("restricted-note", excluded_identities=[excluded],
                         content={"text": "Restricted fixture note"})
    if read == "prefetch":
        await write_edge(scenario, "restricted-note", "source-message", "cites")
    operation = opening(citations=["source-message"])
    calls = [("graph_read", {"id": "restricted-note"})] if read in ("tool", "history") else []
    folded = read in ("grade", "edge", "tally", "support", "revise", "close")
    if folded:
        target, rendered = await _folded_exclusion(scenario, read, excluded)
        calls.append(("graph_read", {"id": target, "depth": 0}))
    if read in ("revise", "close"):
        await intention(scenario, "fixture-base", origin_room=ORIGIN, asserted_at=WALL,
                        done_when={"own_delivery": True})
        calls.append(("graph_read", {"id": "fixture-base"}))
        operation = opening(op="revise", base="fixture-base", citations=["source-message"])
    if read == "close":
        _, acts = wiring(scenario, [])
        witness = await send(acts, replace(AUTHORITY, intention="fixture-base"))
        await _health(scenario.engine, "platform.reply", "up", unit=UNIT)
        calls.append(("graph_read", {"id": witness}))
        operation = {"op": "close", "base": "fixture-base", "witness": witness}
    operations = {"operations": [operation]}
    if read == "transcript":
        await _stored_message(
            scenario, "restricted-transcript", "An older restricted fixture message.",
            at=AT - timedelta(minutes=2), excluded_identities=[excluded],
        )
    if read == "history":
        calls.append(("graph_propose", {"operations": [claim_payload(
            citations=["source-message"], content="The generated report was received.",
        )]}))
    else:
        calls.append(("graph_commit", operations))

    class RemovingWakeModel(WakeModel):
        async def stream(self, *args, **kwargs):
            if (read == "prefetch" and self.turn == 0) or (
                read in ("tool", "history") and self.turn == 1
            ):
                async with scenario.engine.begin() as conn:
                    await conn.execute(sa.update(CLAIM).where(
                        CLAIM.c.id == "restricted-note",
                    ).values(state="hidden"))
            async for event in super().stream(*args, **kwargs):
                yield event

    model = RemovingWakeModel([ScriptedTurn(tool_calls=calls)])
    options = (
        {"occasion": "wake_history", "offered": wire.WAKE_HISTORY_TOOLS}
        if read == "history" else {}
    )
    wake = runner(scenario, model, turns=6, **options)
    outcome = await wake.run(claim(observation("source-message")))
    assert isinstance(outcome, WakeClosed)
    if read == "prefetch":
        assert "Restricted fixture note" in model.prompt()
    elif read in ("tool", "history"):
        assert "Restricted fixture note" in json.dumps(model.seen[-1])
    elif read == "transcript":
        assert "An older restricted fixture message." in model.prompt()
    elif folded:
        assert rendered in json.dumps(model.seen)
    statement = sa.select(INTENTION.c.excluded_identities).where(INTENTION.c.id != "fixture-base")
    if read == "close":
        statement = sa.select(INTENTION.c.excluded_identities).where(INTENTION.c.state == "ended")
    if read == "history":
        statement = sa.select(CLAIM.c.excluded_identities).where(CLAIM.c.occasion == "wake_history")
    async with scenario.engine.connect() as conn:
        [stored] = (await conn.scalars(statement)).all()
    assert stored == ([excluded] if read != "none" else [])
