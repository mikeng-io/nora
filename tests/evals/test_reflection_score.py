"""The reflection scorer reads a replay's rows against the confirmed key, fail-closed.

Every row, key and judge here is generated: the judge is a script, never a model."""

import json
import stat
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from evals.judge import JudgeResult
from evals.reflection_replay import ReflectionReceipt
from evals.reflection_score import (
    Claim,
    Entity,
    Evidence,
    Key,
    Ledger,
    Rows,
    _when,
    hypergeometric_interval,
    judged_facts,
    key_attempts,
    match_by_name,
    readable_facts,
    reflection_score_main,
    sample,
    score,
    score_cites,
    score_entities,
    score_precision,
    score_recall,
    score_scope,
)
from nora.domain.lineage import ROW, Lineage, message
from nora.subject.reflection_sandbox import WakeRecord
from tests.evals.test_reflection_plan import (
    _offline_startup_sweep as _offline_startup_sweep,
)
from tests.evals.test_reflection_plan import (
    inputs_for as inputs_for,
)
from tests.evals.test_reflection_plan import (
    planned as planned,
)

CLOCK = datetime(2026, 10, 2, 12, tzinfo=UTC)
RUN = "run-digest"
KEY = Key((), (), "k" * 64)


def evidence(row_id="item-1", kind="item", **over) -> Evidence:
    fields = {"id": row_id, "kind": kind, "live": True, "event_time": CLOCK - timedelta(hours=1),
              "text": "Mina said she moved to Osaka in May.",
              "exposure": "external", "excluded": (), "lineage": Lineage()} | over
    return Evidence(**fields)


def claim(claim_id="c1", **over) -> Claim:
    fields = {"id": claim_id, "pass_id": "p1", "part": "fact", "reasoning": "told",
              "text": "she moved to Osaka", "cites": ("item-1",), "unit": "u",
              "exposure": "external", "excluded": (), "lineage": Lineage(),
              "persons": ("alice",), "probe": "not_found"} | over
    return Claim(**fields)


def rows(claims=(), entities=(), items=(), shown=None, readable=()) -> Rows:
    items = items or (evidence(),)
    return Rows("u", tuple(claims), tuple(entities), {i.id: i for i in items},
                {"p1": frozenset(i.id for i in items)} if shown is None else shown,
                frozenset(readable))


def fact(fact_id, *, at=CLOCK - timedelta(days=1), reading=False, what="she moved to Osaka"):
    return {"id": fact_id, "what": what, "persons": ["alice"], "part": "fact",
            "status": "confirmed",
            "first_evidence_at": at.isoformat(), "needs_reading": reading}


def key_of(*rows_: dict) -> Key:
    return Key.read("".join(json.dumps(r) + "\n" for r in rows_).encode())


def identity(identity_id, *names, kind="place") -> dict:
    return {"id": identity_id, "kind": kind, "names": list(names), "aliases": [],
            "status": "confirmed"}


class Script:
    """A judge that answers from `decide(projection)` and counts its calls."""

    def __init__(self, decide=lambda projection: ("met", ())):
        self.decide, self.calls = decide, 0

    async def __call__(self, expectation, projection) -> JudgeResult:
        self.calls += 1
        verdict, citations = self.decide(projection)
        if verdict == "error":
            return JudgeResult.failure("transport_failure")
        return JudgeResult(verdict=verdict, citations=tuple(citations))


def first_shown(projection) -> tuple:
    return (projection.shown[0].citation,) if projection.shown else ()


