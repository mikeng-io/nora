"""Build, list and drop the registered templates a keeping run reuses."""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from pathlib import Path

from opentelemetry import trace

from evals.approvals import trusted_path
from evals.backbone import _prefill_capture
from evals.plan import (
    REPO,
    Plan,
    SourceCut,
    clean_head,
    config_option,
    read_source_cut,
    source_option,
)
from evals.runner_cli import OfflineRun, template_commits, trial_moments
from evals.template_watchdog import (
    DEFAULT_BATCH_PAUSE_SECONDS,
    CutPacing,
    ProductionWatchError,
    watch_build,
)
from nora.subject.bridge_stubs import discord_channels
from nora.subject.eval_evidence import EvidenceError, RunEvidence
from nora.subject.obtain import (
    read_eval_credentials,
    subject_identity_backend,
    subject_memory_index,
)
from nora.subject.sandbox import EvalLockHeldError, close_private_blank_templates, eval_host_lock
from nora.subject.sandbox_registration import (
    RegisteredTemplates,
    drop_kept,
    kept_templates,
    require_file_identity,
)
from nora.subject.sandbox_trial import MomentSurvey


def _print_survey(results: list[MomentSurvey]) -> None:
    def counts(values: dict[str, int]) -> str:
        return ", ".join(f"{key}={n}" for key, n in values.items()) or "-"

    print("moment | status | future_rows | unreverted_updates | fk_orphans | errors")
    for row in results:
        print(" | ".join((
            row.cut, row.status, counts(row.future_rows), counts(row.unreverted_updates),
            counts(row.fk_orphans), ", ".join(row.errors) or "-",
        )))


_DEFAULT_BATCH_SIZE = 500
_MAX_BATCH_SIZE = 2000


async def build(
    args: argparse.Namespace, *, root: Path = REPO,
    read_cut: Callable[[str], Awaitable[SourceCut]] = read_source_cut,
    template: str | None = None,
) -> tuple[str, ...]:
    plan = Plan.read(args.plan.read_bytes())
    reuse = getattr(args, "reuse_template", None)
    survey = getattr(args, "survey", False)
    if survey and not reuse:
        raise ValueError("--survey requires --reuse-template and an offline plan")
    results: list[MomentSurvey] = []
    commits = await asyncio.to_thread(template_commits, root) if reuse else ()
    if clean_head(root) != plan.subject_sha:
        raise ValueError("subject SHA changed")
    authority = plan.verify_revocation_authority(args.revocation_authority_url)
    secrets = read_eval_credentials(args.config) if args.config else ()
    with eval_host_lock() as lock_fd:
        _prefill_capture()
        metadata = plan.model_dump(include={"subject_sha", "revocation_authority"})
        evidence = RunEvidence(run_id="templates", lock_fd=lock_fd,
                               private_root=args.evidence_root, metadata=metadata,
                               secrets=secrets)
        with evidence.capture(trace.get_tracer_provider()):
            stack = AsyncExitStack()
            batch_size = getattr(args, "batch_size", _DEFAULT_BATCH_SIZE)
            batch_pause = getattr(args, "batch_pause_seconds", DEFAULT_BATCH_PAUSE_SECONDS)
            pacing = CutPacing(
                evidence=evidence, pause_seconds=args.pause_seconds, watch_io=args.production_watch,
                batch_pause_seconds=batch_pause,
            )
            templates = RegisteredTemplates(
                stack, source_cut=plan.source_cut.model_dump_json(),
                code_sha=plan.subject_sha, keep=True, revocation_authority_url=authority,
                reuse_template=reuse, reuse_commits=commits, registration_batch_size=batch_size,
                before_registration_batch=pacing.before_registration_batch,
            )
            started = False

            async def prebuild() -> tuple[str, ...]:
                nonlocal started
                if await read_cut(args.source_url) != plan.source_cut:
                    raise ValueError("source cut changed")
                subject, trials = OfflineRun(root=root)._load_trials(plan, args)
                require_file_identity(subject_identity_backend(subject))
                try:
                    channels = discord_channels()
                except ValueError:
                    raise EvidenceError(
                        "cutover registration: invalid Discord channel snapshot",
                    ) from None
                moments = trial_moments(trials)
                started = True
                async with stack:
                    stack.push_async_callback(close_private_blank_templates)
                    await templates.sweep(args.source_url)
                    registered = await templates.get(
                        args.source_url, moments[0], blank=template, policy=subject.policy or "",
                        identity=subject.identity, channels=channels,
                        model_id=subject_memory_index(subject).embedder_model,
                        before_build=pacing.before_build,
                    )
                    if survey:
                        await templates.survey_moments(
                            args.source_url, registered, moments, results,
                        )
                        return ()
                    chain = await templates.rewind_moments(
                        args.source_url, registered, moments,
                    )
                    return (registered, *chain)

            try:
                if args.production_watch:
                    return await watch_build(args.production_container, evidence, prebuild)
                return await prebuild()
            except ProductionWatchError:
                if started:
                    try:
                        await templates.discard_published(args.source_url)
                    finally:
                        await templates.sweep(args.source_url, include_owner=True)
                raise
            finally:
                evidence.record("registration.pacing", seconds=pacing.batch_paced_seconds,
                                batch_size=batch_size, batch_pause_seconds=batch_pause)
                if survey and started:
                    _print_survey(results)


