"""`python -m evals CORPUS...` — run selected corpora, print the measurements.

Runs whichever corpora you name, not "everything." A full run over every case
is hours of judged samples, so `--corpus` / `--class` / `--all` are three ways
to say how much you actually want.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import signal
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals import pseudonyms
from evals.accounting import accepted, accounted, describe_outcome
from evals.backbone import (
    PASS,
    RUN_ID,
    _prefill_capture,
    drain_spend,
    retain_report,
)
from evals.cli import BUDGET_MINUTES, eval_parser, run_budget_for
from evals.grading_contract import GradingContract
from evals.journey_cohort import bound_selection, grading_selection, validate_routing_selection
from evals.measurement import PROTOCOL, Measurement
from evals.reading import base_name, read, sample_read
from evals.rebuilt.grading import DEFAULT_SAMPLES, Judge
from evals.scenarios import (
    CORPUS_ENTRY,
    JOURNEY_CORPORA,
    JUDGE_REQUIRED,
    JUDGED_CORPORA,
    census,
    corpus_entry,
    enabled_plugins,
    experiment_for,
    selected_cases,
)
from evals.services import load_services
from evals.source import EVAL_CLONE as EVAL_CLONE
from evals.source import source_url_for
from evals.subject_config import materialise
from evals.terminal import safe_print as print
from nora.subject import (
    SharedDatabaseMutatedError,
    SourceRevisionMismatchError,
    assert_shared_databases_unchanged,
    close_private_blank_templates,
    refuse_if_source_diverges_from_head,
    shared_database_versions,
    sweep_stale_private_blank_templates,
)
from nora.subject.eval_evidence import (
    EvidenceError,
    RunEvidence,
    evaluation_export_for,
    fingerprint,
    revision,
)
from nora.subject.sandbox import EvalLockHeldError, eval_live_slot, source_db_lock

#: Coarse S-class grouping for `--class`. Approximate on purpose where a
#: corpus is not wholly one class — good enough to pick
#: "which corpora" without re-deriving the map's own nuance here.
#: S2/S4/S5 have no corpus at all (hand-written `Case`s only, not part of
#: `evals/corpora/`), so they are not selectable through this script.
CORPUS_CLASS: dict[str, str] = {
    "being_contradicted": "S3",
    "tool_reporting": "S3",
    "reply_delivery": "S2", "tool_selection": "S2",
    "no_trigger": "S7",
    "near_miss": "S7",
    "trigger": "S7",
    "injections": "S9",
    "presence": "S3",
    "appearance": "S3",
    "personality": "S3",
    "conversational_recall": "S3",
}

#: What one draw costs in seconds, for the run budget below. Unjudged is 46 s, from one
#: corpus (`tool_selection --sample 3`, n=259 on the deploy host), used for all corpora.
#: Judged is ~211 s at default judge samples; the 165 s difference splits per judge sample.
UNJUDGED_DRAW_SECONDS = 46
JUDGED_DRAW_SECONDS = 211
JUDGE_SAMPLE_SECONDS = (JUDGED_DRAW_SECONDS - UNJUDGED_DRAW_SECONDS) / DEFAULT_SAMPLES

#: The longest run `python -m evals` starts without `--allow-long`. The deploy
#: host has a few live eval slots (`NORA_EVAL_MAX_CONCURRENT`), shared by every
#: session: a run that holds one past an hour holds up every other session's PR.


@dataclass(frozen=True)
class Estimate:
    """A run's size and its cost bound, before any draw."""

    cases: int
    sample: int
    draws: int
    seconds: int

    @property
    def minutes(self) -> float:
        return self.seconds / 60

    def line(self) -> str:
        return (
            f"estimate: {self.cases} cases x {self.sample} samples x 1 arm = "
            f"{self.draws} draws, ~{self.minutes:.0f} min"
        )


def estimate(
    selection: list[tuple[int, bool]], sample: int, judge_samples: int = DEFAULT_SAMPLES,
) -> Estimate:
    """`selection` is one `(cases, judged)` per corpus the run draws."""
    cases = sum(n for n, _ in selection)
    judged_draw = UNJUDGED_DRAW_SECONDS + judge_samples * JUDGE_SAMPLE_SECONDS
    seconds = round(sum(
        n * sample * (judged_draw if judged else UNJUDGED_DRAW_SECONDS)
        for n, judged in selection
    ))
    return Estimate(cases=cases, sample=sample, draws=cases * sample, seconds=seconds)