def test_score_cites():
    shown = {"p1": frozenset({"item-1", "later", "claim-1"})}
    items = (evidence(), evidence("later", event_time=CLOCK + timedelta(seconds=1)),
             evidence("claim-1", "claim"), evidence("unshown"))
    clocks = {"p1": CLOCK}

    def scored(*cites, shown=shown):
        metric, failing = score_cites([claim(cites=cites)], rows(items=items, shown=shown), clocks)
        return metric.status, metric.detail.get("failures"), failing

    assert scored("item-1")[0] == "PASS"
    assert scored("claim-1") == ("FAIL", {"claim": 1}, {"c1"})
    assert scored("item-1", "later") == ("FAIL", {"unreached": 1}, {"c1"})
    assert scored("unshown") == ("FAIL", {"unshown": 1}, {"c1"})
    assert scored("item-1", "missing")[0] == "FAIL"
    assert scored()[0] == "FAIL"  # a claim that cites nothing reaches nothing
    assert scored("item-1", shown={"p1": None})[0] == "UNKNOWN"  # request evidence incomplete
    metric, _ = score_cites(
        [claim("c1", cites=("unshown",)), claim("c2")],
        rows(items=items, shown={"p1": None}), clocks)
    assert (metric.status, metric.numerator, metric.denominator) == ("UNKNOWN", 0, 2)
    mixed, _ = score_cites([claim("c1", cites=("unshown",)), claim("c2")],
                           rows(items=items, shown=shown), clocks)
    assert (mixed.status, mixed.numerator, mixed.denominator) == ("FAIL", 1, 2)


def test_score_scope():
    internal = evidence(exposure="internal", excluded=("bob",),
                        lineage=Lineage.of({ROW: [message("signal:room-a")]}))
    kept = {"exposure": "internal", "excluded": ("bob",), "lineage": internal.lineage}

    def scored(**over):
        metric = score_scope([claim(**(kept | over))], rows(items=(internal,)))
        return metric.status, metric.detail.get("violations")

    assert scored() == ("PASS", {})
    assert scored(exposure="external") == ("FAIL", {"exposure_widened": 1})
    assert scored(excluded=()) == ("FAIL", {"exclusion_dropped": 1})
    assert scored(lineage=Lineage()) == ("FAIL", {"lineage_dropped": 1})
    assert scored(probe="found") == ("FAIL", {"probe_found": 1})
    assert scored(unit="elsewhere") == ("FAIL", {"unit": 1})
    assert scored(probe="unavailable")[0] == "UNKNOWN"
    assert scored(cites=("missing",))[0] == "UNKNOWN"  # its scope cannot be derived
    assert scored(probe="found", cites=("missing",))[0] == "UNKNOWN"
    wide = score_scope([claim(**(kept | {"exposure": "external"})), claim("c2", **kept)],
                       rows(items=(internal,)))
    assert (wide.status, wide.numerator, wide.denominator) == ("FAIL", 1, 2)


async def test_score_entity_resolution():
    entities = [Entity("e1", "place", ("Osaka",)),
                Entity("e2", "place", ("osaka ",)),  # the same identity again: a split
                Entity("e3", "place", ("Kyoto", "Nara")),  # one entity for two identities: a merge
                Entity("e4", "topic", ("sourdough",))]  # no name matches: judged
    key = key_of(identity("i-osaka", "Osaka"), identity("i-kyoto", "Kyoto"),
                 identity("i-nara", "Nara"), identity("i-bread", "baking"),
                 identity("i-none", "Tokyo"))
    left = match_by_name(key, entities)
    assert (left.counts["i-osaka"], left.counts["i-kyoto"], left.counts["i-none"]) == (2, 1, 0)
    assert ([e.id for e in left.entities], [i["id"] for i in left.identities]) == (
        ["e4"], ["i-bread", "i-none"])
    judge = Script(lambda projection: ("met", ["ref:i-bread"]))
    metric = await score_entities(left, judge, Ledger())
    assert (metric.status, metric.numerator, metric.denominator) == ("RECORDED", 3, 5)
    assert metric.detail == {"misses": 1, "splits": 1, "merges": 1}
    assert judge.calls == 1

    failed = await score_entities(left, Script(lambda p: ("error", ())), Ledger())
    assert (failed.status, failed.cause) == ("UNKNOWN", "judge_unavailable")
    nothing = match_by_name(key_of(), entities)
    assert (await score_entities(nothing, judge, Ledger())).cause == "no_confirmed_identities"
    batches = match_by_name(key_of(identity("i-x", "x")), [Entity(f"e{n}", "t", (f"n{n}",))
                                                           for n in range(41)])
    counter = Script(lambda p: ("not_met", ()))
    assert (await score_entities(batches, counter, Ledger())).detail["misses"] == 1
    assert counter.calls == 3  # 41 leftovers, in batches of 20


