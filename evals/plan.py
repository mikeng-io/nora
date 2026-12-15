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
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from evals import pseudonyms, situation
from evals.approvals import ApprovalError
from evals.case import Anchor, Bind, Case, Corpus, load_corpus, load_suites, select_cases
from evals.judge_lock import JudgeLock, LockError, file_digest, load_lock, lock_hash
from nora.app.composition_media import _describe_models
from nora.domain.models import PersonRef
from nora.subject.embedder_dependency import EmbedderDependency
from nora.subject.eval_evidence import EvidenceError
from nora.subject.model_gateway import ModelGateway
from nora.subject.obtain import read_eval_model_config
from nora.subject.sandbox import _sibling
from nora.subject.sandbox_restore import REVOCATION_AUTHORITY_ENV, require_revocation_authority
from nora.subject.source_cut import source_snapshot
from nora.subject.window_run import first_chat_wake

CORPORA = Path(__file__).with_name("corpora")
REPO = CORPORA.parent.parent
_FILE_FLAGS = {"--prefill", "--services"}
_DIAGNOSTIC_FLAGS = _FILE_FLAGS | {"--at", "--message-id", "--set"}

Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Positive = Annotated[int, Field(gt=0)]
Nonnegative = Annotated[int, Field(ge=0)]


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
    sha256: Digest | None = None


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

    @model_validator(mode="after")
    def _one_subject(self) -> Plan:
        if not self.corpora:
            raise ValueError("a plan names at least one corpus")
        return self

    def canonical(self) -> bytes:
        omitted = {name for name in ("embedder", "revocation_authority")
                   if getattr(self, name) is None}
        payload = self.model_dump(exclude=omitted)
        for entry in payload["corpora"]:
            if entry["sha256"] is None:
                entry.pop("sha256")
        return canonical_bytes(payload)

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


def matches_repo_blob(path: Path, root: Path, commit: str, digest: str) -> bool:
    """True when captured bytes match the tracked blob at commit in root."""
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_root):
        return False
    rel = resolved_path.relative_to(resolved_root).as_posix()
    try:
        result = subprocess.run(  # noqa: S603
            ["git", "-C", str(resolved_root), "cat-file", "blob", f"{commit}:{rel}"],  # noqa: S607
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
        )
    except OSError:
        return False
    return result.returncode == 0 and hashlib.sha256(result.stdout).hexdigest() == digest


def discover_corpus_files(
    directory: Path, *, identity_path: Path | None = None, trigger: str = "nora",
    default_member: Callable[[Anchor], PersonRef] | None = None,
    names: set[str] | None = None,
) -> dict[str, tuple[Corpus, Path, str]]:
    corpora: dict[str, tuple[Corpus, Path, str]] = {}
    for path in sorted(directory.glob("*.yaml")):
        raw = path.read_bytes()
        text = raw.decode("utf-8")
        document = yaml.safe_load(text)
        version = document.get("schema_version") if isinstance(document, dict) else None
        if type(version) is not int or version != 1:
            continue
        if names is not None and document.get("corpus") not in names:
            continue
        corpus = load_corpus(path, trigger=trigger, identity_path=identity_path,
                             default_member=default_member, resolve_identity=names is not None,
                             raw_text=text)
        if corpus.corpus in corpora:
            raise ValueError("duplicate v1 corpus name")
        corpora[corpus.corpus] = (corpus, path, hashlib.sha256(raw).hexdigest())
    if not corpora:
        raise ValueError("no v1 corpus found")
    return corpora


def discover_corpora(
    directory: Path, *, identity_path: Path | None = None, trigger: str = "nora",
    default_member: Callable[[Anchor], PersonRef] | None = None,
    names: set[str] | None = None,
) -> list[Corpus]:
    return [
        corpus for corpus, _, _ in discover_corpus_files(
            directory, identity_path=identity_path, trigger=trigger,
            default_member=default_member, names=names,
        ).values()
    ]


def case_version(case: Case) -> str:
    return f"{case.id}@{case.version}"


def _selection(
    selector: str,
    discovered: dict[str, tuple[Corpus, Path, str]],
    exclude: Sequence[str] = (),
    *,
    root: Path = REPO,
    subject_sha: str,
) -> tuple[list[PlannedCorpus], int]:
    corpora = [corpus for corpus, _, _ in discovered.values()]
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
            _, path, digest = discovered[corpus.corpus]
            file_sha = None if matches_repo_blob(path, root, subject_sha, digest) else digest
            planned.append(PlannedCorpus(corpus=corpus.corpus, k=k, bind=corpus.defaults.bind,
                                         cases=sorted(map(case_version, cases)), sha256=file_sha))
            estimate += k * sum(sum(stimulus.message is not None or stimulus.advance is not None
                                    for stimulus in case.stimuli)
                                + sum(row.judge is not None for row in case.expect)
                                for case in cases)
    return planned, estimate


