"""The eval command line's surface: every flag `python -m evals` takes."""

import argparse
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

from evals.measurement import MEASURES
from evals.rebuilt.grading import DEFAULT_JUDGE_MODEL, DEFAULT_SAMPLES
from nora.subject.sandbox_restore import REVOCATION_AUTHORITY_ENV

BUDGET_MINUTES = 60


def run_input_bytes(value: str) -> int:
    """`--run-input-bytes`: a positive count of serialized wire bytes."""
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "input byte bound must be an integer") from None
    if n <= 0:
        raise argparse.ArgumentTypeError(
            "input byte bound must be positive")
    return n


def run_budget_for(value: str | None,
                   input_bytes: int | None = None) -> Any | None:
    """The parsed `--run-budget` bound, or None when the flag was not given.

    `input_bytes` is the parsed `--run-input-bytes` cap on cumulative
    serialized request bytes; it binds `RunBudget.max_input_bytes` and is
    refused on its own — a byte bound with no installed budget would
    silently gate nothing.
    """
    if value is None:
        if input_bytes is not None:
            raise ValueError("--run-input-bytes requires --run-budget")
        return None
    from nora.domain.run_budget import RunBudget

    if input_bytes is not None and input_bytes <= 0:
        raise ValueError("--run-input-bytes must be a positive integer")
    parts = value.split(",")
    if not 1 <= len(parts) <= 4:
        raise ValueError("--run-budget takes 1-4 fields")
    defaults: list[int | None] = [40, None, 40000, 30]
    vals: list[int | None] = []
    bad = False
    for i, p in enumerate(parts):
        p = p.strip()
        if not p or p.lower() in ("none", "-"):
            vals.append(defaults[i])
            continue
        try:
            vals.append(int(p))
        except ValueError:
            bad = True
    if bad or any(v is not None and v <= 0 for v in vals):
        raise ValueError(
            "--run-budget fields must be positive integers "
            "(empty or `none` IN = measured, not capped)")
    vals += defaults[len(vals):]
    return RunBudget(
        max_requests=vals[0], max_input_tokens=vals[1],
        max_output_tokens=vals[2],
        max_input_bytes=input_bytes,
        deadline=time.monotonic() + vals[3] * 60,
        output_reserve=4000)


