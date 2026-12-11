"""Canonical run plans and the zero-dispatch plan command."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.engine import make_url

from evals.approvals import ApprovalError, require_approval
from evals.case import Anchor, Bind, Case, Corpus, load_corpus, load_suites, select_cases
from evals.judge_lock import JudgeLock, LockError, file_digest, load_lock, lock_hash
from nora.app.composition_media import _describe_models
from nora.domain.models import PersonRef
from nora.subject.embedder_dependency import EmbedderDependency
from nora.subject.eval_evidence import EvidenceError
from nora.subject.model_gateway import ModelGateway
from nora.subject.obtain import read_eval_model_config
from nora.subject.sandbox_restore import REVOCATION_AUTHORITY_ENV, require_revocation_authority
from nora.subject.source_cut import source_snapshot

CORPORA = Path(__file__).with_name("corpora")
REPO = CORPORA.parent.parent
_FILE_FLAGS = {"--prefill", "--services"}
_DIAGNOSTIC_FLAGS = _FILE_FLAGS | {"--at", "--message-id", "--set"}

#: The selector that plans a reflection replay, and the attempts per wake assumed until measured.
REFLECTION = "reflection"
REPLAY_ATTEMPTS_PER_WAKE = 10

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Positive = Annotated[int, Field(gt=0)]
Nonnegative = Annotated[int, Field(ge=0)]
_INSTANT = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$"


class _PlanRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SourceCut(_PlanRecord):
    source: Annotated[str, Field(pattern=r"^[\w.-]+$")]
    alembic_head: Annotated[str, Field(min_length=1)]
    watermark_ms: Nonnegative


class RevocationAuthority(_PlanRecord):
    driver: str
    host: str
    port: int
    database: str

    @classmethod
    def from_url(cls, url: str) -> RevocationAuthority:
        address = make_url(url)
        assert address.host and address.port is not None and address.database
        return cls(driver=address.drivername, host=address.host,
                   port=address.port, database=address.database)


class Budget(_PlanRecord):
    estimated_requests: Nonnegative
    max_requests: Positive
    max_output_tokens: Positive


class PlannedGateway(_PlanRecord):
    upstream: str
    models: Annotated[list[str], Field(min_length=1)]

    @model_validator(mode="after")
    def _validate_gateway(self) -> PlannedGateway:
        self.boundary()
        if self.models != sorted(set(self.models)):
            raise ValueError("model gateway identities must be unique and sorted")
        return self

    def boundary(self) -> ModelGateway:
        try:
            return ModelGateway(self.upstream, frozenset(self.models))
        except ValueError:
            raise ValueError("invalid model gateway upstream or identities") from None


class PlannedCorpus(_PlanRecord):
    corpus: Annotated[str, Field(min_length=1)]
    k: Positive
    bind: Bind
    cases: Annotated[list[str], Field(min_length=1)]


class ReflectionSlice(_PlanRecord):
    """One room's slice for the reflection replay; the room is bound by digest, never named."""

    unit: Annotated[str, Field(min_length=1)]
    room_digest: Digest
    since: Annotated[str, Field(pattern=_INSTANT)]
    until: Annotated[str, Field(pattern=_INSTANT)]
    spike_until: Annotated[str, Field(pattern=_INSTANT)]
    stage_until: Annotated[str, Field(pattern=_INSTANT)]
    wakes: Positive
    key_digest: Digest

    @model_validator(mode="after")
    def _ordered(self) -> ReflectionSlice:
        bounds = [datetime.fromisoformat(value) for value in (
            self.since, self.spike_until, self.stage_until, self.until)]
        if bounds != sorted(set(bounds)):
            raise ValueError("a slice runs spike, stage and rest in order, each ending later")
        return self

    def stage_end(self, stage: str) -> datetime:
        """The instant a named stage replays up to; the rest ends with the slice."""
        end = {"spike": self.spike_until, "stage": self.stage_until, "rest": self.until}[stage]
        return datetime.fromisoformat(end)


class RestoreCheck(_PlanRecord):
    argv: list[str]
    inputs: dict[str, Digest]

    def verify(self) -> None:
        try:
            if restore_inputs(self.argv) == self.inputs:
                return
        except OSError:
            pass
        raise ValueError("restore check inputs changed or are unreadable")


