"""Run the approved plan and retain its private receipt."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tomllib
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack, ExitStack
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path

import yaml
from aiohttp import web
from opentelemetry import trace

from evals.approvals import ApprovalError, require_approval, trusted_path
from evals.arm import arm_options, arm_overrides, planned_arm, with_model
from evals.backbone import _prefill_capture
from evals.calibrate import calibration_evidence_root
from evals.case import Anchor, Case
from evals.checkpoint import verify_replay_sources
from evals.judge_lock import (
    CALIBRATION_PATH,
    LOCK_PATH,
    JudgeLock,
    LockError,
    load_lock,
    lock_hash,
    require_calibrated_lock,
)
from evals.outcome import ERROR
from evals.parallel_trials import run_case
from evals.plan import (
    CORPORA,
    REPO,
    Plan,
    RestoreCheck,
    SourceCut,
    case_version,
    clean_head,
    config_option,
    discover_corpus_files,
    live_gateway,
    matches_repo_blob,
    read_source_cut,
    source_option,
)
from evals.receipt import PLAYED_NOT_JUDGED, ReceiptDirectory, RecordedTrial
from evals.rubrics import REGISTRY, load_rubrics, rubric_for
from evals.runner import Runner
from evals.runner_sdk import trial_name
from evals.story_stimulus import IN_A_STORY, story_order, verify_stories
from nora.domain.models import PersonRef
from nora.domain.run_budget import RunBudget
from nora.subject.case_identity import case_room_member
from nora.subject.embedder_dependency import EmbedderDependency
from nora.subject.eval_evidence import CredentialRedactor, EvidenceError, RunEvidence
from nora.subject.obtain import SubjectSpec, read_eval_credentials, read_eval_model_config
from nora.subject.sandbox import (
    EvalLockHeldError,
    close_private_blank_templates,
    eval_live_slot,
    source_db_lock,
)
from nora.subject.sandbox_registration import RegisteredTemplates
from nora.subject.sandbox_restore import REVOCATION_AUTHORITY_ENV

Model = Callable[[web.Request], Awaitable[web.StreamResponse]]
Diagnostic = Callable[[RestoreCheck, str, Path], bool]


def latest_cut(trials: Sequence[tuple[str, Case, int]]) -> datetime:
    """The latest trial moment, used to restore the shared template."""
    return trial_moments(trials)[0]


def trial_moments(trials: Sequence[tuple[str, Case, int]]) -> tuple[datetime, ...]:
    return tuple(datetime.fromtimestamp(ms / 1000, UTC) for ms in sorted(
        {case.anchor.before_ms for _, case, _ in trials}, reverse=True,
    ))


async def _unavailable_model(_request: web.Request) -> web.StreamResponse:
    raise web.HTTPServiceUnavailable(text="no offline model supplied")


async def _offline_reflection_stub(request: web.Request) -> web.StreamResponse:
    """End each reflection wake, and in a story each turn, with no model call; refuse others."""
    body = await request.json()
    tools = {tool["function"]["name"] for tool in body.get("tools", ())}
    user_text = "\n".join(
        content if isinstance(content := m.get("content"), str)
        else "".join(b.get("text", "") for b in (content or ()) if isinstance(b, dict))
        for m in body.get("messages", ()) if m.get("role") == "user"
    )
    turn = "message_send" in tools and request.app.get(IN_A_STORY, False)
    if not turn and ("graph_commit" not in tools or "<changes" not in user_text):
        raise web.HTTPServiceUnavailable(text="offline stub admits reflection wakes only")
    model = "offline-reflection-stub"
    base = {"id": "offline-stub", "object": "chat.completion.chunk", "created": 0, "model": model}
    chunks = (
        {**base, "choices": [{"index": 0, "delta": {
            "role": "assistant", "content": "Nothing to write.",
        }, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {**base, "choices": [], "usage": {
            "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
        }},
    )
    payload = (
        "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    ).encode()
    return web.Response(
        body=payload, content_type="text/event-stream", headers={"x-omniroute-model": model},
    )


def _diagnose(
    check: RestoreCheck, source_url: str, run_dir: Path, config: Path, authority: str, lock_fd: int,
) -> bool:
    redactor = CredentialRedactor(read_eval_credentials(config))
    env = os.environ | {"NORA_EVAL_EXCHANGES": str(run_dir), REVOCATION_AUTHORITY_ENV: authority}
    env["NORA_EVAL_RESTORE_LOCK_FD"] = str(lock_fd)
    argv = list(check.argv)
    for index, flag in enumerate(argv[::2]):
        if flag in check.inputs:
            argv[index * 2 + 1] = str(Path(argv[index * 2 + 1]).resolve())
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-m", "scripts.snapshot_block_equivalence",
         "--source", source_url, "--workdir", str(run_dir / "restore"), *argv],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=REPO, check=False,
        pass_fds=(lock_fd,),
    )
    fd = os.open(run_dir / "restore.log", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as log:
        log.write(redactor.redact_bytes(result.stdout))
    return result.returncode == 0


@dataclass(frozen=True)
class _Preflight:
    plan: Plan
    lock: JudgeLock
    subject: SubjectSpec
    trials: list[tuple[str, Case, int]]
    identity_backend: str
    revocation_authority_url: str = field(repr=False)


class OfflineRun:
    """Run approved plans with local model and restore diagnostic collaborators."""

    def __init__(
        self, *, model: Model = _unavailable_model, diagnose: Diagnostic | None = None,
        root: Path = REPO, corpora: Path = CORPORA, rubrics: Path = REGISTRY,
        lock_path: Path = LOCK_PATH, calibration_path: Path = CALIBRATION_PATH,
        approvals_path: Path | None = None, template: str | None = None,
        read_cut: Callable[[str], Awaitable[SourceCut]] = read_source_cut,
    ) -> None:
        self.model = model
        self.diagnose = diagnose
        self.root = root
        self.corpora = corpora
        self.rubrics = rubrics
        self.lock_path = lock_path
        self.calibration_path = calibration_path
        self.approvals_path = approvals_path
        self.template = template
        self.read_cut = read_cut

    async def preflight(self, args: argparse.Namespace) -> _Preflight:
        data = args.plan.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        require_approval("plan", digest, path=self.approvals_path)
        plan = Plan.read(data)
        lock = load_lock(self.lock_path)
        if lock_hash(lock) != plan.lock_hash:
            raise ValueError("judge lock hash changed")
        if clean_head(self.root) != plan.subject_sha:
            raise ValueError("subject SHA changed")
        live = plan.model_gateway is not None
        if planned_arm(args) != plan.arm:
            raise ValueError("the reflection's instruction or model is not the planned one")
        cfg = with_model(read_eval_model_config(args.config, lock.subject_model), plan.arm)
        if live and live_gateway(cfg, lock) != plan.model_gateway:
            raise ValueError("model gateway changed")
        if EmbedderDependency.configured(cfg.memory.index, live=live) != plan.embedder:
            raise ValueError("embedder dependency changed (URL or fingerprint)")
        if not args.source_url:
            raise ValueError("a source URL is required")
        authority = plan.verify_revocation_authority(args.revocation_authority_url)
        if await self.read_cut(args.source_url) != plan.source_cut:
            raise ValueError("source cut changed")
        if plan.restore_check is not None:
            plan.restore_check.verify()
        subject, trials = self._load_trials(plan, args)
        subject = replace(subject, overrides={"llm.model": lock.subject_model})
        if (saved := getattr(args, "saved_database", None)) is not None:
            await verify_replay_sources(args.source_url, saved, (case for _, case, _ in trials))
        verify_stories(case for _, case, _ in trials)
        rubrics = load_rubrics(self.rubrics)
        families = {gate for _, case, _ in trials for row in case.expect if row.judge is not None
                    for gate in rubric_for(rubrics, row.judge).gates}
        calibrated = require_calibrated_lock(
            lock_path=self.lock_path, calibration_path=self.calibration_path,
            evidence_root=calibration_evidence_root().expanduser(),
            approvals_path=self.approvals_path,
            required_families=tuple(sorted(families)))
        if calibrated != lock:
            raise LockError("judge lock changed during preflight")
        trials.sort(key=lambda trial: ("smoke" not in trial[1].tags, story_order(trial[1])))
        return _Preflight(plan, lock, subject, trials, cfg.identity.backend, authority)

    def _load_trials(
        self, plan: Plan, args: argparse.Namespace,
    ) -> tuple[SubjectSpec, list[tuple[str, Case, int]]]:
        identity = args.identity
        policy_path = args.policy
        config = args.config
        member = case_room_member(identity, policy_path)
        trigger = tomllib.loads(config.read_text(encoding="utf-8"))["engagement"]["trigger"]["text"]

        def default_member(anchor: Anchor) -> PersonRef:
            return member(anchor.platform, anchor.conversation_id)

        names = {row.corpus for row in plan.corpora}
        discovered = discover_corpus_files(
            self.corpora, identity_path=identity, default_member=default_member,
            trigger=trigger, names=names)
        if set(discovered) != names or len(names) != len(plan.corpora):
            raise ValueError("plan names missing or duplicate corpora")
        trials: list[tuple[str, Case, int]] = []
        for row in plan.corpora:
            corpus, path, digest = discovered[row.corpus]
            if row.sha256 is not None:
                if digest != row.sha256:
                    raise ValueError(f"corpus {row.corpus!r} changed after plan approval")
            elif not matches_repo_blob(path, self.root, plan.subject_sha, digest):
                raise ValueError(
                    f"corpus {row.corpus!r} does not match approved commit blob"
                )
            if (row.k, row.bind) != (corpus.defaults.k, corpus.defaults.bind):
                raise ValueError("plan corpus defaults changed")
            versions = {case_version(case): case for case in corpus.cases}
            if set(row.cases) - versions.keys() or len(set(row.cases)) != len(row.cases):
                raise ValueError("plan names missing or duplicate case versions")
            trials.extend((row.corpus, versions[key], n) for key in row.cases
                          for n in range(1, row.k + 1))
        subject = SubjectSpec(
            database_url="", workdir=args.evidence_root, config=config,
            identity=identity.read_text(encoding="utf-8"), policy=policy_path.read_text(
                encoding="utf-8"))
        return subject, trials

    async def run(self, args: argparse.Namespace) -> int:
        with eval_live_slot() as lock_fd, ExitStack() as reading:
            return await self._locked_run(args, lock_fd, reading)

    async def _locked_run(
        self, args: argparse.Namespace, lock_fd: int, reading: ExitStack,
    ) -> int:
        if getattr(args, "resave_checkpoints", False):
            raise ValueError("checkpoints are frozen")
        concurrency = getattr(args, "concurrency", 3)
        if concurrency < 1:
            raise ValueError("--concurrency must be positive")
        reuse = getattr(args, "reuse_template", None)
        saved_database = getattr(args, "saved_database", None)
        if saved_database is not None and (
            reuse is not None or getattr(args, "keep_templates", False)
            or getattr(args, "reuse_cut", None) is not None
        ):
            raise ValueError("--saved-database cannot be combined with template options")
        prepared = await self.preflight(args)
        if getattr(args, "offline_stub", False) and prepared.plan.model_gateway is not None:
            raise ValueError("--offline-stub cannot be combined with a --live plan")
        if saved_database is None and any(
            s.from_saved for _, case, _ in prepared.trials for s in case.stimuli
        ):
            raise ValueError("window stimuli require --saved-database")
        # Concurrent runs share the source they read; replacing it waits for every reader.
        reading.enter_context(source_db_lock(args.source_url))
        plan = prepared.plan
        directory = ReceiptDirectory(args.evidence_root)
        subject = prepared.subject
        prepared = replace(prepared, subject=replace(subject, overrides={
            **(subject.overrides or {}), **arm_overrides(
                plan.arm, getattr(args, "reflection_instruction", None),
                root=self.root, directory=directory.path)}))
        stack = AsyncExitStack()
        commits = await asyncio.to_thread(template_commits, self.root) if reuse else ()
        templates = RegisteredTemplates(
            stack, source_cut=plan.source_cut.model_dump_json(), code_sha=plan.subject_sha,
            reuse_template=reuse, reuse_commits=commits,
            keep=getattr(args, "keep_templates", False),
            reuse_moments=reuse is not None,
            revocation_authority_url=prepared.revocation_authority_url)
        directory.record_sweep(await templates.sweep(args.source_url))
        restore_status, stopped = "not_run", None
        records: list[RecordedTrial] = []
        # The runner records the named identity refusal without restoring a database.
        if plan.restore_check is not None and prepared.identity_backend != "managed":
            try:
                restored = (self.diagnose(plan.restore_check, args.source_url, directory.path)
                            if self.diagnose is not None else _diagnose(
                                plan.restore_check, args.source_url, directory.path, args.config,
                                prepared.revocation_authority_url, lock_fd))
            except (OSError, subprocess.SubprocessError):
                restored = False
            restore_status = "pass" if restored else "fail"
            if not restored:
                _, case, number = prepared.trials[0]
                stopped = {"reason": "restore_check_failed", "trial": trial_name(case, number)}
        if stopped is None:
            records, stopped = await self._run_trials(
                prepared, args.source_url, directory.path, stack, templates,
                getattr(args, "computer_scope", None),
                template_cut=_reuse_cut(args, prepared.trials),
                saved_database=saved_database,
                lock_fd=lock_fd, concurrency=concurrency)
        reuse_receipt: dict[str, str | bool] | None = None
        if reuse is not None and templates.reused_template_commit is not None:
            reuse_receipt = {"name": reuse, "commit": templates.reused_template_commit,
                             "reused": True}
            if templates.reused_moment_commit is not None:
                reuse_receipt["moment_commit"] = templates.reused_moment_commit
            if plan.embedder is not None and (host := plan.embedder.upstream_host) is not None:
                reuse_receipt["embedder_host"] = host
        receipt = directory.write(plan, records, restore_check=restore_status, stopped=stopped,
                                  template_reuse=reuse_receipt)
        for row in records:
            if row.result.phases is not None:
                print(f"{row.id}: {row.result.unmeasured or row.result.verdict}; seconds "
                      + ", ".join(f"{name} {s:.1f}" for name, s in row.result.phases.items()))
        print(f"receipt: {directory.path / 'receipt.json'}")
        # What no expectation asks about has no bound to miss.
        played = {row.corpus for row in records if row.result.unmeasured == PLAYED_NOT_JUDGED}
        return int(stopped is not None
                   or any(row.result.verdict == ERROR for row in records)
                   or any(row["stopped"] for row in receipt["cases"])
                   or any(row["bound"] is False or (row["bound"] is None
                                                    and row["corpus"] not in played)
                          for row in receipt["corpora"]))

    async def _run_trials(
        self, prepared: _Preflight, source_url: str, directory: Path,
        stack: AsyncExitStack, templates: RegisteredTemplates,
        computer_scope: str | None = None, *, template_cut: datetime | None = None,
        saved_database: str | None = None, lock_fd: int, concurrency: int,
    ) -> tuple[list[RecordedTrial], dict[str, str] | None]:
        plan, lock = prepared.plan, prepared.lock
        budget = RunBudget(max_requests=plan.budget.max_requests,
                           max_output_tokens=plan.budget.max_output_tokens)
        spec = prepared.subject
        smoke = [trial for trial in prepared.trials if "smoke" in trial[1].tags]
        rest = [trial for trial in prepared.trials if "smoke" not in trial[1].tags]
        secrets = read_eval_credentials(spec.config) if spec.config else ()
        gateway = plan.model_gateway.boundary() if plan.model_gateway else None
        _prefill_capture()
        evidence = RunEvidence(
            run_id=directory.name, lock_fd=lock_fd, private_root=directory,
            metadata=plan.model_dump(include={"subject_sha", "revocation_authority"}),
            secrets=secrets,
        )
        records: list[RecordedTrial] = []
        try:
            with evidence.capture(trace.get_tracer_provider()):
                async with stack:
                    stack.callback(lambda: evidence.record(
                        "run_budget_final", **budget.as_metadata()))
                    stack.push_async_callback(close_private_blank_templates)
                    runner = Runner(
                        source_url=source_url, subject=spec, model=self.model,
                        template_cut=template_cut or latest_cut(prepared.trials),
                        moments=trial_moments(prepared.trials)
                        + ((template_cut,) if template_cut else ()),
                        judge_model=lock.judge_alias, budget=budget, rubrics=self.rubrics,
                        template=self.template, served_judge_model=lock.served_model,
                        model_gateway=gateway,
                        embedder=plan.embedder, computer_scope=computer_scope,
                        registered_templates=templates,
                        revocation_authority_url=prepared.revocation_authority_url,
                        saved_database=saved_database, build_sha=plan.subject_sha,
                        write_checkpoints=False, concurrency=concurrency,
                    )
                    if saved_database is None and prepared.identity_backend != "managed":
                        await runner.prepare_moments(prepared.trials[0][1])
                    records, stopped = await _execute(runner, smoke, rest)
        except EvidenceError as exc:
            # Capture retains its model-error terminal; affected trials keep their ERROR.
            if str(exc) != "model_error" or not any(
                    row.result.verdict == ERROR for row in records):
                raise
        return records, stopped


async def _execute(
    runner: Runner, smoke: list[tuple[str, Case, int]], rest: list[tuple[str, Case, int]],
) -> tuple[list[RecordedTrial], dict[str, str] | None]:
    async def record(batch: list[tuple[str, Case, int]]) -> list[RecordedTrial]:
        recorded: list[RecordedTrial] = []
        # A case's trials are consecutive; each case is one judge scope.
        for (corpus, version), group in groupby(
                batch, key=lambda trial: (trial[0], case_version(trial[1]))):
            trials = list(group)
            runner.judge_scope(f"{corpus}/{version}")
            results = await run_case(runner, trials[0][1], [n for _, _, n in trials])
            recorded += [RecordedTrial(trial_name(case, n), corpus, case, result)
                         for (_, case, n), result in zip(trials, results, strict=True)]
        return recorded

    # Smoke cases run first so their results arrive first; none stops the run. The
    # plan's request and token caps bound spend, and every ERROR keeps its reason.
    # An unavailable judge stops only its own case; the receipt records it.
    return await record(smoke) + await record(rest), None


def _reuse_cut(
    args: argparse.Namespace, trials: Sequence[tuple[str, Case, int]],
) -> datetime | None:
    """The kept root's cut when a smaller plan reuses a chain built for a larger one."""
    raw = getattr(args, "reuse_cut", None)
    if raw is None:
        return None
    if getattr(args, "reuse_template", None) is None:
        raise ValueError("--reuse-cut needs --reuse-template")
    cut = datetime.fromisoformat(raw)
    if cut.tzinfo is None or cut < latest_cut(trials):
        raise ValueError("--reuse-cut must be timezone-aware and at or after every trial moment")
    return cut