def judge_timeout(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or not 0 < seconds <= 300:
        raise argparse.ArgumentTypeError("judge timeout must be finite and >0 and <=300 seconds")
    return seconds


def eval_parser() -> argparse.ArgumentParser:
    """Every flag `python -m evals` takes."""
    ap = argparse.ArgumentParser(prog="python -m evals")
    ap.add_argument("corpus", nargs="*", help="corpus name(s) — see --list")
    ap.add_argument("--class", dest="cls", action="append",
                     help="run every corpus in this S-class (e.g. S7); repeatable")
    ap.add_argument("--all", action="store_true", help="run every corpus")
    ap.add_argument("--list", action="store_true", help="list corpora and exit")
    ap.add_argument("--services", type=Path,
                    help="private per-corpus/draw HTTP recordings for protocol rehearsal")
    ap.add_argument(
        "--journey-cohort", type=Path, metavar="FILE",
        help="the declared private journey cohort: a versioned file of "
             "version-2 live-clock cases and the two judge aliases, "
             "required by the autonomous_journey corpus (selected by name; "
             "never part of --all or --class). Its plans are finite "
             "generated worlds declared per case in --services, and the "
             "run requires an explicit --run-budget. Generated-world input "
             "is protocol evidence only — behavior stays UNMEASURED")
    ap.add_argument("--measure", choices=MEASURES, default="protocol",
                    help="the bound claim: `protocol` rehearsal (behavior "
                         "UNMEASURED, including declared gateway fixtures) or "
                         "`behavioral` — declared journeys or tool selection with a model gateway")
    ap.add_argument(
        "--case", action="append", dest="cases", metavar="NAME",
        help="run only these cases of the named corpus; repeatable. A "
             "re-measurement asks about the cases that moved, and paying for "
             "a whole corpus to re-draw four of them is how a sample count "
             "gets chosen by budget instead of by the question.",
    )
    ap.add_argument(
        "--source-url", default=os.environ.get("NORA_EVAL_SOURCE_URL", ""),
        help="the deployment's CLONE (`*_eval`), read and never written; "
             "every case composes against a sandbox database cloned beside "
             "it. Defaults to NORA_EVAL_SOURCE_URL, else the clone the "
             "latest-source-db pointer names on the deploy host (else nora_eval), "
             "derived from its credentials (process env > .env > secret.toml). "
             "A name that is not a clone's is refused.",
    )
    ap.set_defaults(revocation_authority_url=os.environ.get(REVOCATION_AUTHORITY_ENV))
    ap.add_argument(
        "--deployment-config",
        default=os.environ.get("NORA_CONFIG")
        or str(Path.home() / "workspace" / "nora" / "config.toml"),
        help="the DEPLOYMENT's config.toml. Every subject is composed from it "
             "(rebuilt into config.evaluation.toml per run), because the "
             "example ships with almost everything off and running against it "
             "measures a different Nora.",
    )
    ap.add_argument(
        "--judge", nargs="?", const=DEFAULT_JUDGE_MODEL, default=None,
        help=(
            "grade JUDGED_CORPORA (S3/S9) with a model, not just structurally. "
            "Optional value overrides the judge model"
        ),
    )
    ap.add_argument("--judge-base-url", default="http://127.0.0.1:20128/v1")
    ap.add_argument("--grading-contract", type=Path)
    ap.add_argument("--grading-contract-sha256")
    ap.add_argument("--config", type=Path,
                    help="config.toml selecting the eval_judge provider and credentials")
    ap.add_argument("--judge-timeout", type=judge_timeout, default=300.0,
                    help="wall-clock seconds per judge draw (>0 and <=300)")
    ap.add_argument(
        "--judge-samples", type=int, default=DEFAULT_SAMPLES,
        help=(
            f"judge draws per case (default {DEFAULT_SAMPLES}). MEASURED at "
            "~211s a draw — lower it deliberately for a cheap run and say so"
        ),
    )
    ap.add_argument(
        "--reasons", action="store_true",
        help="print every case's grader reason, PASS included — for a "
             "routing corpus that is the list of tools each draw executed",
    )
    ap.add_argument(
        "--sample", type=int, default=1,
        help=(
            "draw each case this many times (evals.reading.sampled/"
            "sample_read) rather than once. One draw of a stochastic "
            "process is not a reading of it; the default of 1 is a cheap "
            "smoke run and says so"
        ),
    )
    ap.add_argument(
        "--allow-long", action="store_true",
        help=f"start a run estimated over {BUDGET_MINUTES} minutes. Only when the "
             "operator asked for a full run: the host's eval slots are shared",
    )
    _run_args(ap)
    return ap


def _run_args(ap: argparse.ArgumentParser) -> None:
    """The subject-override and run-budget flags."""
    ap.add_argument(
        "--subject-overrides", type=Path, metavar="FILE",
        help="a JSON object of dotted `SubjectSpec.overrides` keys applied to "
             "every composed subject (e.g. `computer.scoped.enabled`, "
             "`computer.scoped.registry`). The file's content and sha256 are "
             "recorded in `run_started` before any case composes — a declared "
             "subject seam, not a hidden patch.")
    ap.add_argument(
        "--run-budget", metavar="REQUESTS[,IN[,OUT[,MINUTES]]]",
        help="a hard dispatch bound installed before the first case composes: "
             "max model requests, max input tokens, max output tokens, max "
             "active minutes (defaults 40/measured/40000/30). An empty or "
             "`none` IN field means input is measured from provider usage, "
             "not capped — a strict input-token bound has no honest "
             "pre-dispatch measure and refuses every call. `chat.completions` "
             "calls that would cross it raise RunBudgetError BEFORE leaving — "
             "budget exhaustion is ERROR, never PASS.")
    ap.add_argument(
        "--run-input-bytes", type=run_input_bytes, metavar="BYTES",
        help="cumulative bound on serialized model-request bytes for the "
             "run, measured on the FINAL wire bodies at transport admission "
             "(RunBudget.max_input_bytes) — a size cap in bytes, never a "
             "provider-token or spend estimate. Requires --run-budget: the "
             "flag alone installs nothing and refuses rather than being "
             "ignored.")


def approve_parser() -> argparse.ArgumentParser:
    """`python -m evals approve`: record one operator decision out-of-band."""
    ap = argparse.ArgumentParser(prog="python -m evals approve")
    ap.add_argument("kind", choices=sorted(["plan", "lock", "calibration-set"]))
    ap.add_argument("hash", help="lowercase sha256 hex digest being approved")
    return ap


def calibrate_parser() -> argparse.ArgumentParser:
    """`python -m evals calibrate`: the canonical judge's calibration run."""
    ap = argparse.ArgumentParser(prog="python -m evals calibrate")
    ap.add_argument("--judge", required=True, help="eval_judge model alias")
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--calibration-set", type=Path,
                    default=(Path(__file__).resolve().parent / "calibration"
                    / "execution-traps.yaml"))
    ap.add_argument("--run-budget", required=True,
                    metavar="REQUESTS[,IN[,OUT[,MINUTES]]]")
    ap.add_argument("--run-input-bytes", type=run_input_bytes, metavar="BYTES")
    return ap