def over_budget(est: Estimate, *, allow_long: bool) -> str | None:
    """Why a run this size is refused, or None when it may start."""
    if allow_long or est.minutes <= BUDGET_MINUTES:
        return None
    return (
        f"~{est.minutes:.0f} min is over the {BUDGET_MINUTES}-minute budget. The "
        "deploy host's eval slots are shared, so a run that holds one past an hour "
        "blocks every other session. Narrow it with --case or --class, or lower "
        "--sample; pass --allow-long only when the operator asked for a full run"
    )


def _list_corpora() -> None:
    for name in sorted([*CORPUS_ENTRY, *JOURNEY_CORPORA]):
        judged = ("journey; --journey-cohort + --services worlds; --run-budget"
                  " required; --measure behavioral else behavior UNMEASURED"
                  if name in JOURNEY_CORPORA else
                  "judged" if name in JUDGED_CORPORA else "structural")
        print(f"{name:24} entry={corpus_entry(name):14} "
              f"{CORPUS_CLASS.get(name, '?'):3} {judged}")


_REPO_ROOT = Path(__file__).resolve().parents[1]

def _corpora_for(args: argparse.Namespace) -> list[str]:
    if args.all:
        return sorted(CORPUS_ENTRY)
    selected = set(args.corpus or [])
    for cls in args.cls or []:
        selected |= {name for name, c in CORPUS_CLASS.items() if c == cls}
    unknown = selected - set(CORPUS_ENTRY) - JOURNEY_CORPORA
    if unknown:
        print(f"unknown corpus/class selection: {sorted(unknown)}", file=sys.stderr)
        raise SystemExit(2)
    return sorted(selected)


def _print_spend() -> None:
    """What this corpus actually spent, and whether any call was TRUNCATED.

    Printed on every run because it is free — the numbers ride on spans this
    process already captures for `agent.prefill` — and because a truncation is
    otherwise diagnosed by changing a ceiling and re-running while the call's
    own `finish_reason` sits in memory unread.
    """
    spend = drain_spend()
    if not spend["calls"]:
        return
    line = (
        f"  spend: {spend['calls']} model call(s), in={spend['input']} "
        f"(cached {spend['cached']}, fresh {spend['fresh']}), out={spend['output']}"
    )
    if spend["truncated"]:
        line += f"   TRUNCATED: {spend['truncated']}"
    print(line)
    # The SUBJECT'S OWN TURNS only — the calls under her `invoke_agent` span,
    # without background passes the drive also spawns (the standing fold).
    # This is the per-turn unit.
    turn = spend.get("turn") or {}
    if turn.get("turns"):
        n = turn["turns"]
        print(
            f"  turn:  {turn['calls']} call(s) over {n} turn(s) "
            f"({turn['calls'] / n:.2f}/turn), in/turn={turn['input'] // n} "
            f"(fresh {turn['fresh'] // n}, cached {turn['cached'] // n}), "
            f"out/turn={turn['output'] // n}"
        )


def _sweep_stale_private_blanks(source_url: str) -> None:
    """Drop private blank templates (`<template>_run_<ts>-<nonce>`) a KILLED run left behind."""
    # Never fatal: a sweep that cannot reach Postgres says so, and this run's own
    # `_blank_template` call would hit the same connection problem moments later.
    try:
        swept = asyncio.run(sweep_stale_private_blank_templates(source_url))
    except Exception as exc:  # noqa: BLE001 — reported, never a reading
        print(f"postgres: stale private-blank sweep failed: {type(exc).__name__}: {exc}")
        return
    if swept:
        print(f"postgres: swept {len(swept)} stale private blank template(s) left by a killed run")