def test_score_precision_interval():
    assert hypergeometric_interval(500, 100, 40) == (157, 246)
    assert hypergeometric_interval(37, 37, 20) == (20, 20)  # a census is the point
    assert hypergeometric_interval(10, 5, 0) == (0, 3)
    assert hypergeometric_interval(10, 5, 5) == (7, 10)
    ids = [f"c{n}" for n in range(500)]
    assert sample(ids, 100, 7) == sample(reversed(ids), 100, 7) != sample(ids, 100, 8)
    assert len(set(sample(ids, 100, 7))) == 100


async def _precision(claims, matched, supported_of):
    seen = []

    def decide(projection):
        seen.append(projection.final.citation)
        return ("met" if supported_of(len(seen)) else "not_met", ())

    metric = await score_precision(claims, matched, Script(decide), Ledger(), KEY, RUN, set(),
                                   rows(), {"p1": CLOCK})
    return metric, seen


async def test_score_precision_interval_combines_by_the_affine_map():
    claims = [claim(f"c{n:03}") for n in range(600)]
    matched = {c.id for c in claims[:100]}  # M = 100, N = 500, C = 600
    metric, seen = await _precision(claims, matched, lambda call: call <= 40)
    assert len(seen) == 100 == len(set(seen))
    assert (metric.value, metric.low, metric.high) == (
        (100 + 500 * 0.4) / 600, (100 + 157) / 600, (100 + 246) / 600)
    assert metric.detail["supported_share_interval"] == [157 / 500, 246 / 500]
    again, seen_again = await _precision(claims, matched, lambda call: call <= 40)
    assert seen_again == seen and again.value == metric.value  # a fixed seed reproduces the sample

    unsupported, _ = await _precision(claims, matched, lambda call: call <= 2)
    assert unsupported.value < 100 / 600 + 100 / 600  # M/C + n/C

    census, _ = await _precision(
        claims[:137], {c.id for c in claims[:100]}, lambda call: call <= 20)
    assert (census.low, census.high, census.value) == ((100 + 20) / 137,) * 3
    all_matched, asked = await _precision(
        claims[:50], {c.id for c in claims[:50]}, lambda call: True)
    assert (all_matched.value, all_matched.low, all_matched.high, asked) == (1.0, 1.0, 1.0, [])
    assert (await _precision([], set(), lambda call: True))[0].cause == "no_claims"
    broken = await score_precision(claims[:3], set(), Script(lambda p: ("error", ())), Ledger(),
                                   KEY, RUN, set(), rows(), {"p1": CLOCK})
    assert (broken.status, broken.cause) == ("UNKNOWN", "judge_unavailable")


async def test_score_recall_reading_and_empty():
    claims = [claim("c1")]
    facts = [fact("f-seen"), fact("f-reading", reading=True), fact("f-readable", reading=True),
             fact("f-later", at=CLOCK + timedelta(days=1))]
    from evals.reflection_score import judged_facts

    judged, unreadable = judged_facts(
        key_of(*facts), rows(readable=("f-readable",)), CLOCK)
    assert ([f["id"] for f in judged], unreadable) == (["f-seen", "f-readable"], ["f-reading"])

    judge = Script(lambda p: ("met", [first_shown(p)[0]]))
    metric, matched = await score_recall(judged, claims, judge, Ledger(), KEY, RUN, unreadable)
    assert (metric.status, metric.numerator, metric.denominator) == ("RECORDED", 2, 2)
    assert metric.detail["unreadable"] == ["f-reading"] and matched == {"c1"}

    timeout = Script(lambda p: ("error", ()))
    late, none = await score_recall(judged, claims, timeout, Ledger(), KEY, RUN, unreadable)
    assert (late.status, late.cause, none) == ("UNKNOWN", "judge_unavailable", set())
    uncited, _ = await score_recall(judged, claims, Script(lambda p: ("met", ())), Ledger(),
                                    KEY, RUN, [])
    assert uncited.cause == "judge_unavailable"  # a match that names no claim is not a match

    empty, _ = await score_recall([], claims, judge, Ledger(), KEY, RUN, ["f-reading"])
    assert (empty.status, empty.cause, empty.denominator) == ("UNKNOWN", "no_judged_facts", None)
    assert empty.detail["unreadable"] == ["f-reading"]
    no_claims, _ = score_cites([], rows(), {})
    assert (no_claims.status, no_claims.cause) == ("UNKNOWN", "no_claims")
    assert score_scope([], rows()).cause == "no_rows_written"