def approve_main(argv: list[str]) -> int:
    from evals.approvals import ApprovalError, append_approval
    args = approve_parser().parse_args(argv)
    try:
        append_approval(args.kind, args.hash)
    except ApprovalError as exc:
        print(f"approval refused: {exc}")
        return 2
    print(f"approved {args.kind} {args.hash}")
    return 0


def lock_main(argv: list[str]) -> int:
    from evals.calibrate import calibration_evidence_root
    from evals.judge_lock import CALIBRATION_PATH, LOCK_PATH, LockError, activate_lock, lock_hash

    parser = argparse.ArgumentParser(prog="python -m evals lock")
    parser.add_argument("--receipt", required=True, metavar="ID")
    parser.add_argument("--judge", required=True, metavar="ALIAS")
    parser.add_argument("--subject", required=True, metavar="MODEL")
    args = parser.parse_args(argv)
    try:
        lock = activate_lock(
            args.receipt, judge_alias=args.judge, subject_model=args.subject,
            evidence_root=calibration_evidence_root().expanduser(),
            lock_path=LOCK_PATH, calibration_path=CALIBRATION_PATH,
        )
    except (LockError, OSError, ValueError) as exc:
        print(f"lock refused: {exc}")
        return 2
    print(f"judge lock: {lock_hash(lock)}")
    return 0