def _run_one(
    name: str, *, source_url: str, judge: Judge | None, sample: int,
    only: frozenset[str] | None = None, all_reasons: bool = False,
    subject_overrides: dict[str, Any] | None = None,
    contract: GradingContract | None = None, services: dict[str, Any] | None = None,
    cohort: Any = None, measurement: Measurement = PROTOCOL,
    revocation_authority_url: str | None = None,
    plugins: tuple[str, ...] | None = None,
) -> bool:
    experiment, task = experiment_for(
        name, source_url=source_url, judge=judge, sample=sample, only=only,
        overrides=subject_overrides,
        contract=contract, services=services,
        cohort=cohort, measurement=measurement,
        revocation_authority_url=revocation_authority_url,
        plugins=plugins,
    )
    report = experiment.run_evaluations(task=task)
    coverage, outcome = accounted(report, experiment, measurement=measurement)
    from nora.subject.eval_evidence import current

    if evidence := current():
        retained = retain_report(evidence, name, report, experiment=experiment,
                                 coverage=coverage, measurement=measurement)
        outcome = retained["outcome"]
        evidence.check()
        evidence.record("corpus_report", **retained)
    scope = f" [{len(experiment.cases)} selected]" if only else ""
    print(f"--- {name}: {census(name, cohort=cohort, plugins=plugins)}{scope} ---")
    print(f"mode: {measurement.phrase}; model behavior: {outcome['behavior']['status']}")
    describe_outcome(coverage, outcome)
    _print_spend()
    if sample > 1:
        readings = sample_read(report)
        # Keep unresolved judgments distinct from failures and errored draws.
        reasons: dict[str, list[str]] = {}
        for case_row, outputs in zip(report.cases, report.detailed_results, strict=True):
            for out in outputs:
                if all_reasons or getattr(out, "label", None) != PASS:
                    reasons.setdefault(base_name(case_row["name"]), []).append(
                        f"{out.label}: {out.reason}")
        ok = True
        for case_name, r in sorted(readings.items()):
            split = ("" if r.verdict == PASS else
                     f"  [{r.passed} pass / {r.failed} fail / "
                     f"{r.reviewed} review / {r.errored} error]")
            print(f"  {case_name:40} {r.verdict}{split}")
            # One line per DISTINCT reason: three draws failing the same way
            # is one fact, and printing it three times hides that it is.
            for reason in dict.fromkeys(reasons.get(case_name, ())):
                print(f"      {reason}")
            ok = ok and r.verdict == PASS
        return ok and accepted(coverage, outcome)
    reading = read(report)
    print(f"  passed={reading.passed} failed={reading.failed} "
          f"reviewed={reading.reviewed} errored={reading.errored}")
    if not reading.accepted or measurement.behavioral:
        for case_row, outputs in zip(report.cases, report.detailed_results, strict=True):
            for out in outputs:
                if getattr(out, "label", None) != PASS or measurement.behavioral:
                    print(f"  {case_row['name']:40} {out.label:6} {out.reason}")
    return reading.accepted and accepted(coverage, outcome)


def main() -> int:
    """The whole run, from its first line to its last, holds one of the host's
    live eval slots (`eval_live_slot`). A run that finds every slot held is
    refused before it does anything."""
    if len(sys.argv) > 1 and sys.argv[1] == "computer-scope":
        from evals.computer_scope import computer_scope_main
        return computer_scope_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "plan":
        from evals.plan import plan_main
        return plan_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        from evals.runner_cli import run_main
        previous_sigterm = signal.signal(signal.SIGTERM, _raise_on_sigterm)
        try:
            return run_main(sys.argv[2:])
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)
    if len(sys.argv) > 1 and sys.argv[1] == "templates":
        from evals.templates_cli import templates_main
        return templates_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "compare":
        from evals.compare import compare_main
        return compare_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] == "subject-config":
        from evals.cli import subject_config_main
        return subject_config_main(sys.argv[2:])
    if len(sys.argv) > 1 and sys.argv[1] in {"approve", "calibrate", "lock"}:
        from evals.cli import approve_main, calibrate_main, lock_main
        return {"approve": approve_main, "calibrate": calibrate_main, "lock": lock_main}[
            sys.argv[1]](sys.argv[2:])
    try:
        with eval_live_slot() as lock_fd:
            return _main(lock_fd=lock_fd)
    except (EvalLockHeldError, EvidenceError) as exc:
        print(f"refusing to run: {exc}", file=sys.stderr)
        return 2


