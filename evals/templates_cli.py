"""Build, list and drop kept eval templates and reflection replay sandboxes."""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from opentelemetry import trace

from evals.approvals import trusted_path
from evals.backbone import _prefill_capture
from evals.plan import (
    REPO,
    Plan,
    RevocationAuthority,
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
from nora.subject.bridge_stubs import GuildChannels, discord_channels
from nora.subject.eval_evidence import EvidenceError, RunEvidence
from nora.subject.obtain import (
    SubjectSpec,
    read_eval_credentials,
    subject_identity_backend,
    subject_memory_index,
)
from nora.subject.reflection_sandbox import (
    create_disposable_clone,
    drop_disposable_clone,
    require_disposable_clone_name,
)
from nora.subject.sandbox import EvalLockHeldError, close_private_blank_templates, eval_host_lock
from nora.subject.sandbox_registration import (
    RegisteredTemplates,
    drop_kept,
    kept_templates,
    require_file_identity,
)
from nora.subject.sandbox_restore import REVOCATION_AUTHORITY_ENV, require_revocation_authority
from nora.subject.sandbox_trial import MomentSurvey

_State = TypeVar("_State")
_Result = TypeVar("_Result")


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


def _parse_until(value: str | datetime) -> datetime:
    instant = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError("--until must be an ISO 8601 timestamp with an offset")
    return instant.astimezone(UTC)


def _until_arg(value: str) -> datetime:
    try:
        return _parse_until(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _discord_channels() -> GuildChannels | None:
    try:
        return discord_channels()
    except ValueError:
        raise EvidenceError("cutover registration: invalid Discord channel snapshot") from None


def _add_build_options(parser: argparse.ArgumentParser) -> None:
    config_option(parser)
    parser.add_argument("--identity", type=Path, default=Path("identity.toml"))
    parser.add_argument("--policy", type=Path, default=Path("policy.toml"))
    parser.add_argument("--evidence-root", type=Path, default=Path(
        os.environ.get("NORA_EVAL_EXCHANGES", str(trusted_path().parent))))
    parser.add_argument("--pause-seconds", type=float, default=600,
                        help="seconds between builds of new cuts (default: 600)")
    parser.add_argument("--batch-size", type=int, default=_DEFAULT_BATCH_SIZE,
                        help=f"registration rows per transaction (default: {_DEFAULT_BATCH_SIZE})")
    parser.add_argument(
        "--batch-pause-seconds", type=float, default=DEFAULT_BATCH_PAUSE_SECONDS,
        help=f"pause between registration batches (default: {DEFAULT_BATCH_PAUSE_SECONDS})",
    )
    parser.add_argument("--no-production-watch", dest="production_watch", action="store_false",
                        help="disable production log and host IO wait monitoring")
    parser.add_argument("--production-container", default="nora",
                        help="production container to watch (default: nora)")


def _validate_build_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if not math.isfinite(args.pause_seconds) or args.pause_seconds < 0:
        parser.error("--pause-seconds must be finite and non-negative")
    if not 1 <= args.batch_size <= _MAX_BATCH_SIZE:
        parser.error(f"--batch-size must be between 1 and {_MAX_BATCH_SIZE}")
    if not math.isfinite(args.batch_pause_seconds) or args.batch_pause_seconds < 0:
        parser.error("--batch-pause-seconds must be finite and non-negative")


async def _run_template_build(
    args: argparse.Namespace, *, run_id: str, metadata: dict[str, Any],
    source_cut: SourceCut | None, read_cut: Callable[[str], Awaitable[SourceCut]],
    code_sha: str, authority: str,
    prepare: Callable[[], Awaitable[tuple[SubjectSpec, datetime, _State]]],
    after_get: Callable[[RegisteredTemplates, str, _State], Awaitable[_Result]],
    reuse: str | None = None, commits: tuple[str, ...] = (),
    on_finish: Callable[[bool], None] | None = None,
    template: str | None = None,
) -> _Result:
    secrets = read_eval_credentials(args.config) if args.config else ()
    with eval_host_lock() as lock_fd:
        _prefill_capture()
        evidence = RunEvidence(
            run_id=run_id, lock_fd=lock_fd, private_root=args.evidence_root,
            metadata=metadata, secrets=secrets,
        )
        with evidence.capture(trace.get_tracer_provider()):
            resolved_cut = source_cut if source_cut is not None else await read_cut(args.source_url)
            stack = AsyncExitStack()
            batch_size = getattr(args, "batch_size", _DEFAULT_BATCH_SIZE)
            batch_pause = getattr(args, "batch_pause_seconds", DEFAULT_BATCH_PAUSE_SECONDS)
            pacing = CutPacing(
                evidence=evidence, pause_seconds=args.pause_seconds,
                watch_io=args.production_watch, batch_pause_seconds=batch_pause,
            )
            templates = RegisteredTemplates(
                stack, source_cut=resolved_cut.model_dump_json(), code_sha=code_sha, keep=True,
                revocation_authority_url=authority, reuse_template=reuse, reuse_commits=commits,
                registration_batch_size=batch_size,
                before_registration_batch=pacing.before_registration_batch,
            )
            started = False

            async def work() -> _Result:
                nonlocal started
                subject, cut, state = await prepare()
                require_file_identity(subject_identity_backend(subject))
                channels = _discord_channels()
                started = True
                async with stack:
                    stack.push_async_callback(close_private_blank_templates)
                    await templates.sweep(args.source_url)
                    registered = await templates.get(
                        args.source_url, cut, blank=template, policy=subject.policy or "",
                        identity=subject.identity, channels=channels,
                        model_id=subject_memory_index(subject).embedder_model,
                        before_build=pacing.before_build,
                    )
                    return await after_get(templates, registered, state)

            try:
                if args.production_watch:
                    return await watch_build(args.production_container, evidence, work)
                return await work()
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
                if on_finish is not None:
                    on_finish(started)


async def build(
    args: argparse.Namespace, *, root: Path = REPO,
    read_cut: Callable[[str], Awaitable[SourceCut]] = read_source_cut,
    template: str | None = None,
) -> tuple[str, ...]:
    plan = Plan.read(args.plan.read_bytes())
    if not plan.corpora:
        raise ValueError(
            "templates build requires a corpus plan; use reflection-sandbox for a reflection replay"
        )
    reuse = getattr(args, "reuse_template", None)
    survey = getattr(args, "survey", False)
    if survey and not reuse:
        raise ValueError("--survey requires --reuse-template and an offline plan")
    results: list[MomentSurvey] = []
    commits = await asyncio.to_thread(template_commits, root) if reuse else ()
    if clean_head(root) != plan.subject_sha:
        raise ValueError("subject SHA changed")
    authority = plan.verify_revocation_authority(args.revocation_authority_url)
    metadata = plan.model_dump(include={"subject_sha", "revocation_authority"})

    async def prepare() -> tuple[SubjectSpec, datetime, tuple[datetime, ...]]:
        if await read_cut(args.source_url) != plan.source_cut:
            raise ValueError("source cut changed")
        subject, trials = OfflineRun(root=root)._load_trials(plan, args)
        moments = trial_moments(trials)
        return subject, moments[0], moments

    async def after_get(
        templates: RegisteredTemplates, registered: str, moments: tuple[datetime, ...],
    ) -> tuple[str, ...]:
        if survey:
            await templates.survey_moments(args.source_url, registered, moments, results)
            return ()
        chain = await templates.rewind_moments(args.source_url, registered, moments)
        return (registered, *chain)

    return await _run_template_build(
        args, run_id="templates", metadata=metadata, source_cut=plan.source_cut,
        read_cut=read_cut, code_sha=plan.subject_sha, authority=authority,
        prepare=prepare, after_get=after_get, reuse=reuse, commits=commits,
        on_finish=(lambda started: _print_survey(results) if survey and started else None),
        template=template,
    )


async def build_reflection_sandbox(
    args: argparse.Namespace, *, root: Path = REPO,
    read_cut: Callable[[str], Awaitable[SourceCut]] = read_source_cut,
    template: str | None = None,
) -> tuple[str, str]:
    """Build or reuse one registered template at `--until` and keep one disposable clone."""
    code_sha = clean_head(root)
    authority = require_revocation_authority(args.revocation_authority_url)
    cut = _parse_until(args.until)
    metadata = {
        "subject_sha": code_sha,
        "revocation_authority": RevocationAuthority.from_url(authority).model_dump(),
    }

    async def prepare() -> tuple[SubjectSpec, datetime, None]:
        subject = SubjectSpec(
            database_url="", workdir=args.evidence_root, config=args.config,
            identity=args.identity.read_text(encoding="utf-8"),
            policy=args.policy.read_text(encoding="utf-8"),
        )
        return subject, cut, None

    async def after_get(
        _templates: RegisteredTemplates, registered: str, _state: None,
    ) -> tuple[str, str]:
        return registered, await create_disposable_clone(args.source_url, registered)

    return await _run_template_build(
        args, run_id="reflection-sandbox", metadata=metadata, source_cut=None,
        read_cut=read_cut, code_sha=code_sha, authority=authority,
        prepare=prepare, after_get=after_get, template=template,
    )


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
    _add_build_options(make)
    make.add_argument("--parallel", type=int, default=1,
                      help="accepted for compatibility; moment rewinds are sequential")
    for action in ("list", "drop"):
        actions.add_parser(action, help=f"{action} kept templates and migrated source copies")
    for sub in actions.choices.values():
        source_option(sub)
    args = parser.parse_args(argv)
    if args.action == "build":
        _validate_build_options(parser, args)
        if args.parallel < 1:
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


def reflection_sandbox_main(argv: Sequence[str]) -> int:
    """Create or drop a persistent disposable clone for the L1 reflection replay."""
    if argv and argv[0] == "drop":
        parser = argparse.ArgumentParser(prog="python -m evals reflection-sandbox drop")
        parser.add_argument("clone", help="disposable clone database name to drop")
        source_option(parser)
        args = parser.parse_args(argv[1:])
        if not args.source_url:
            print("refusing: a source URL is required", file=sys.stderr)
            return 2
        try:
            require_disposable_clone_name(args.clone, source_url=args.source_url)
            with eval_host_lock():
                asyncio.run(drop_disposable_clone(args.source_url, args.clone))
        except (ValueError, EvidenceError, EvalLockHeldError, OSError) as exc:
            print(f"refusing: {exc}", file=sys.stderr)
            return 2
        print(f"dropped: {args.clone}")
        return 0

    parser = argparse.ArgumentParser(
        prog="python -m evals reflection-sandbox",
        description="build or reuse a registered template and create one disposable clone; "
                    "use `reflection-sandbox drop <clone>` to drop a clone",
    )
    parser.add_argument("--until", type=_until_arg, required=True,
                        help="ISO 8601 timestamp with offset for the template cut")
    _add_build_options(parser)
    source_option(parser)
    parser.add_argument("--revocation-authority-url",
                        default=os.environ.get(REVOCATION_AUTHORITY_ENV),
                        help=f"revocation authority URL (or {REVOCATION_AUTHORITY_ENV})")
    args = parser.parse_args(argv)
    _validate_build_options(parser, args)
    if not args.source_url:
        print("refusing: a source URL is required", file=sys.stderr)
        return 2
    try:
        registered, clone = asyncio.run(build_reflection_sandbox(args))
    except (ValueError, EvidenceError, EvalLockHeldError, OSError) as exc:
        print(f"refusing: {exc}", file=sys.stderr)
        return 2
    except ExceptionGroup as group:
        # Build failures name their kinds only; their messages may carry private SQL.
        kinds = sorted({type(exc).__name__ for exc in group.exceptions})
        print(f"refusing: reflection sandbox failed ({', '.join(kinds)})", file=sys.stderr)
        return 2
    print(f"template: {registered}")
    print(f"clone: {clone}")
    return 0
