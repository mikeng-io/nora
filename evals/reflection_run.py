"""`python -m evals run reflection PLAN --stage NAME`: one stage of the L1 reflection replay.

Every refusal (approval, cut, key, room, clone, gate) comes before the first model call. The
live composition reuses the eval run's pieces; its stage logic is `evals.reflection_replay`."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from opentelemetry import trace
from sqlalchemy.engine import make_url

from evals.approvals import ApprovalError
from evals.judge_lock import LockError, load_lock, lock_hash
from evals.plan import Plan, SourceCut, config_option, live_gateway, read_source_cut, source_option
from evals.reflection_replay import (
    RECEIPT,
    STAGES,
    GateRefusedError,
    PrivateRun,
    ReflectionWorld,
    ResumeRefusedError,
    run_stage,
    verified_plan,
)
from nora.app.cli import CliError, _config
from nora.app.composition_wake_history import replay_dependencies
from nora.subject.embedder_dependency import EmbedderDependency
from nora.subject.environment import IsolatedServices
from nora.subject.eval_evidence import EvidenceError, RunEvidence
from nora.subject.obtain import read_eval_credentials, read_eval_model_config
from nora.subject.reflection_sandbox import embed_new_rows, sandbox_engine
from nora.subject.sandbox import EvalLockHeldError, eval_host_lock

World = Callable[
    [Plan, argparse.Namespace, PrivateRun], AbstractAsyncContextManager[ReflectionWorld]]


@asynccontextmanager
async def live_world(
    plan: Plan, args: argparse.Namespace, run: PrivateRun,
) -> AsyncGenerator[ReflectionWorld]:
    """The replay on the clone: the declared gateway and embedder only, the eval lock held."""
    lock = load_lock()
    cfg = read_eval_model_config(args.config, lock.subject_model)
    if lock_hash(lock) != plan.lock_hash:
        raise ValueError("judge lock hash changed")
    if plan.model_gateway is None or live_gateway(cfg, lock) != plan.model_gateway:
        raise ValueError("model gateway changed")
    if EmbedderDependency.configured(cfg.memory.index, live=True) != plan.embedder:
        raise ValueError("embedder dependency changed (URL or fingerprint)")
    index = cfg.memory.index
    with eval_host_lock() as lock_fd:
        evidence = RunEvidence(
            run_id="reflection", lock_fd=lock_fd, private_root=run.path / "evidence",
            metadata=plan.model_dump(include={"subject_sha"}),
            secrets=read_eval_credentials(args.config))
        environment = IsolatedServices(
            database_url=args.clone_url, applications={}, promote_denials=True,
            model_gateway=plan.model_gateway.boundary(), embedder=plan.embedder)
        with evidence.capture(trace.get_tracer_provider()):
            async with environment:
                subject = environment.bind_config(_config(argparse.Namespace(config=args.config)))
                engine = sandbox_engine(args.clone_url)
                try:
                    async with replay_dependencies(subject, inspect=False) as (store, wake, batch):
                        assert wake is not None
                        yield ReflectionWorld(
                            engine=engine, source_database=make_url(args.source_url).database or "",
                            store=store, wake=wake, batch_max=batch, room=args.room,
                            evidence=evidence, check=environment.check,
                            embed=lambda after_outage: embed_new_rows(
                                engine, index.embedder_url, index.embedder_model,
                                after_outage=after_outage))
                finally:
                    await engine.dispose()


def run_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals run reflection")
    parser.add_argument("plan", type=Path)
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument("--room", required=True, help="the room key the plan bound by digest")
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--clone-url", required=True, help="the disposable sandbox database")
    parser.add_argument("--evidence-root", type=Path, required=True,
                        help="the private run directory; every stage of one run shares it")
    source_option(parser)
    config_option(parser)
    return parser


async def reflect(
    args: argparse.Namespace, world: World = live_world, *,
    read_cut: Callable[[str], Awaitable[SourceCut]] = read_source_cut,
    approvals_path: Path | None = None,
) -> int:
    plan = await verified_plan(
        args.plan.read_bytes(), source_url=args.source_url, key=args.key, read_cut=read_cut,
        approvals_path=approvals_path)
    assert plan.reflection is not None
    if hashlib.sha256(args.room.encode()).hexdigest() != plan.reflection.room_digest:
        raise ValueError("the room is not the one the plan bound")
    run = PrivateRun(args.evidence_root)
    async with world(plan, args, run) as built:
        report = await run_stage(plan, args.stage, world=built, run=run)
    print(json.dumps(asdict(report), sort_keys=True))
    print(f"receipt: {run.path / RECEIPT}")
    return int(report.verdict != "complete")


def run_reflection_main(argv: Sequence[str], *, world: World = live_world) -> int:
    args = run_parser().parse_args(argv)
    try:
        return asyncio.run(reflect(args, world))
    except (OSError, KeyError):
        message = "required run inputs are malformed or unavailable"
    except (ValueError, ApprovalError, LockError, EvidenceError, EvalLockHeldError,
            GateRefusedError, ResumeRefusedError, CliError) as exc:
        message = str(exc)
    print(f"refusing to run: {message}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(run_reflection_main(sys.argv[1:]))