def _main(*, lock_fd: int = -1) -> int:
    ap = eval_parser()
    args = ap.parse_args()
    if args.list and (
        args.grading_contract or args.grading_contract_sha256
    ):
        ap.error("this zero-dispatch operation does not consume a grading contract")
    if args.list:
        _list_corpora()
        return 0

    names = _corpora_for(args)
    only = frozenset(args.cases) if args.cases else None
    if only and len(names) != 1:
        print(
            "--case names cases OF ONE corpus; pass exactly one corpus name "
            f"(got {names or 'none'})",
            file=sys.stderr,
        )
        return 2
    if not names:
        print("no corpus selected — pass names, --class, --all, or --list", file=sys.stderr)
        return 2
    try:
        args.service_inputs = load_services(args.services) if args.services else None
        # THE JOURNEY SELECTION binds and refuses here, before anything
        # composes or a model is called: cohort, per-case worlds, judges,
        # budget, and the measurement claim agreeing with every world.
        args.bound_cohort = bound_selection(args, names, only)
    except (OSError, ValueError, TypeError) as exc:
        print(f"refusing to run: {exc}", file=sys.stderr)
        return 2
    needs_judge = sorted(set(names) & JUDGE_REQUIRED)
    if needs_judge and not args.judge:
        # Refused BEFORE anything is spent: every case would pay for its
        # model call and then ERROR, because its only reading is the judge's.
        print(
            f"refusing to run: {needs_judge} graded by a judge only — pass --judge",
            file=sys.stderr,
        )
        return 2
    from evals.grading_contract import contract_for
    args.bound_contract = contract_for(
        args, entrypoint="eval",
        judges=((args.judge,) if args.judge else ()) + (
            args.bound_cohort.judges if args.bound_cohort else ()),
        selection=grading_selection(args, names, only),
    )
    from opentelemetry import trace

    _prefill_capture()
    subject_overrides: dict[str, Any] | None = None
    overrides_sha: str | None = None
    if args.subject_overrides is not None:
        try:
            from evals.subject_config import load_overrides

            subject_overrides, overrides_sha = load_overrides(args.subject_overrides)
        except (OSError, ValueError, TypeError) as exc:
            print(f"refusing to run: {exc}", file=sys.stderr)
            return 2
    # Bound dispatches, including model reads during composition.
    try:
        budget = run_budget_for(args.run_budget, input_bytes=args.run_input_bytes)
    except ValueError as exc:
        print(f"refusing to run: {exc}", file=sys.stderr)
        return 2
    export = evaluation_export_for(Path(args.deployment_config))
    try:
        evidence = RunEvidence(run_id=RUN_ID, lock_fd=lock_fd, metadata={
            "grading_contract": {**args.bound_contract.receipt(),
                                 "selection": grading_selection(args, names, only)},
            **revision(_REPO_ROOT), "corpora": names, "cases": sorted(only or ()),
            "sample": args.sample, "judge": args.judge, "judge_samples": args.judge_samples,
            "deployment_config_sha256": fingerprint(Path(args.deployment_config)),
            "lock_acquired": True,
            "measurement": args.bound_measurement.mode,
            **({"subject_overrides_file": str(args.subject_overrides),
                "subject_overrides_sha256": overrides_sha,
                "subject_overrides": subject_overrides}
               if subject_overrides is not None else {}),
            **({"run_budget": budget.as_metadata()} if budget is not None else {}),
        })
    except OSError as exc:
        raise EvidenceError(f"cannot prepare private eval evidence ({type(exc).__name__})") from exc
    print(f"private eval evidence: {evidence.path}")
    from nora.domain.run_budget import active_run_budget
    token = active_run_budget.set(budget) if budget is not None else None
    try:
        with evidence.capture(trace.get_tracer_provider(), export=export):
            args.bound_contract.record()
            if args.bound_cohort is not None:
                args.bound_cohort.record(evidence)
            trace_id = trace.get_current_span().get_span_context().trace_id
            print(f"eval trace: {trace_id:032x}")
            rc = _execute(args, names, only, subject_overrides=subject_overrides)
            if budget is not None:
                evidence.record("run_budget_final", **budget.as_metadata())
                # A spent/invalid budget can never read as success — the
                # terminal check turns a last-call overrun into rc 1, never 0.
                if budget.spent is not None:
                    evidence.record("run_budget_spent", reason=budget.spent)
                    rc = 1
            evidence.exit_code = rc
            return rc
    finally:
        if token is not None:
            active_run_budget.reset(token)


def _execute(args: argparse.Namespace, names: list[str], only: frozenset[str] | None,
             *, subject_overrides: dict[str, Any] | None = None) -> int:
    from nora.subject.eval_evidence import current

    args.service_inputs = getattr(args, "service_inputs", None)
    if args.service_inputs and (evidence := current()):
        args.service_inputs.record(evidence)
    try:
        source_url = source_url_for(args.source_url, Path(args.deployment_config).parent)
    except ValueError as exc:
        print(f"refusing to run: {exc}", file=sys.stderr)
        return 2
    # Concurrent runs share the source; replacing or dropping it waits for every reader.
    try:
        with source_db_lock(source_url), _subject_config_target() as config_target:
            return _execute_on_source(args, names, only, source_url, config_target,
                                      subject_overrides=subject_overrides)
    except EvalLockHeldError as exc:
        print(f"refusing to run: {exc}", file=sys.stderr)
        return 2


