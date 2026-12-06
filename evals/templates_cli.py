"""Build, list and drop the registered templates a keeping run reuses."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from datetime import UTC, datetime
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
from evals.runner_cli import OfflineRun
from nora.subject.bridge_stubs import discord_channels
from nora.subject.eval_evidence import EvidenceError, RunEvidence
from nora.subject.obtain import read_eval_credentials, subject_identity_backend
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
    if await read_cut(args.source_url) != plan.source_cut:
        raise ValueError("source cut changed")
    subject, trials = OfflineRun(root=root)._load_trials(plan, args)
    require_file_identity(subject_identity_backend(subject))
    try:
        channels = discord_channels()
    except ValueError:
        raise EvidenceError("cutover registration: invalid Discord channel snapshot") from None
    cuts = {datetime.fromtimestamp(case.anchor.before_ms / 1000, UTC) for _, case, _ in trials}
    secrets = read_eval_credentials(args.config) if args.config else ()
    with eval_host_lock() as lock_fd:
        _prefill_capture()
        metadata = plan.model_dump(include={"subject_sha", "revocation_authority"})
        evidence = RunEvidence(run_id="templates", lock_fd=lock_fd,
                               private_root=args.evidence_root, metadata=metadata,
                               secrets=secrets)
        with evidence.capture(trace.get_tracer_provider()):
            async with AsyncExitStack() as stack:
                stack.push_async_callback(close_private_blank_templates)
                templates = RegisteredTemplates(
                    stack, source_cut=plan.source_cut.model_dump_json(),
                    code_sha=plan.subject_sha, keep=True, revocation_authority_url=authority)
                await templates.sweep(args.source_url)
                return await templates.prebuild(
                    args.source_url, cuts, blank=template, policy=subject.policy or "",
                    identity=subject.identity, channels=channels, parallel=args.parallel)


def templates_main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals templates")
    actions = parser.add_subparsers(dest="action", required=True)
    make = actions.add_parser("build", help="keep a registered template for every cut in a plan")
    make.add_argument("--plan", type=Path, required=True)
    config_option(make)
    make.add_argument("--identity", type=Path, default=Path("identity.toml"))
    make.add_argument("--policy", type=Path, default=Path("policy.toml"))
    make.add_argument("--evidence-root", type=Path, default=Path(
        os.environ.get("NORA_EVAL_EXCHANGES", str(trusted_path().parent))))
    make.add_argument("--parallel", type=int, default=1,
                      help="registrations at once; restores stay one at a time")
    for action in ("list", "drop"):
        actions.add_parser(action, help=f"{action} kept registered templates for the source")
    for sub in actions.choices.values():
        source_option(sub)
    args = parser.parse_args(argv)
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
    print(f"{args.action}: {len(names)} kept template(s)")
    for name in names:
        print(name)
    return 0