def templates_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals templates")
    actions = parser.add_subparsers(dest="action", required=True)
    make = actions.add_parser(
        "build", help="keep the registered root and a rewound template per trial moment",
    )
    make.add_argument("--plan", type=Path, required=True)
    make.add_argument("--reuse-template", metavar="NAME",
                      help="reuse the compatible kept root of an offline plan")
    make.add_argument("--survey", action="store_true",
                      help="report all cut gates on a temporary chain and exit nonzero")
    config_option(make)
    make.add_argument("--identity", type=Path, default=Path("identity.toml"))
    make.add_argument("--policy", type=Path, default=Path("policy.toml"))
    make.add_argument("--evidence-root", type=Path, default=Path(
        os.environ.get("NORA_EVAL_EXCHANGES", str(trusted_path().parent))))
    make.add_argument("--parallel", type=int, default=1,
                      help="accepted for compatibility; moment rewinds are sequential")
    make.add_argument("--pause-seconds", type=float, default=600,
                      help="seconds between builds of new cuts (default: 600)")
    make.add_argument("--batch-size", type=int, default=_DEFAULT_BATCH_SIZE,
                      help=f"registration rows per transaction (default: {_DEFAULT_BATCH_SIZE})")
    make.add_argument(
        "--batch-pause-seconds", type=float, default=DEFAULT_BATCH_PAUSE_SECONDS,
        help=f"pause between registration batches (default: {DEFAULT_BATCH_PAUSE_SECONDS})",
    )
    make.add_argument("--no-production-watch", dest="production_watch", action="store_false",
                      help="disable production log and host IO wait monitoring")
    make.add_argument("--production-container", default="nora",
                      help="production container to watch (default: nora)")
    for action in ("list", "drop"):
        actions.add_parser(action, help=f"{action} kept templates and migrated source copies")
    for sub in actions.choices.values():
        source_option(sub)
    args = parser.parse_args(argv)
    if args.action == "build" and (not math.isfinite(args.pause_seconds) or args.pause_seconds < 0):
        parser.error("--pause-seconds must be finite and non-negative")
    if args.action == "build" and not 1 <= args.batch_size <= _MAX_BATCH_SIZE:
        parser.error(f"--batch-size must be between 1 and {_MAX_BATCH_SIZE}")
    if args.action == "build" and (
        not math.isfinite(args.batch_pause_seconds) or args.batch_pause_seconds < 0
    ):
        parser.error("--batch-pause-seconds must be finite and non-negative")
    if args.action == "build" and args.parallel < 1:
        parser.error("--parallel must be positive")
    if not args.source_url:
        print("refusing: a source URL is required", file=sys.stderr)
        return 2
    try:
        if args.action == "build":
            names = asyncio.run(build(args))
            if args.survey:
                return 2
        elif args.action == "list":
            names = asyncio.run(kept_templates(args.source_url))
        else:
            with eval_host_lock():
                names = asyncio.run(drop_kept(args.source_url))
    except (ValueError, EvidenceError, EvalLockHeldError, OSError) as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 2
    except ExceptionGroup as group:
        # Build failures name their kinds only; their messages may carry private SQL.
        kinds = sorted({type(exc).__name__ for exc in group.exceptions})
        print(f"refusing: template build failed ({', '.join(kinds)})", file=sys.stderr)
        return 2
    kind = "template" if args.action == "build" else "database"
    print(f"{args.action}: {len(names)} kept {kind}(s)")
    for name in names:
        print(name)
    return 0