class SubjectPins(_PlanRecord):
    model_config = ConfigDict(frozen=True)

    participation: bool

    def overrides(self) -> dict[str, bool]:
        return {f"{name}.enabled": value for name, value in self}


SUBJECT_PINS = SubjectPins(participation=False)


class Plan(_PlanRecord):
    schema_version: Literal[2]
    subject_sha: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
    subject_pins: SubjectPins
    lock_hash: Digest
    source_cut: SourceCut
    budget: Budget
    model_gateway: PlannedGateway | None
    corpora: list[PlannedCorpus]
    restore_check: RestoreCheck | None
    embedder: EmbedderDependency | None = None
    revocation_authority: RevocationAuthority | None = None
    reflection: ReflectionSlice | None = None

    @model_validator(mode="after")
    def _one_subject(self) -> Plan:
        if bool(self.corpora) == (self.reflection is not None):
            raise ValueError("a plan names corpora or one reflection slice, not both or neither")
        return self

    def canonical(self) -> bytes:
        omitted = {name for name in ("embedder", "revocation_authority", "reflection")
                   if getattr(self, name) is None}
        return canonical_bytes(self.model_dump(exclude=omitted))

    def verify_revocation_authority(self, url: str | None) -> str:
        authority = require_revocation_authority(url)
        if self.revocation_authority is None:
            raise EvidenceError("plan has no revocation authority; create a new plan")
        if RevocationAuthority.from_url(authority) != self.revocation_authority:
            raise EvidenceError("revocation authority changed")
        return authority

    @classmethod
    def read(cls, data: bytes) -> Plan:
        try:
            plan = cls.model_validate_json(data)
            if data == plan.canonical():
                return plan
        except ValueError:
            pass
        raise ValueError("run plan is malformed or noncanonical")


def canonical_bytes(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                       allow_nan=False) + "\n").encode("utf-8")


def live_model_names(cfg: Any, lock: JudgeLock) -> tuple[str, list[str]]:
    """The single upstream and request names from the compose-time call-site census."""
    for modality in ("image", "audio", "video"):
        describer = cfg.media.describer_for(modality)
        if describer is not None and describer.enabled and describer.provider != "omniroute":
            raise ValueError("live plan cannot use a direct-provider media lane")

    tier = cfg.llm.model
    dream = cfg.dreamer_model()
    tag = cfg.endpoint("tag", tier)
    routes = [
        ("participation", tier),
        ("proactive", tier),
        ("summons", tier),
        ("summons", tag[2]),  # public_summons uses the composed tag model
        ("browse", cfg.computer.browse.model),
        ("vision", cfg.media.vision_model),
        ("speech_format", cfg.speech.tts.format.model or tier),
        ("reaction", cfg.reaction.model or tier),
        ("standing", cfg.standing.model or tier),
        ("lesson_check", cfg.judge.model),
        ("dreamer", dream),
        ("subagent", tier),
        ("subagent", dream),
    ]
    if cfg.media.comprehension_text_model:
        routes.append(("vision", cfg.media.comprehension_text_model))
    endpoints = [tag, cfg.endpoint("eval_judge", lock.judge_alias),
                 *(cfg.endpoint(purpose, model) for purpose, model in routes)]
    upstreams = {url for url, _, _ in endpoints}
    if len(upstreams) != 1:
        raise ValueError("live plan requires one model gateway upstream")
    # ponytail: a dispatch naming an unlisted model is refused and the trial is ERROR.
    models = {model for _, _, model in endpoints} | set(_describe_models(cfg).values())
    return upstreams.pop(), sorted(models)


def live_gateway(cfg: Any, lock: JudgeLock) -> PlannedGateway:
    upstream, models = live_model_names(cfg, lock)
    return PlannedGateway(upstream=upstream, models=models)