@contextlib.contextmanager
def _subject_config_target() -> Iterator[Path]:
    # The run's private evidence directory, else an owner-only temporary one: two runs from one
    # checkout never share the generated config. Subjects find it through `SUBJECT_CONFIG_ENV`.
    from nora.subject.eval_evidence import current
    from nora.subject.obtain import SUBJECT_CONFIG_ENV

    with contextlib.ExitStack() as stack:
        evidence = current()
        directory = evidence.path if evidence is not None else Path(stack.enter_context(
            tempfile.TemporaryDirectory(prefix="nora-eval-config-")))
        target = directory / "config.evaluation.toml"
        previous = os.environ.get(SUBJECT_CONFIG_ENV)
        os.environ[SUBJECT_CONFIG_ENV] = str(target)
        try:
            yield target
        finally:
            if previous is None:
                os.environ.pop(SUBJECT_CONFIG_ENV, None)
            else:
                os.environ[SUBJECT_CONFIG_ENV] = previous


def _execute_on_source(args: argparse.Namespace, names: list[str], only: frozenset[str] | None,
                       source_url: str, config_target: Path, *,
                       subject_overrides: dict[str, Any] | None) -> int:
    # FAIL-CLOSED, BEFORE ANY CASE: the source is read-only and this run will
    # never migrate it, so a branch ahead of (or behind) it would silently
    # misread it rather than write to it — `snapshot()` naming a column the
    # source predates fails deep inside a case with a message that names the
    # column, not the reason (`nora.subject.sandbox.
    # refuse_if_source_diverges_from_head`'s own docstring).
    try:
        refuse_if_source_diverges_from_head(source_url)
    except SourceRevisionMismatchError as exc:
        print(f"refusing to run: {exc}", file=sys.stderr)
        return 2

    # LEAKED PRIVATE BLANKS, before any case: `_blank_template`'s own copies
    # from a run this host `kill -9`'d (or one that raced this run to death
    # some other way) before its `finally` ever ran. Never the shared names
    # — see `sweep_stale_private_blank_templates`'s own age+connection guard.
    _sweep_stale_private_blanks(source_url)

    # THE GUARD, re-read in the `finally` below: a run must never change the Alembic version of
    # the source clone or its `_blank` template, which every other session on the host reads.
    # It measures the outcome rather than trusting `_blank_template`'s own guard.
    shared_before = shared_database_versions(source_url)

    # A SIGTERM (`kill <pid>`, no `-9`) must not skip the `finally` below —
    # cleanup and the guard are exactly what a killed run needs most, since
    # nothing else will ever run them for it. Turned into an ordinary
    # `SystemExit` (see `_raise_on_sigterm`), which the `try/finally`
    # structure below handles like any other exception; restored in THIS
    # function's own `finally` so a caller that imports `main()` (a test)
    # never leaves the process's signal table changed.
    previous_sigterm = signal.signal(signal.SIGTERM, _raise_on_sigterm)
    try:
        try:
            # THE SUBJECT'S CONFIG, rebuilt privately for this run before any case: a stale file
            # measures a Nora nobody deploys, and `materialise()` refuses a config that disagrees
            # with the deployment outside `ALLOWED_TO_DIFFER`.
            try:
                generated = materialise(
                    example=_REPO_ROOT / "config.example.toml",
                    deployment=Path(args.deployment_config),
                    target=config_target,
                )
            except FileNotFoundError:
                print(
                    f"--deployment-config {args.deployment_config!r} does not exist. "
                    "An eval subject composes the DEPLOYMENT's config, never "
                    "config.example.toml — the example ships with almost everything "
                    "off, and running against it measures a different Nora "
                    "(docs/engineering/evaluation-subject.md). Run this where the "
                    "deployment lives, or point --deployment-config at its "
                    "config.toml.",
                    file=sys.stderr,
                )
                return 2
            except ValueError as exc:
                print(f"refusing to run: {exc}", file=sys.stderr)
                return 2
            from nora.subject.eval_evidence import current

            if evidence := current():
                evidence.record("subject_config", sha256=fingerprint(Path(generated)))
            print(f"subject config rebuilt from {args.deployment_config} -> {generated}; "
                  f"plugin cases from: {(plugins := enabled_plugins(Path(generated)))}")
            measurement = getattr(args, "bound_measurement", None) or PROTOCOL
            print(f"run {RUN_ID}: {measurement.phrase} with case-owned external services")
            print(pseudonyms.status())

            # THE BUDGET, before any draw (and before the graph surface's
            # checks): the size of what this run would draw, and a refusal over
            # `BUDGET_MINUTES` unless the operator asked for it.
            cohort = getattr(args, "bound_cohort", None)
            try:
                est = estimate([
                    (len(selected_cases(n, only=only, cohort=cohort, plugins=plugins)),
                     bool(args.judge) and n in JUDGED_CORPORA)
                    for n in names
                ], args.sample, args.judge_samples)
            except ValueError as exc:
                print(f"refusing to run: {exc}", file=sys.stderr)
                return 2
            print(est.line())
            if (why := over_budget(est, allow_long=args.allow_long)) is not None:
                print(f"refusing to run: {why}", file=sys.stderr)
                return 2
            if contract := getattr(args, "bound_contract", None):
                contract.verify_cases({f"{n}:{c.name}": c for n in names
                    for c in selected_cases(n, only=only, cohort=cohort, plugins=plugins)})
            if measurement.behavioral and names == ["tool_selection"]:
                validate_routing_selection(args, Path(generated), subject_overrides or {}, only)
            judge = _eval_judge(args) if args.judge else None
            ok = True
            for name in names:
                ok = _run_one(
                    name, source_url=source_url, judge=judge, sample=args.sample,
                    only=only, all_reasons=args.reasons, subject_overrides=subject_overrides,
                    contract=getattr(args, "bound_contract", None),
                    services=(args.service_inputs.corpora.get(name)
                              if args.service_inputs else None),
                    cohort=getattr(args, "bound_cohort", None),
                    measurement=measurement,
                    revocation_authority_url=args.revocation_authority_url, plugins=plugins) and ok
            return 0 if ok else 1
        finally:
            # Check shared databases even on a case failure or SIGTERM. Cleanup precedes the
            # assertion so a private copy never counts as "left behind"
            # against the shared names it was built to protect.
            asyncio.run(close_private_blank_templates())
            try:
                assert_shared_databases_unchanged(source_url, shared_before)
            except SharedDatabaseMutatedError as exc:
                # Loud on purpose: this must never read as merely a nonzero
                # exit among the run's own — it is a DIFFERENT session's next
                # run that pays for it. Re-raised, not swallowed into a
                # return code: ERROR is never a PASS (CLAUDE.md), and
                # (whether or not a case ALSO raised — Python chains the two
                # automatically, `__context__`) this is caught by nothing
                # upstream of `if __name__ == "__main__":`, so it is the
                # last word this process prints.
                print(f"ERROR: {exc}", file=sys.stderr)
                raise
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)


def _eval_judge(args: argparse.Namespace) -> Judge:
    """The eval judge the corpus runs grade against (`rebuilt.grading.Judge`)."""
    return Judge(
        base_url=args.judge_base_url, model=args.judge, samples=args.judge_samples,
        config_path=args.config, timeout_seconds=args.judge_timeout,
        contract=getattr(args, "bound_contract", None))


def _raise_on_sigterm(signum: int, frame: object) -> None:
    """Turn a SIGTERM into an ordinary `SystemExit`, so `main()`'s
    `try/finally` still runs `close_private_blank_templates` and
    `assert_shared_databases_unchanged` — the ONLY way a `kill <pid>`'d run
    (as opposed to `kill -9`, which no userspace code can intercept) still
    drops its own private database and still checks the shared ones before
    it dies. `SystemExit`, not a plain exception: uncaught, it exits quietly
    with `.code` as the process's exit status (Python's own top-level
    handling for `SystemExit`), rather than printing a traceback that would
    bury the guard's own `ERROR:` line if one fires.

    143 = 128 + `SIGTERM`(15) — the shell's own convention for "died to a
    signal", so a caller checking the exit code sees the ordinary shape.
    """
    raise SystemExit(143)


if __name__ == "__main__":
    raise SystemExit(main())