def template_commits(root: Path) -> tuple[str, ...]:
    # Legacy kept names are hashes of the full key. Try commits available locally
    # against the exact approved inputs so reuse needs no new template metadata.
    try:
        output = subprocess.check_output(  # noqa: S603
            ["git", "-C", str(root), "rev-list", "--all", "HEAD"],  # noqa: S607
            stderr=subprocess.DEVNULL, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("reuse-template: checkout history unavailable") from None
    return tuple(output.splitlines())



def run_main(argv: Sequence[str], *, offline: OfflineRun | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals run")
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--computer-scope", help="the ready scope returned by computer-scope up")
    parser.add_argument("--keep-templates", action="store_true",
                        help="keep registered templates for a later run; "
                             "`python -m evals templates drop` removes them")
    parser.add_argument("--reuse-template", metavar="NAME",
                        help="reuse a compatible kept template for an offline stubbed run")
    parser.add_argument("--reuse-cut", metavar="ISO",
                        help="the kept root's cut, for a plan that covers part of its chain")
    parser.add_argument("--saved-database", metavar="NAME",
                        help="clone each trial from this saved registered database")
    parser.add_argument("--concurrency", type=int, default=3,
                        help="maximum simultaneous trials of one case (default 3)")
    parser.add_argument("--resave-checkpoints", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--corpora", type=Path, default=CORPORA,
                        help="corpus directory (default: evals/corpora)")
    arm_options(parser)
    parser.add_argument("--offline-stub", action="store_true",
                        help="answer reflection wakes, and in a story her turns, with a local "
                             "no-op stub (no model calls)")
    source_option(parser)
    config_option(parser)
    parser.add_argument("--identity", type=Path, default=Path("identity.toml"))
    parser.add_argument("--policy", type=Path, default=Path("policy.toml"))
    parser.add_argument("--evidence-root", type=Path, default=Path(
        os.environ.get("NORA_EVAL_EXCHANGES", str(trusted_path().parent))))
    args = parser.parse_args(argv)
    try:
        runner = offline or OfflineRun(
            model=_offline_reflection_stub if args.offline_stub else _unavailable_model,
            corpora=args.corpora,
        )
        return asyncio.run(runner.run(args))
    except (OSError, KeyError, yaml.YAMLError):
        message = "required run inputs are malformed or unavailable"
    except (ValueError, ApprovalError, LockError, EvidenceError, EvalLockHeldError) as exc:
        message = str(exc)
    print(f"refusing to run: {message}", file=sys.stderr)
    return 2
