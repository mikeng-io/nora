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
from evals.runner_cli import OfflineRun, latest_cut
from evals.template_watchdog import CutPacing, ProductionWatchError, watch_build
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


async def build(
    args: argparse.Namespace, *, root: Path = REPO,
    read_cut: Callable[[str], Awaitable[SourceCut]] = read_source_cut,
    template: str | None = None,
) -> tuple[str, ...]:
    plan = Plan.read(args.plan.read_bytes())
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
            templates = RegisteredTemplates(
                stack, source_cut=plan.source_cut.model_dump_json(),
                code_sha=plan.subject_sha, keep=True, revocation_authority_url=authority)
            pacing = CutPacing(evidence=evidence, pause_seconds=args.pause_seconds,
                               watch_io=args.production_watch)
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
                cut = latest_cut(trials)
                started = True
                async with stack:
                    stack.push_async_callback(close_private_blank_templates)
                    await templates.sweep(args.source_url)
                    return await templates.prebuild(
                        args.source_url, (cut,), blank=template, policy=subject.policy or "",
                        identity=subject.identity, channels=channels, parallel=args.parallel,
                        model_id=subject_memory_index(subject).embedder_model,
                        before_build=pacing.before_build,
                    )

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


def templates_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals templates")
    actions = parser.add_subparsers(dest="action", required=True)
    make = actions.add_parser("build", help="keep one registered template at the latest trial cut")
    make.add_argument("--plan", type=Path, required=True)
    config_option(make)
    make.add_argument("--identity", type=Path, default=Path("identity.toml"))
    make.add_argument("--policy", type=Path, default=Path("policy.toml"))
    make.add_argument("--evidence-root", type=Path, default=Path(
        os.environ.get("NORA_EVAL_EXCHANGES", str(trusted_path().parent))))
    make.add_argument("--parallel", type=int, default=1,
                      help="registrations at once; restores stay one at a time")
    make.add_argument("--pause-seconds", type=float, default=600,
                      help="seconds between builds of new cuts (default: 600)")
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
    if not args.source_url:
        print("refusing: a source URL is required", file=sys.stderr)
        return 2
    try:
        if args.action == "build":
            names = asyncio.run(build(args))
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