def clean_head(root: Path) -> str:
    try:
        status = subprocess.check_output(  # noqa: S603
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"],  # noqa: S607
            stderr=subprocess.DEVNULL)
        if status:
            raise ValueError("checkout is dirty")
        return subprocess.check_output(  # noqa: S603
            ["git", "-C", str(root), "rev-parse", "HEAD"],  # noqa: S607
            stderr=subprocess.DEVNULL,
        ).decode().strip()
    except (OSError, subprocess.CalledProcessError):
        raise ValueError("checkout revision is unavailable") from None


async def read_source_cut(source_url: str) -> SourceCut:
    """Read the database name, sole Alembic revision and latest visible message time."""
    try:
        async with asyncio.timeout(10):
            return SourceCut.model_validate(await source_snapshot(source_url))
    except Exception:  # noqa: BLE001 -- redact connection details, fail closed
        raise ValueError("source cut unavailable") from None


def restore_inputs(argv: Sequence[str]) -> dict[str, str]:
    if len(argv) % 2:
        raise ValueError("restore check requires flag/value pairs")
    inputs: dict[str, str] = {}
    for flag, value in zip(argv[::2], argv[1::2], strict=True):
        if flag not in _DIAGNOSTIC_FLAGS or value.startswith("--"):
            raise ValueError("invalid restore check argument")
        if flag in _FILE_FLAGS:
            if flag in inputs:
                raise ValueError("duplicate restore check file flag")
            inputs[flag] = file_digest(Path(value))
    return inputs


def discover_corpora(
    directory: Path, *, identity_path: Path | None = None, trigger: str = "nora",
    default_member: Callable[[Anchor], PersonRef] | None = None,
    names: set[str] | None = None,
) -> list[Corpus]:
    corpora: dict[str, Corpus] = {}
    for path in sorted(directory.glob("*.yaml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        version = document.get("schema_version") if isinstance(document, dict) else None
        if type(version) is not int or version != 1:
            continue
        if names is not None and document.get("corpus") not in names:
            continue
        corpus = load_corpus(path, trigger=trigger, identity_path=identity_path,
                             default_member=default_member, resolve_identity=names is not None)
        if corpus.corpus in corpora:
            raise ValueError("duplicate v1 corpus name")
        corpora[corpus.corpus] = corpus
    if not corpora:
        raise ValueError("no v1 corpus found")
    return list(corpora.values())


def case_version(case: Case) -> str:
    return f"{case.id}@{case.version}"


def _selection(
    selector: str, corpora: list[Corpus], exclude: Sequence[str] = (),
) -> tuple[list[PlannedCorpus], int]:
    suites = load_suites()
    selected = {id(case) for case, _ in select_cases(selector, corpora, suites=suites)}
    for name in exclude:
        dropped = {id(case) for case, _ in select_cases(name, corpora, suites=suites)}
        if not dropped & selected:
            raise ValueError(f"--exclude {name} matches no selected case")
        selected -= dropped
    if not selected:
        raise ValueError("exclusions remove every selected case" if exclude
                         else "selector matches no v1 cases")
    planned, estimate = [], 0
    for corpus in sorted(corpora, key=lambda item: item.corpus):
        cases = [case for case in corpus.cases if id(case) in selected]
        if cases:
            k = corpus.defaults.k
            planned.append(PlannedCorpus(corpus=corpus.corpus, k=k, bind=corpus.defaults.bind,
                                         cases=sorted(map(case_version, cases))))
            estimate += k * sum(sum(stimulus.message is not None or stimulus.advance is not None
                                    for stimulus in case.stimuli)
                                + sum(row.judge is not None for row in case.expect)
                                for case in cases)
    return planned, estimate


def reflection_slice(
    args: argparse.Namespace, approvals_path: Path | None = None,
) -> ReflectionSlice | None:
    """The slice a `reflection` selector plans; refuses these flags on any other selector."""
    flags = (args.unit, args.room, args.since, args.until, args.spike_until, args.stage_until,
             args.key, args.wakes)
    if args.selector != REFLECTION:
        if any(flag is not None for flag in flags):
            raise ValueError(f"reflection flags need the `{REFLECTION}` selector")
        return None
    if any(flag is None for flag in flags) or args.exclude:
        raise ValueError("reflection needs --unit --room --since --until --spike-until "
                         "--stage-until --key --wakes only")
    if args.max_requests is None:
        raise ValueError("reflection requires an explicit --max-requests")
    key_digest = file_digest(Path(args.key))
    require_approval("reflection-key", key_digest, path=approvals_path)
    return ReflectionSlice(
        unit=args.unit, room_digest=hashlib.sha256(args.room.encode()).hexdigest(),
        since=args.since, until=args.until, spike_until=args.spike_until,
        stage_until=args.stage_until, wakes=args.wakes,
        key_digest=key_digest)


def source_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source-url", default=os.environ.get("NORA_EVAL_SOURCE_URL"),
                        help="source database URL (or NORA_EVAL_SOURCE_URL)")
    parser.set_defaults(revocation_authority_url=os.environ.get(REVOCATION_AUTHORITY_ENV))


def config_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=Path("config.example.toml"))