def subject_config_main(argv: list[str]) -> int:
    from evals.approvals import ApprovalError
    from evals.judge_lock import LOCK_PATH, LockError, load_lock
    from evals.source import resolve_embedder_url
    from evals.subject_config import CutoverError, materialise_cutover
    from nora.subject.config_schema import ConfigError, PersonsError, StartupError

    parser = argparse.ArgumentParser(prog="python -m evals subject-config")
    parser.add_argument("--deployment-config", required=True, type=Path)
    parser.add_argument("--deployment-identity", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--judge-model", metavar="ALIAS")
    parser.add_argument(
        "--embedder-url", metavar="URL",
        help="the embedder as published to this host, when the deployment's URL names "
             "a container network (else NORA_EVAL_EMBEDDER_URL from the environment, then "
             "from the deployment's .env)")
    args = parser.parse_args(argv)
    try:
        embedder_url = resolve_embedder_url(args.embedder_url, args.deployment_config.parent)
    except (OSError, ValueError) as exc:
        print(f"subject config refused: {exc}", file=sys.stderr)
        return 2
    try:
        lock = load_lock(LOCK_PATH)
        changed, digests = materialise_cutover(
            example=Path(__file__).resolve().parents[1] / "config.example.toml",
            deployment=args.deployment_config, identity=args.deployment_identity,
            out=args.out, judge_model=args.judge_model, embedder_url=embedder_url,
            subject_model=lock.subject_model if lock.receipt_id is not None else None,
        )
    except (ApprovalError, OSError, UnicodeError):
        message = "subject input or output unavailable"
    except (ConfigError, CutoverError, LockError, PersonsError, StartupError) as exc:
        message = str(exc)
    else:
        print("changed paths: " + (", ".join(changed) or "(none)"))
        for name, digest in digests.items():
            print(f"{name} sha256: {digest}")
        return 0
    print(f"subject config refused: {message}", file=sys.stderr)
    return 2


def calibrate_main(argv: list[str]) -> int:
    """The live entry point: a live slot, explicit finite dispatch budget, approval first."""
    import asyncio

    from opentelemetry import trace

    from evals.approvals import ApprovalError, require_approval
    from evals.backbone import _prefill_capture
    from evals.calibrate import (
        CalibratedItem,
        CalibrationError,
        calibration_evidence_root,
        digest_bytes,
        parse_calibration_set,
        receipt_payload,
        run_calibration,
        write_receipt,
    )
    from evals.judge import CanonicalJudge
    from nora.domain.run_budget import active_run_budget
    from nora.subject.eval_evidence import EvidenceError, RunEvidence
    from nora.subject.obtain import MIN_REDACTABLE_CREDENTIAL, model_endpoint, read_eval_credentials
    from nora.subject.run_budget_transport import bounded_http_client
    from nora.subject.run_id import new_run_id
    from nora.subject.sandbox import EvalLockHeldError, eval_live_slot

    args = calibrate_parser().parse_args(argv)
    try:
        set_bytes = args.calibration_set.read_bytes()
        require_approval("calibration-set", digest_bytes(set_bytes))
        calibration = parse_calibration_set(set_bytes)
        budget = run_budget_for(args.run_budget, input_bytes=args.run_input_bytes)
        if budget is None:
            raise ValueError("calibration requires --run-budget")
        base_url, api_key, effective = model_endpoint(args.config, "eval_judge", args.judge)
        with eval_live_slot() as lock_fd:
            _prefill_capture()
            evidence_root = calibration_evidence_root().expanduser()
            if api_key and len(api_key) < MIN_REDACTABLE_CREDENTIAL:
                raise CalibrationError("a configured credential is too short to redact")
            # The routed key can come from a secret file beside the supplied config.
            secrets = [api_key, *read_eval_credentials(args.config)]
            token = active_run_budget.set(budget)
            try:
                evidence = RunEvidence(
                    run_id=new_run_id(), lock_fd=lock_fd, private_root=evidence_root,
                    metadata={"purpose": "calibration", "judge_alias": effective,
                              "calibration_set_digest": calibration.digest},
                    secrets=secrets,
                )

                async def run() -> tuple[str, list[CalibratedItem]]:
                    async with bounded_http_client() as client:
                        judge = CanonicalJudge(
                            base_url=base_url, api_key=api_key, model=effective, client=client)
                        return await run_calibration(
                            judge=judge, calibration=calibration, evidence=evidence, budget=budget)

                with evidence.capture(trace.get_tracer_provider()):
                    served, results = asyncio.run(run())
                receipt = receipt_payload(
                    set_digest=calibration.digest, served_model=served,
                    evidence_run=evidence.path.name, results=results)
                write_receipt(receipt, evidence_root)
            finally:
                active_run_budget.reset(token)
    except (ApprovalError, CalibrationError, EvalLockHeldError, EvidenceError, ValueError,
            OSError) as exc:
        print(f"calibration refused: {exc}")
        return 2
    print(f"calibration receipt: {receipt['receipt_id']}")
    return 0
