"""A reflection stage stops typed, embeds between wakes, resumes once and gates its own spend.

The wake dispatches through the real bounded client over a mock transport and writes real
inferred claims into a real disposable clone; the embedder is the production worker against a fake
llama server. The replay's store is a list: no model, embedder or host is reached."""

import hashlib
import os
import stat
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import insert
from sqlalchemy.engine import make_url

import evals.reflection_replay as replay
from evals.approvals import ApprovalError, append_approval
from evals.judge_lock import file_digest
from evals.plan import (
    SUBJECT_PINS,
    Budget,
    Plan,
    ReflectionSlice,
    SourceCut,
)
from evals.reflection_replay import (
    GateRefusedError,
    PrivateRun,
    ReflectionReceipt,
    ReflectionWorld,
    run_stage,
)
from evals.reflection_run import reflect
from nora.agent import factory
from nora.infra.embedder import EmbedderRejectedError, LlamaEmbedder
from nora.infra.sql import graph_search_embed
from nora.infra.sql.cognitive_graph_schema import CLAIM, GRAPH_REPLAY_RECEIPT, GRAPH_SEARCH
from nora.infra.sql.cognitive_graph_store import SqlCognitiveGraph
from nora.memory import ReplayCoverage, ReplayItem, WakeClaim, WakeClosed, WakeFailed
from nora.subject.environment import BoundaryEvidenceError
from nora.subject.reflection_sandbox import embed_new_rows, sandbox_engine
from tests.evals.test_reflection_receipt import Evidence, _request_event
from tests.infra.test_cognitive_graph_admission import engine as engine
from tests.infra.test_graph_search import MODEL_ID, _claim, llama
from tests.integration.eval_clone_support import _eval_database

pytestmark = pytest.mark.fresh_database
__all__ = ["engine", "llama"]

UNIT, ROOM = "generated-unit", "signal:generated-room"
SINCE = "2026-10-01T00:00:00+00:00"
CUT = SourceCut(source="generated_eval", alembic_head="revision", watermark_ms=42)
ROOT = Path(__file__).resolve().parents[2]
# one item a wake, two in the spike, two in the stage, one in the rest
CLOCKS = {"a": "2026-10-01T10:00:00+00:00", "b": "2026-10-02T10:00:00+00:00",
          "c": "2026-10-05T10:00:00+00:00", "d": "2026-10-06T10:00:00+00:00",
          "e": "2026-10-20T10:00:00+00:00"}


def make_plan(*, wakes: int = 6, max_requests: int = 10_000, key: str = "1" * 64,
              room: str = "0" * 64) -> Plan:
    return Plan(
        schema_version=2, subject_sha="a" * 40, subject_pins=SUBJECT_PINS, lock_hash="0" * 64,
        source_cut=CUT, budget=Budget(estimated_requests=wakes, max_requests=max_requests,
                                      max_output_tokens=1_000_000),
        model_gateway=None, corpora=[], restore_check=None,
        reflection=ReflectionSlice(
            unit=UNIT, room_digest=room, since=SINCE, until="2026-11-30T00:00:00+00:00",
            spike_until="2026-10-03T00:00:00+00:00", stage_until="2026-10-17T00:00:00+00:00",
            wakes=wakes, key_digest=key))


class Store:
    """The replay's store: pending inputs by clock, a receipt per closed batch."""

    def __init__(self) -> None:
        self.receipted: list[str] = []
        self.engine: Any = None

    @asynccontextmanager
    async def unit_lock(self, unit):
        yield

    async def coverage(self, unit, until, *, since=None, room=None):
        pending = tuple(
            (ReplayItem(name, "messages", at, None), ROOM)
            for name, raw in CLOCKS.items()
            if name not in self.receipted
            and since <= (at := datetime.fromisoformat(raw)) <= until)
        return ReplayCoverage(pending, {})

    async def record(self, unit, pass_id, clock, inputs):
        async with self.engine.begin() as conn:  # the production receipt table
            await conn.execute(insert(GRAPH_REPLAY_RECEIPT).values({
                "unit": unit, "pass_id": pass_id, "clock": clock, "inputs": inputs}))
        self.receipted.extend(inputs)