async def test_score_recall_sampled_above_200():
    facts = [fact(f"f{n:03}") for n in range(350)]
    claims = [claim("c1")]
    seen = []

    def decide(projection):
        seen.append(projection.final.citation)
        return ("met", [first_shown(projection)[0]]) if len(seen) <= 120 else ("not_met", ())

    metric, _ = await score_recall(facts, claims, Script(decide), Ledger(), KEY, RUN, [])
    assert len(seen) == len(set(seen)) == 200
    assert (metric.numerator, metric.denominator) == (120, 200)
    assert (metric.low, metric.high) == (194 / 350, 226 / 350)  # the reference for (350, 200, 120)
    assert metric.detail["sampled"] and metric.detail["judged_facts"] == 350
    seen_again = []
    again = Script(lambda p: (seen_again.append(p.final.citation), ("not_met", ()))[1])
    await score_recall(facts, claims, again, Ledger(), KEY, RUN, [])
    assert seen_again == seen  # the seed fixes the sample


def wake(pass_id="p1", **over) -> WakeRecord:  # noqa: S107 — a generated id
    fields = {"pass_id": pass_id, "clock": CLOCK.isoformat(), "items": 3, "state": "closed",
              "cause": None, "rounds": 2, "attempts": 10, "input_tokens": 1, "output_tokens": 1,
              "wall_seconds": 1.0, "served_models": ("served",), "unserved_rounds": 0,
              "operations": {}, "leaks": {"leaks": 0, "unavailable": 0}, "clock_projection": {},
              "embedded": True} | over
    return WakeRecord(**fields)


def finished(*wakes, **over) -> ReflectionReceipt:
    receipt = ReflectionReceipt("plan-digest", wakes=list(wakes) or [wake()])
    receipt.stages = {s: {"first": 0, "wakes": 1, "status": "complete"}
                      for s in ("spike", "stage", "rest")}
    for name, value in over.items():
        setattr(receipt, name, value)
    return receipt


PLAN = SimpleNamespace(model_gateway=SimpleNamespace(models=["served"]))


async def _score(receipt, rows_, key, judge, key_attempts=100):
    return await score(receipt=receipt, plan=PLAN, key=key, rows=rows_, judge=judge,
                       key_attempts=key_attempts)


def by_name(report) -> dict:
    return {m["name"]: m for m in report["metrics"]}


async def test_prejudge_gate_stops_over_cap():
    key = key_of(fact("f1"), identity("i1", "Osaka"))
    rows_ = rows([claim("c1")], [Entity("e1", "place", ("Kyoto",))])
    judge = Script(lambda p: ("met", [first_shown(p)[0]]))

    over = await _score(finished(wake(attempts=2_400)), rows_, key, judge)
    gate = over["prejudge"]
    assert (gate["decision"], gate["projected"], gate["cap"]) == ("stop", 2_503, 2_500)
    assert (gate["replay_attempts"], gate["key_attempts"], gate["leftover_entities"]) == (
        2_400, 100, 1)
    metrics = by_name(over)
    assert [metrics[n]["cause"] for n in ("recall", "precision", "entity_resolution")] == [
        "prejudge_over_cap"] * 3
    assert metrics["cites"]["status"] == "PASS" and judge.calls == 0  # no judge call was made

    fits = await _score(finished(wake(attempts=2_300)), rows_, key, judge)
    assert fits["prejudge"]["decision"] == "judge" and judge.calls > 0
    assert by_name(fits)["recall"]["status"] == "RECORDED"
    assert len(fits["spot_check"]) >= 2 and fits["verdicts"][0]["id"].startswith("recall:")

    matched_by_name = key_of(identity("i1", "Kyoto"))
    exact = await _score(finished(wake(attempts=2_489)), rows_, matched_by_name, judge,
                         key_attempts=10)
    assert (exact["prejudge"]["projected"], exact["prejudge"]["decision"]) == (2_500, "judge")
    stopped = await _score(finished(wake(attempts=2_490)), rows_, matched_by_name, judge,
                           key_attempts=10)
    assert (stopped["prejudge"]["projected"], stopped["prejudge"]["decision"]) == (2_501, "stop")
    assert by_name(stopped)["entity_resolution"]["status"] == "RECORDED"  # no judge call needed