def source_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source-url", default=os.environ.get("NORA_EVAL_SOURCE_URL"),
                        help="source database URL (or NORA_EVAL_SOURCE_URL)")
    parser.set_defaults(revocation_authority_url=os.environ.get(REVOCATION_AUTHORITY_ENV))


def config_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=Path("config.example.toml"))


async def check_reflection_windows(case: Case, url: str, config: Any) -> None:
    """Require a natural wake in each selected reflection window before any dispatch."""
    anchor = case.anchor
    since = datetime.fromtimestamp(anchor.before_ms / 1000, UTC)
    handles = pseudonyms.resolve(case.world.handles)

    def self_ids(platform: str) -> frozenset[str]:
        return frozenset({handles.get(platform, situation.bridge_handle(platform))})

    for stimulus in case.stimuli:
        if (window := stimulus.window) is None:
            continue
        if window.since_ms is not None:
            since = datetime.fromtimestamp(window.since_ms / 1000, UTC)
        if window.until_ms is not None:
            until = datetime.fromtimestamp(window.until_ms / 1000, UTC)
        else:
            assert window.duration is not None
            until = since + window.duration
        try:
            first = await first_chat_wake(
                url, platform=anchor.platform, room=pseudonyms.resolve(anchor.conversation_id),
                since=since, until=until, config=config, self_ids=self_ids,
            )
        except (SQLAlchemyError, OSError):
            raise EvidenceError("cannot read reflection inputs from saved database") from None
        label = f"{case.id}/{stimulus.id}"
        if first is None:
            raise ValueError(f"{label} has no admissible wake in saved chat inputs")
        if first > until:
            local = first.astimezone(ZoneInfo(config.timezone))
            raise ValueError(f"{label} ends before first wake at {local.isoformat()} "
                             f"(until_ms must be at least {int(first.timestamp() * 1000)})")
        since = until


def plan_main(
    argv: Sequence[str], *, root: Path = REPO, corpora: Path = CORPORA,
    lock_path: Path | None = None,
    read_cut: Callable[[str], Awaitable[SourceCut]] = read_source_cut,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals plan")
    parser.add_argument("selector")
    parser.add_argument(
        "--exclude", action="append", default=[], metavar="SELECTOR",
        help="drop the cases another selector names; repeatable")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--corpora", type=Path, default=corpora,
                        help="corpus directory (default: evals/corpora)")
    source_option(parser)
    config_option(parser)
    parser.add_argument("--saved-database", metavar="NAME",
                        help="saved database for reflection windows (default: source database)")
    parser.add_argument("--live", action="store_true", help="plan the configured model gateway")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--max-output-tokens", type=int, default=40_000)
    parser.add_argument("--restore-check", nargs=argparse.REMAINDER, metavar="ARG")
    args = parser.parse_args(argv)
    try:
        if args.live and args.max_requests is None:
            raise ValueError("--live requires an explicit --max-requests")
        sha = clean_head(root)
        discovered = discover_corpus_files(args.corpora)
        planned, estimate = _selection(
            args.selector, discovered, args.exclude,
            root=root, subject_sha=sha,
        )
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

        async def preflight() -> SourceCut:
            cut = await read_cut(args.source_url)
            for selection in planned:
                if selection.corpus != "reflection":
                    continue
                saved = (_sibling(args.source_url, args.saved_database)
                         if args.saved_database else args.source_url)
                for case in discovered[selection.corpus][0].cases:
                    if case_version(case) in selection.cases:
                        await check_reflection_windows(case, saved, cfg.cognition)
            return cut

        cut = asyncio.run(preflight())
        restore = (RestoreCheck(argv=args.restore_check, inputs=restore_inputs(args.restore_check))
                   if args.restore_check is not None else None)
        plan = Plan(
            schema_version=2, subject_sha=sha, subject_pins=SUBJECT_PINS,
            lock_hash=lock_hash(lock), source_cut=cut,
            revocation_authority=RevocationAuthority.from_url(authority),
            budget=Budget(estimated_requests=estimate,
                          max_requests=max(1, estimate) if args.max_requests is None
                          else args.max_requests, max_output_tokens=args.max_output_tokens),
            model_gateway=gateway, corpora=planned, restore_check=restore, embedder=embedder)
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