@dataclass
class Wake:
    """One scripted wake per batch: HTTP answers through the real bounded client.

    An answer is a usage pair (a 200), `"503"` (no usage) or `None` (a dropped connection)."""

    engine: Any = None
    script: dict[str, list] = field(default_factory=dict)
    texts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    claim_text: dict[str, str] = field(default_factory=dict)
    partial: set[str] = field(default_factory=set)
    evidence: Evidence = field(default_factory=Evidence)
    ran: list[str] = field(default_factory=list)
    calls: int = 0
    unembedded_at_start: list[list[str]] = field(default_factory=list)

    async def run(self, claimed: WakeClaim):
        name = claimed.stimuli[0].graph_id
        self.ran.append(name)
        self.unembedded_at_start.append(await unembedded(self.engine))
        answers = list(self.script.get(name, [(1, 1)]))

        async def answer(_request: httpx.Request) -> httpx.Response:
            self.calls += 1
            usage = answers.pop(0) if answers else None
            if usage is None:
                raise httpx.ConnectError("generated drop")
            if usage == "503":
                return httpx.Response(503, json={"error": "generated outage"})
            return httpx.Response(200, headers={"x-omniroute-model": "generated-served"}, json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]}})

        try:
            client = factory.create_client(
                base_url="https://generated.invalid/v1", api_key="generated-key",
                http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
            async with client:
                while answers:
                    await client.chat.completions.create(
                        model="m", max_tokens=200, messages=[{"role": "user", "content": "hi"}])
        except Exception:  # noqa: BLE001 — `WakePassRunner` turns any failure into a failed wake
            return WakeFailed("error")
        for order, text in enumerate(self.texts.get(name, ()), start=1):
            self.evidence.events.append(_request_event(order, text))
        # The pass's production write: an inferred claim and, by trigger, its search row.
        await SqlCognitiveGraph(self.engine).create(
            CLAIM, _claim(f"claim-{name}", self.claim_text.get(name, name), unit=UNIT))
        if name in self.partial:  # the pass wrote, then failed before it closed
            return WakeFailed("error")
        return WakeClosed(observed=tuple((s.graph_id, s.source) for s in claimed.stimuli))


async def unembedded(engine) -> list[str]:
    """The ids of the replay's search rows that hold no vector yet."""
    async with engine.connect() as conn:
        return sorted(await conn.scalars(sa.select(GRAPH_SEARCH.c.graph_id).where(
            GRAPH_SEARCH.c.unit == UNIT, GRAPH_SEARCH.c.embedding.is_(None))))


async def claims(engine) -> list[str]:
    async with engine.connect() as conn:
        return sorted(await conn.scalars(sa.select(CLAIM.c.id).where(CLAIM.c.unit == UNIT)))


@dataclass
class Seams:
    """The world's checks, each switchable: the egress check and where the embedder is."""

    egress_denied: bool = False
    embedder_down_at: set[str] = field(default_factory=set)
    embedder_down: bool = False


@pytest.fixture
async def sandbox(engine, clean_pg_url, pg_admin, llama):
    await engine.dispose()
    source = make_url(clean_pg_url).database
    with _eval_database(pg_admin, source, f"{source}_sb_{uuid.uuid4().hex[:12]}") as clone:
        sandbox = sandbox_engine(clone)
        yield sandbox, source, llama[1]
        await sandbox.dispose()


def build(sandbox, wake: Wake, store: Store, seams: Seams | None = None, **changes):
    engine, source, url = sandbox
    seams = seams or Seams()
    wake.engine = store.engine = engine

    def check() -> None:
        if seams.egress_denied:
            raise BoundaryEvidenceError(("external_dependency_not_isolated",))

    async def embed(after_outage: bool) -> None:
        # The production worker; a down embedder is a port nothing listens on.
        down = seams.embedder_down or (wake.ran and wake.ran[-1] in seams.embedder_down_at)
        await embed_new_rows(
            engine, "http://127.0.0.1:9" if down else url, MODEL_ID, after_outage=after_outage)

    return ReflectionWorld(**{
        "engine": engine, "source_database": source, "store": store, "wake": wake,
        "batch_max": 1, "room": ROOM, "evidence": wake.evidence, "check": check, "embed": embed,
        **changes})


def load(run: PrivateRun) -> ReflectionReceipt:
    return ReflectionReceipt.read((run.path / replay.RECEIPT).read_bytes())


@pytest.fixture
def run(tmp_path) -> PrivateRun:
    return PrivateRun(tmp_path / "evidence")


async def test_reflection_cap_is_error_not_pass(sandbox, run):
    wake, store = Wake(script={"a": [(1, 1), (1, 1)], "b": [(1, 1), (1, 1)]}), Store()

    report = await run_stage(make_plan(max_requests=3), "spike", world=build(sandbox, wake, store),
                             run=run)

    assert (report.verdict, report.closed) == ("ERROR", 1)  # the second wake hit the cap
    assert report.stop["cause"] == "cap" and "model requests 4 > 3" in report.stop["detail"]
    assert store.receipted == ["a"]
    assert [w.state for w in load(run).wakes] == ["closed", "error"]


@pytest.mark.parametrize(("answer", "detail"), [
    ("503", "carried no usage (status=503"), (None, "failed before its usage was read")])
async def test_an_unavailable_call_stops_with_its_cause_not_as_budget_exhaustion(
    sandbox, run, answer, detail,
):
    wake, store = Wake(script={"a": [(1, 1)], "b": [answer]}), Store()

    report = await run_stage(make_plan(), "spike", world=build(sandbox, wake, store), run=run)

    assert (report.verdict, report.closed) == ("UNKNOWN", 1)
    assert report.stop["cause"] == "unavailable_call" and detail in report.stop["detail"]
    assert load(run).wakes[-1].state == "unknown" and store.receipted == ["a"]


async def test_reflection_egress_is_error(sandbox, run):
    wake, store, seams = Wake(), Store(), Seams(egress_denied=True)

    report = await run_stage(make_plan(), "spike", world=build(sandbox, wake, store, seams),
                             run=run)

    assert (report.verdict, report.closed) == ("ERROR", 0)
    assert report.stop["cause"] == "egress"
    assert "external_dependency_not_isolated" in report.stop["detail"]
    assert store.receipted == []


async def test_reflection_future_leak_stops_run(sandbox, run):
    leak = "2026-10-02T11:00:00Z a time after this wake's clock"
    wake, store = Wake(texts={"b": ("2026-10-02T09:00:00Z earlier", leak)}), Store()

    report = await run_stage(make_plan(), "spike", world=build(sandbox, wake, store), run=run)

    assert (report.verdict, report.closed) == ("UNKNOWN", 1)
    assert report.stop["cause"] == "metadata_leak"
    assert load(run).wakes[-1].state == "unknown" and store.receipted == ["a"]
    assert wake.ran == ["a", "b"]  # the run stopped there


async def test_reflection_embeds_between_wakes(sandbox, run):
    wake, store = Wake(), Store()

    report = await run_stage(make_plan(), "spike", world=build(sandbox, wake, store), run=run)

    assert report.verdict == "complete" and wake.ran == ["a", "b"]
    assert wake.unembedded_at_start == [[], []]  # wake b began with wake a's rows embedded
    assert await unembedded(sandbox[0]) == []
    assert [w.embedded for w in load(run).wakes] == [True, True]


async def test_a_closed_wake_whose_embed_failed_is_embedded_on_resume_and_never_rerun(
    sandbox, run,
):
    store, plan = Store(), make_plan()
    wake = Wake()

    report = await run_stage(plan, "spike", world=build(
        sandbox, wake, store, Seams(embedder_down_at={"a"})), run=run)

    assert (report.verdict, report.stop["cause"]) == ("UNKNOWN", "embedder_unavailable")
    assert wake.ran == ["a"]  # nothing ran after the failed embed
    assert store.receipted == ["a"]  # its writes are committed, so it is receipted
    assert [w.embedded for w in load(run).wakes] == [False]
    assert await claims(sandbox[0]) == ["claim-a"] and await unembedded(sandbox[0]) != []

    resumed = Wake()
    report = await run_stage(plan, "spike", world=build(sandbox, resumed, store), run=run)

    assert report.verdict == "complete" and resumed.ran == ["b"]  # a was not run again
    assert resumed.unembedded_at_start == [[]]  # a's embed was drained before b began
    assert await claims(sandbox[0]) == ["claim-a", "claim-b"]  # each written once
    assert [w.embedded for w in load(run).wakes] == [True, True]


async def test_a_resume_with_the_embedder_still_down_refuses_before_any_call(sandbox, run):
    store, plan = Store(), make_plan()
    await run_stage(plan, "spike", world=build(
        sandbox, Wake(), store, Seams(embedder_down_at={"a"})), run=run)
    resumed = Wake()

    with pytest.raises(replay.ResumeRefusedError, match="embedder_unavailable"):
        await run_stage(plan, "spike", world=build(
            sandbox, resumed, store, Seams(embedder_down=True)), run=run)

    assert resumed.calls == 0 and resumed.ran == []


async def test_a_healthy_embedder_that_rejects_a_row_stops_the_run_as_embed_incomplete(
    sandbox, run, monkeypatch,
):
    original = LlamaEmbedder.embed_document

    async def embed_document(self, text):
        if "Rejectme" in text:
            raise EmbedderRejectedError("generated: this input")
        return await original(self, text)

    monkeypatch.setattr(LlamaEmbedder, "embed_document", embed_document)
    wake, store = Wake(claim_text={"b": "Rejectme"}), Store()

    report = await run_stage(make_plan(), "spike", world=build(sandbox, wake, store), run=run)

    assert (report.verdict, report.stop["cause"]) == ("UNKNOWN", "embed_incomplete")
    assert "failed 1 search rows" in report.stop["detail"]
    assert wake.ran == ["a", "b"] and store.receipted == ["a", "b"]
    assert [w.embedded for w in load(run).wakes] == [True, False]


async def test_a_resume_after_embed_incomplete_refuses_before_any_call(
    sandbox, run, monkeypatch,
):
    async def embed_document(self, text):
        raise EmbedderRejectedError("generated: this input")

    monkeypatch.setattr(LlamaEmbedder, "embed_document", embed_document)
    store, plan = Store(), make_plan()
    await run_stage(plan, "spike", world=build(sandbox, Wake(), store), run=run)
    monkeypatch.undo()  # a healthy embedder now: the rejected row would be skipped by a drain
    resumed = Wake()

    with pytest.raises(replay.ResumeRefusedError, match="embed_incomplete"):
        await run_stage(plan, "spike", world=build(sandbox, resumed, store), run=run)

    assert resumed.calls == 0 and resumed.ran == []
    assert load(run).stops[-1] | {"detail": ""} == {
        "stage": "spike", "verdict": "UNKNOWN", "cause": "embed_incomplete", "detail": "",
        "pass_id": None, "also": []}


async def test_a_store_error_after_a_successful_embed_stops_the_run_as_embed_incomplete(
    sandbox, run, monkeypatch,
):
    async def broken(*args, **kwargs):
        raise RuntimeError("generated: the vector could not be stored")

    monkeypatch.setattr(graph_search_embed, "store", broken)
    wake, store = Wake(), Store()

    report = await run_stage(make_plan(), "spike", world=build(sandbox, wake, store), run=run)

    assert (report.verdict, report.stop["cause"]) == ("UNKNOWN", "embed_incomplete")
    assert wake.ran == ["a"] and store.receipted == ["a"]  # a closed; nothing ran after it
    assert [w.embedded for w in load(run).wakes] == [False]


async def _outage_then(sandbox, run, plan, store, llama):
    """A wake closed with its embed failed by an outage, and the embedder back up for a resume."""
    await run_stage(plan, "spike", world=build(
        sandbox, Wake(), store, Seams(embedder_down_at={"a"})), run=run)
    assert load(run).wakes[0].cause == "embedder_unavailable"
    return llama[0]


async def test_a_resume_drain_that_hits_an_outage_is_the_wakes_only_one(sandbox, run, llama):
    store, plan = Store(), make_plan()
    fake = await _outage_then(sandbox, run, plan, store, llama)
    fake.status, fake.healthy = 503, False  # /props answers; the rows then fail as an outage
    first = Wake()

    with pytest.raises(replay.ResumeRefusedError, match="one resume drain"):
        await run_stage(plan, "spike", world=build(sandbox, first, store), run=run)

    assert load(run).wakes[0].cause == "embed_incomplete"
    fake.status, fake.healthy = 200, True
    props, rows = fake.props_calls, fake.calls
    second = Wake()

    with pytest.raises(replay.ResumeRefusedError, match="embed_incomplete"):
        await run_stage(plan, "spike", world=build(sandbox, second, store), run=run)

    assert (fake.props_calls, fake.calls) == (props, rows)  # the embedder was not asked
    assert first.calls == second.calls == 0 and second.ran == []


async def test_a_resume_drain_that_hits_a_rejection_is_the_wakes_only_one(
    sandbox, run, llama, monkeypatch,
):
    store, plan = Store(), make_plan()
    fake = await _outage_then(sandbox, run, plan, store, llama)

    async def refuse(self, text):
        raise EmbedderRejectedError("generated: this input")

    monkeypatch.setattr(LlamaEmbedder, "embed_document", refuse)
    with pytest.raises(replay.ResumeRefusedError, match="one resume drain"):
        await run_stage(plan, "spike", world=build(sandbox, Wake(), store), run=run)
    monkeypatch.undo()
    props, rows = fake.props_calls, fake.calls
    second = Wake()

    with pytest.raises(replay.ResumeRefusedError, match="embed_incomplete"):
        await run_stage(plan, "spike", world=build(sandbox, second, store), run=run)

    assert (fake.props_calls, fake.calls) == (props, rows) and second.calls == 0
    assert [w.embedded for w in load(run).wakes] == [False]


async def test_a_partial_write_from_a_stopped_wake_makes_resume_refuse_before_any_call(
    sandbox, run,
):
    store, plan = Store(), make_plan()
    stopped = Wake(partial={"b"})

    report = await run_stage(plan, "spike", world=build(sandbox, stopped, store), run=run)

    assert (report.verdict, report.stop["cause"]) == ("ERROR", "wake_failed")
    assert await claims(sandbox[0]) == ["claim-a", "claim-b"]  # b wrote, then failed
    resumed = Wake()

    with pytest.raises(replay.ResumeRefusedError, match="sandbox_has_unreceipted_writes"):
        await run_stage(plan, "spike", world=build(sandbox, resumed, store), run=run)

    assert resumed.calls == 0 and resumed.ran == []
    assert load(run).stops[-1]["cause"] == "sandbox_has_unreceipted_writes"
    assert load(run).stops[-1]["verdict"] == "UNKNOWN"


async def test_a_crash_between_the_private_and_the_database_receipt_is_a_mismatch(sandbox, run):
    class Crashing(Store):
        async def record(self, unit, pass_id, clock, inputs):
            if "b" in inputs:
                raise RuntimeError("generated: the process died here")
            await super().record(unit, pass_id, clock, inputs)

    store, plan = Crashing(), make_plan()
    crashed = Wake(script={"b": [(1, 1)] * 2})

    with pytest.raises(RuntimeError, match="died here"):
        await run_stage(plan, "spike", world=build(sandbox, crashed, store), run=run)

    assert load(run).totals()["attempts"] == 3  # b's two attempts were recorded before the crash
    resumed = Wake()
    with pytest.raises(replay.ResumeRefusedError, match="receipt_mismatch"):
        await run_stage(plan, "spike", world=build(sandbox, resumed, Store()), run=run)

    assert resumed.calls == 0 and resumed.ran == []
    assert load(run).totals()["attempts"] == 3  # still counted: the cap bounds the whole run


async def test_a_stopped_wakes_spend_counts_toward_the_remaining_budget_and_the_gate(
    sandbox, run,
):
    store, plan = Store(), make_plan(wakes=10, max_requests=10)
    await run_stage(plan, "spike", world=build(
        sandbox, Wake(script={"b": ["503"]}), store), run=run)  # a: 1 attempt, b stopped: 1

    receipt = load(run)
    assert [w.state for w in receipt.wakes] == ["closed", "unknown"]
    assert receipt.totals()["attempts"] == 2
    assert replay._remaining_budget(plan, receipt).max_requests == 8

    report = await run_stage(plan, "spike", world=build(sandbox, Wake(), store), run=run)

    assert report.verdict == "complete" and store.receipted == ["a", "b"]
    assert report.gate["attempts"] == 3 and report.gate["closed_wakes"] == 2  # stopped one counts
    assert report.gate["a_bar"] == 1.5


async def test_reflection_resume_is_exactly_once(sandbox, run, monkeypatch):
    cleared = []
    original = replay.clear_prior_inferred

    async def counted(*args, **kwargs):
        cleared.append(1)
        return await original(*args, **kwargs)

    monkeypatch.setattr(replay, "clear_prior_inferred", counted)
    store, plan = Store(), make_plan()
    first = Wake()

    await run_stage(plan, "spike", world=build(sandbox, first, store), run=run)
    await run_stage(plan, "stage", world=build(
        sandbox, first, store, Seams(embedder_down_at={"c"})), run=run)

    assert store.receipted == ["a", "b", "c"]  # c closed, so receipted; its embed failed
    assert (first.ran, load(run).stages["stage"]["status"]) == (["a", "b", "c"], "stopped")

    resumed = Wake()
    report = await run_stage(plan, "stage", world=build(sandbox, resumed, store), run=run)

    assert report.verdict == "complete"
    assert resumed.ran == ["d"]  # only the unreceipted batch
    assert store.receipted == ["a", "b", "c", "d"]  # every batch receipted once
    assert await claims(sandbox[0]) == [f"claim-{n}" for n in "abcd"]  # and written once
    assert len(cleared) == 1  # the sandbox was prepared once, not again on resume
    assert [w.state for w in load(run).wakes].count("closed") == 4


async def test_spend_gate_after_spike_and_stage(sandbox, run, tmp_path):
    # 400 wakes x 2 attempts = 800 <= 2,000: the stage runs; its 6 attempts project 2,400 > 2,000
    plan, store = make_plan(wakes=400), Store()
    spike = Wake(script={"a": [(1, 1)] * 2, "b": [(1, 1)] * 2})

    report = await run_stage(plan, "spike", world=build(sandbox, spike, store), run=run)

    assert report.gate == {
        "after": "spike", "w_inspect": 400, "closed_wakes": 2, "attempts": 4, "a_bar": 2.0,
        "projected_calls": 800.0, "p95_attempts": 2, "limit": 2000, "decision": "proceed",
        "reason": "within_gate"}
    wake = Wake(script={"c": [(1, 1)] * 6, "d": [(1, 1)] * 6})

    report = await run_stage(plan, "stage", world=build(sandbox, wake, store), run=run)

    assert report.verdict == "complete" and report.gate["decision"] == "refuse"
    assert (report.gate["a_bar"], report.gate["projected_calls"]) == (6.0, 2400.0)
    rest = Wake()
    with pytest.raises(GateRefusedError, match=r"rest refused: after stage, 400 wakes x 6\.0"):
        await run_stage(plan, "rest", world=build(sandbox, rest, store), run=run)
    assert rest.calls == 0 and store.receipted == ["a", "b", "c", "d"]
    assert [g["decision"] for g in load(run).gates] == ["proceed", "refuse"]  # recorded, not lost


async def test_a_spike_over_the_gate_refuses_the_stage_before_any_call(sandbox, run):
    plan, store = make_plan(wakes=1000), Store()
    spike = Wake(script={"a": [(1, 1)] * 3, "b": [(1, 1)] * 3})
    await run_stage(plan, "spike", world=build(sandbox, spike, store), run=run)
    stage = Wake()

    with pytest.raises(GateRefusedError, match="stage refused: after spike, 1000 wakes"):
        await run_stage(plan, "stage", world=build(sandbox, stage, store), run=run)

    assert stage.calls == 0 and stage.ran == []


async def test_a_stage_needs_the_one_before_it(sandbox, run):
    wake = Wake()

    with pytest.raises(GateRefusedError, match="needs a completed spike"):
        await run_stage(make_plan(), "stage", world=build(sandbox, wake, Store()), run=run)

    assert wake.calls == 0 and not (run.path / replay.RECEIPT).exists()


async def test_a_database_that_is_not_a_clone_is_refused_before_any_call(
    sandbox, run, clean_pg_url,
):
    wake, store = Wake(), Store()
    source = sandbox_engine(clean_pg_url)  # migrated, and not a disposable clone
    try:
        world = build(sandbox, wake, store, engine=source, source_database="someone_else")

        with pytest.raises(ValueError, match="disposable eval clone"):
            await run_stage(make_plan(), "spike", world=world, run=run)
    finally:
        await source.dispose()

    assert wake.calls == 0 and store.receipted == []


async def test_a_receipted_sandbox_is_refused_before_any_call(sandbox, run):
    engine, _, _ = sandbox
    async with engine.begin() as conn:
        await conn.execute(insert(GRAPH_REPLAY_RECEIPT).values({
            "unit": UNIT, "pass_id": "wake:earlier", "clock": datetime(2026, 10, 15, tzinfo=UTC),
            "inputs": {"item-0": "messages"}}))
    wake = Wake()

    with pytest.raises(ValueError, match="sandbox_has_replay_receipts"):
        await run_stage(make_plan(), "spike", world=build(sandbox, wake, Store()), run=run)

    assert wake.calls == 0 and not (run.path / replay.RECEIPT).exists()


async def test_private_outputs_are_0600_and_refused_inside_a_checkout(sandbox, run):
    await run_stage(make_plan(), "spike", world=build(sandbox, Wake(), Store()), run=run)

    names = sorted(path.name for path in run.path.iterdir())
    assert names == ["reflection-receipt.json", "reflection-report-spike.json"]
    assert {stat.S_IMODE((run.path / name).stat().st_mode) for name in names} == {0o600}
    assert stat.S_IMODE(run.path.stat().st_mode) == 0o700
    with pytest.raises(ValueError, match="inside a checkout"):
        PrivateRun(ROOT / "reflection-evidence-that-must-not-exist")
    assert not (ROOT / "reflection-evidence-that-must-not-exist").exists()
    os.chmod(run.path / replay.RECEIPT, 0o644)
    with pytest.raises(ValueError, match="not a private regular file"):
        run.read(replay.RECEIPT)


async def test_a_receipt_of_another_plan_is_refused(sandbox, run):
    await run_stage(make_plan(), "spike", world=build(sandbox, Wake(), Store()), run=run)
    wake = Wake()

    with pytest.raises(ValueError, match="another plan's receipt"):
        await run_stage(make_plan(wakes=7), "stage", world=build(sandbox, wake, Store()), run=run)

    assert wake.calls == 0


async def test_run_refuses_unapproved_stale_or_foreign_inputs_before_composing_a_world(tmp_path):
    composed = []

    @asynccontextmanager
    async def spy(plan, args, run):
        composed.append(1)
        yield None

    key = tmp_path / "key.jsonl"
    key.write_text("{}\n")
    plan = tmp_path / "plan.json"
    plan.write_bytes(make_plan(key=file_digest(key), room=hashlib.sha256(ROOM.encode()).hexdigest(),
                               ).canonical())
    approvals = tmp_path / "approvals.jsonl"
    args = SimpleNamespace(
        plan=plan, key=key, source_url="postgresql+asyncpg://u:p@127.0.0.1:1/x", room=ROOM,
        stage="spike", evidence_root=tmp_path / "run")

    async def cut(_):
        return CUT

    async def attempt(**changes):
        await reflect(SimpleNamespace(**{**vars(args), **changes}), spy,
                      read_cut=cut, approvals_path=approvals)

    with pytest.raises(ApprovalError, match="missing operator approval"):
        await attempt()
    append_approval("plan", hashlib.sha256(plan.read_bytes()).hexdigest(), path=approvals)
    with pytest.raises(ValueError, match="room is not the one the plan bound"):
        await attempt(room="signal:another-room")
    key.write_text('{"edited": true}\n')
    with pytest.raises(ValueError, match="key changed"):
        await attempt()

    assert composed == [] and not (tmp_path / "run").exists()