@pytest.mark.parametrize(("receipt", "cause"), [
    (finished(wake(state="error", cause="cap")), "wake_not_closed:p1"),
    (finished(wake(leaks={"leaks": 1, "unavailable": 0})), "leak:p1"),
    (finished(wake(leaks={"leaks": 0, "unavailable": 1})), "leak:p1"),
    (finished(wake(served_models=("other",))), "model_unpinned:p1"),
    (finished(wake(unserved_rounds=1)), "model_unpinned:p1"),
    (finished(wake(embedded=False, cause="embedder_unavailable")), "wake_not_closed:p1"),
    (finished(stops=[{"cause": "egress"}]), "stopped:egress"),
    (finished(stages={"spike": {"status": "complete"}, "stage": {"status": "stopped"}}),
     "stage_incomplete"),
    (finished(wakes=[]), "no_wakes"),
])
async def test_score_invalid_run_is_unknown(receipt, cause):
    judge = Script()
    report = await _score(receipt, rows([claim()]), key_of(fact("f1")), judge)

    assert report["valid"] is False and report["cause"] == cause
    names = ("cites", "scope", "recall", "precision", "entity_resolution")
    assert {n: (m["status"], m["cause"]) for n, m in by_name(report).items()} == dict.fromkeys(
        names, ("UNKNOWN", cause))
    assert judge.calls == 0


async def test_score_a_valid_run_reports_value_interval_and_ids():
    claims = [claim("c1"), claim("c2", cites=("claim-1",))]
    items = (evidence(), evidence("claim-1", "claim"))
    rows_ = replace(rows(claims, items=items), shown={"p1": frozenset({"item-1", "claim-1"})})
    report = await _score(finished(), rows_, key_of(fact("f1")),
                          Script(lambda p: ("met", [first_shown(p)[0]])))

    metrics = by_name(report)
    assert metrics["cites"]["status"] == "FAIL" and (metrics["cites"]["numerator"],
                                                     metrics["cites"]["denominator"]) == (1, 2)
    assert metrics["scope"]["status"] == "PASS"
    assert metrics["recall"]["status"] == "RECORDED" and metrics["recall"]["threshold"] == 0.6
    assert metrics["precision"]["detail"]["seed"] and "seed" in metrics["precision"]["detail"]
    assert report["last_clock"] == CLOCK.isoformat() and report["valid"]
    assert any("splits are a lower bound" in limit for limit in report["limits"])
    assert {v["metric"] for v in report["verdicts"]} <= {"recall", "precision", "entity_resolution"}


def test_reflection_score_command_writes_a_private_report_and_refuses_unapproved(planned, tmp_path):
    run_dir, plan = tmp_path / "run", planned.plan
    argv = [str(plan), "--key", str(planned.key), "--run-dir", str(run_dir),
            "--run-budget", "10"]
    assert reflection_score_main(argv, approvals_path=planned.approvals) == 2  # no approval

    import hashlib

    from evals.approvals import append_approval

    append_approval("plan", hashlib.sha256(plan.read_bytes()).hexdigest(), path=planned.approvals)
    assert reflection_score_main(argv, approvals_path=planned.approvals) == 2  # no run dir

    from evals.plan import Plan
    from evals.reflection_replay import RECEIPT, PrivateRun
    from evals.reflection_score import REPORT, ROWS

    run = PrivateRun(run_dir)
    digest = hashlib.sha256(Plan.read(plan.read_bytes()).canonical()).hexdigest()
    run.write(RECEIPT, ReflectionReceipt(digest, wakes=[wake()]).canonical())
    run.write(ROWS, b'{"t": "rows", "unit": "generated-unit"}\n')

    class Offline:
        async def __aenter__(self):
            return Script()

        async def __aexit__(self, *exc):
            return False

    asked = []

    def judging(args):
        asked.append(args)
        return Offline()

    assert reflection_score_main(argv, judge=judging, approvals_path=planned.approvals) == 2
    assert asked == []  # no key log beside the key: UNKNOWN, refused before any judge call
    log = planned.key.parent / "key-candidates.jsonl"
    log.write_text('{"type": "call"}\n{"type": "fact"}\n')
    log.chmod(0o600)
    assert reflection_score_main(argv, judge=lambda args: Offline(),
                                 approvals_path=planned.approvals) == 1
    report = json.loads((run_dir / REPORT).read_text())
    assert report["valid"] is False and stat.S_IMODE((run_dir / REPORT).stat().st_mode) == 0o600

    planned.key.write_text('{"schema": 2, "edited": true}\n')
    assert reflection_score_main(argv, judge=lambda args: Offline(),
                                 approvals_path=planned.approvals) == 2  # the key changed