def plan_main(
    argv: Sequence[str], *, root: Path = REPO, corpora: Path = CORPORA,
    lock_path: Path | None = None,
    read_cut: Callable[[str], Awaitable[SourceCut]] = read_source_cut,
    approvals_path: Path | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals plan")
    parser.add_argument("selector")
    parser.add_argument(
        "--exclude", action="append", default=[], metavar="SELECTOR",
        help="drop the cases another selector names; repeatable")
    parser.add_argument("--out", type=Path, required=True)
    source_option(parser)
    config_option(parser)
    parser.add_argument("--live", action="store_true", help="plan the configured model gateway")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--max-output-tokens", type=int, default=40_000)
    parser.add_argument("--restore-check", nargs=argparse.REMAINDER, metavar="ARG")
    reflection = parser.add_argument_group("reflection", f"for the `{REFLECTION}` selector only")
    for flag in ("--unit", "--room", "--since", "--until", "--spike-until", "--stage-until",
                 "--key"):
        reflection.add_argument(flag)
    reflection.add_argument("--wakes", type=int)
    args = parser.parse_args(argv)
    try:
        if args.live and args.max_requests is None:
            raise ValueError("--live requires an explicit --max-requests")
        sha = clean_head(root)
        slice_ = reflection_slice(args, approvals_path)
        planned, estimate = (
            ([], args.wakes * REPLAY_ATTEMPTS_PER_WAKE) if slice_ is not None
            else _selection(args.selector, discover_corpora(corpora), args.exclude))
        lock = load_lock(lock_path) if lock_path is not None else load_lock()
        cfg = read_eval_model_config(args.config, lock.subject_model)
        gateway = live_gateway(cfg, lock) if args.live else None
        embedder = EmbedderDependency.configured(cfg.memory.index, live=args.live)
        if embedder is not None and embedder.upstream is not None:
            try:
                embedder.resolve()
            except OSError:
                raise ValueError(
                    "the embedder upstream does not resolve on this host; generate the "
                    "subject config with --embedder-url") from None
        if not args.source_url:
            raise ValueError("a source URL is required")
        authority = require_revocation_authority(args.revocation_authority_url)
        cut = asyncio.run(read_cut(args.source_url))
        restore = (RestoreCheck(argv=args.restore_check, inputs=restore_inputs(args.restore_check))
                   if args.restore_check is not None else None)
        plan = Plan(
            schema_version=2, subject_sha=sha, subject_pins=SUBJECT_PINS,
            lock_hash=lock_hash(lock), source_cut=cut,
            revocation_authority=RevocationAuthority.from_url(authority),
            budget=Budget(estimated_requests=estimate,
                          max_requests=max(1, estimate) if args.max_requests is None
                          else args.max_requests, max_output_tokens=args.max_output_tokens),
            model_gateway=gateway, corpora=planned, restore_check=restore, embedder=embedder,
            reflection=slice_)
        data = plan.canonical()
        args.out.write_bytes(data)
    except (OSError, ValidationError, yaml.YAMLError):
        print("refusing to plan: invalid plan input or unavailable file", file=sys.stderr)
        return 2
    except (ValueError, LockError, EvidenceError, ApprovalError) as exc:
        print(f"refusing to plan: {exc}", file=sys.stderr)
        return 2
    print(data.decode(), end="")
    print(f"planning estimate: {estimate} requests; sha256: {hashlib.sha256(data).hexdigest()}")
    return 0