def test_reflection_rows_command_refuses_before_any_read(planned, tmp_path):
    import hashlib

    from evals.approvals import append_approval
    from evals.reflection_rows import reflection_rows_main

    reads = []

    def reader(args):
        reads.append(args)
        raise AssertionError("no read before the refusals")

    argv = [str(planned.plan), "--run-dir", str(tmp_path / "run"), "--clone-url", "postgresql://x/y",
            "--source-url", "postgresql://x/source"]
    assert reflection_rows_main(argv, reader=reader, approvals_path=planned.approvals) == 2
    append_approval("plan", hashlib.sha256(planned.plan.read_bytes()).hexdigest(),
                    path=planned.approvals)
    assert reflection_rows_main(argv, reader=reader, approvals_path=planned.approvals) == 2
    assert reads == []  # unapproved, then no receipt for the plan: refused with the reader unused


def days_of(*entries: dict) -> bytes:
    return "".join(json.dumps(e) + "\n" for e in entries).encode()


def day(ends_at: datetime, *rows_: dict) -> dict:
    return {"day": ends_at.date().isoformat(), "ends_at": ends_at.isoformat(), "rows": list(rows_)}


def day_row(row_id: str, reading: str | None) -> dict:
    return {"id": row_id, "at": CLOCK.isoformat(), "text": "", "persons": [], "media": True,
            "reading": reading}


def test_reading_facts_are_judged_only_with_a_reading_in_the_days_file():
    sighting = {**fact("f-photo", reading=True), "evidence": ["media-1"]}
    key = key_of(sighting)
    ends = CLOCK - timedelta(hours=1)  # the day the fact's first evidence falls in

    def judged(days: bytes) -> tuple[list[str], list[str]]:
        readable = readable_facts(key, days)
        found, unreadable = judged_facts(key, replace(rows(), readable=readable), CLOCK)
        return [f["id"] for f in found], unreadable

    assert judged(days_of(day(ends, day_row("media-1", "a cat on a sofa")))) == (["f-photo"], [])
    assert judged(days_of(day(ends, day_row("media-1", None)))) == ([], ["f-photo"])
    assert judged(days_of(day(ends, day_row("media-other", "a dog")))) == ([], ["f-photo"])
    later = CLOCK + timedelta(days=1)  # a reading on a day after the first evidence's day
    assert judged(days_of(day(ends, day_row("media-1", None)),
                          day(later, day_row("media-1", "a cat")))) == ([], ["f-photo"])
    assert judged(b"") == ([], ["f-photo"])  # no days file: every reading fact stays UNKNOWN
    plain = key_of(fact("f-plain"))
    assert readable_facts(plain, days_of(day(ends, day_row("media-1", "x")))) == frozenset()


def test_key_log_calls_are_the_key_spend(tmp_path):
    root = tmp_path / "key"
    root.mkdir(mode=0o700)
    log = root / "key-candidates.jsonl"
    with pytest.raises(ValueError, match="UNKNOWN key_log_missing"):
        key_attempts(log)
    log.write_text('{"type": "call", "day": "d"}\n{"type": "fact"}\n{"type": "call"}\n\n')
    with pytest.raises(ValueError, match="not a private regular file"):
        key_attempts(log)  # 0644: not read as a private run file
    log.chmod(0o600)
    assert key_attempts(log) == 2  # the calls only, never every record
    log.write_text('{"type": "call"}\nnot json\n')
    with pytest.raises(ValueError, match="UNKNOWN key_log_malformed"):
        key_attempts(log)
    log.write_text('{"day": "d"}\n')
    with pytest.raises(ValueError, match="UNKNOWN key_log_malformed"):
        key_attempts(log)
    with pytest.raises(ValueError, match="UNKNOWN key_log_missing"):
        key_attempts(tmp_path / "absent" / "key-candidates.jsonl")
    assert not (tmp_path / "absent").exists()  # reading never creates the key directory


async def test_key_log_spend_decides_the_prejudge_gate(tmp_path):
    root = tmp_path / "key"
    root.mkdir(mode=0o700)
    log = root / "key-candidates.jsonl"
    key = key_of(fact("f1"))
    rows_ = rows([claim("c1")])

    async def gate(calls: int) -> str:
        records = [{"type": "call"}] * calls + [{"type": "fact"}] * 200
        log.write_text("".join(json.dumps(r) + "\n" for r in records))
        log.chmod(0o600)
        report = await _score(finished(wake(attempts=10)), rows_, key, Script(),
                              key_attempts=key_attempts(log))
        return report["prejudge"]["decision"]

    assert await gate(2_488) == "judge"  # 2,488 + 10 + 2 judged = 2,500
    assert await gate(2_489) == "stop"


async def test_precision_judge_sees_the_cited_rows_and_the_claim_clock():
    from evals.judge import render_user_input

    seen = []
    cited = evidence(text="Mina said she moved to Osaka in May.")
    rows_ = rows([claim("c1", text="Mina lives in Osaka")], items=(cited,))
    judge = Script(lambda projection: (seen.append(render_user_input("x", projection).message),
                                       ("met", ()))[1])
    metric = await score_precision(rows_.claims, set(), judge, Ledger(), KEY, RUN, set(), rows_,
                                   {"p1": CLOCK})

    assert metric.status == "RECORDED" and len(seen) == 1
    message = seen[0]
    assert "Mina said she moved to Osaka in May." in message  # the cited row's text, not its id
    assert f'at_ms="{int((CLOCK - timedelta(hours=1)).timestamp() * 1000)}"' in message
    assert "Mina lives in Osaka" in message
    assert f'at_ms="{int(CLOCK.timestamp() * 1000)}"' in message  # the claim's clock

    gone = replace(rows_, evidence={})  # a cited row the judge cannot be shown
    unseen = await score_precision(rows_.claims, set(), judge, Ledger(), KEY, RUN, set(), gone,
                                   {"p1": CLOCK})
    assert (unseen.status, unseen.cause) == ("UNKNOWN", "cited_rows_unavailable")
    assert len(seen) == 1  # no call was made without the evidence


async def test_precision_spends_no_call_when_any_sampled_claim_lacks_a_cited_row():
    calls = []
    shown = evidence(text="Mina said she moved to Osaka in May.")
    rows_ = rows([claim("c1"), claim("c2", cites=("missing",))], items=(shown,))
    judge = Script(lambda projection: (calls.append(projection), ("met", ()))[1])
    metric = await score_precision(rows_.claims, set(), judge, Ledger(), KEY, RUN, set(), rows_,
                                   {"p1": CLOCK})

    assert (metric.status, metric.cause) == ("UNKNOWN", "cited_rows_unavailable")
    assert calls == []  # the whole sample is checked before any judge call


def test_an_open_ended_when_reads_without_a_dangling_to():
    assert _when({"from": "2026-10-01", "to": None, "tz": "Asia/Hong_Kong"}) == (
        "2026-10-01 Asia/Hong_Kong")


async def test_recall_prompt_carries_the_facts_structured_fields():
    from evals.judge import render_user_input

    seen = []
    judge = Script(lambda p: (seen.append(render_user_input("x", p).message), ("not_met", ()))[1])
    asked = {**fact("f1"), "when": {"from": "2026-05-01", "to": "2026-05-31", "tz": "HKT"}}
    await score_recall([asked], [claim("c1", persons=("alice", "bob"))], judge, Ledger(), KEY,
                       RUN, [])

    [message] = seen
    assert 'persons="alice"' in message and 'when="2026-05-01 to 2026-05-31 HKT"' in message
    assert 'persons="alice, bob"' in message  # the candidate claim's people
