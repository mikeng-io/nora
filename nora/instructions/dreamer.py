"""Assemble one reflection job with shared instructions and hash exactly what is sent."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from ..domain.prompt import escape_attr
from ..domain.provenance import instruction_sha256
from ..obs.metrics import Metrics
from .frontmatter import InstructionError, ParsedDocument, parse_document
from .reload import DirectoryWatcher, Loaded

log = logging.getLogger("nora.instructions.dreamer")

RELOAD_FAILURES_COUNTER = "nora_dreamer_instruction_reload_failures_total"

OBJECTIVE_KIND = "objective"
SKILL_KIND = "skill"
SHARED_KIND = "shared"
KINDS = (OBJECTIVE_KIND, SKILL_KIND, SHARED_KIND)
_PASS_POSITION = 50
_REQUIRED_SHARED = {"role", "evidence", "ground-rules"}
PROMPT_NAME = re.compile(r"^[a-z0-9_-]{1,64}$")

CHANGE_POLICIES = ("operator-only", "agent-may-edit")

REQUIRED = ("name", "kind", "version", "applies_to", "description", "change_policy")

# The tag the objective arrives in, so the model sees where the authored text
# ends and the XML-framed input begins.
OBJECTIVE_TAG = "objective"


def render_part(*, tag: str, name: str, body: str) -> str:
    """Exactly the bytes of the assembled prompt: one function, so the text
    and its hash cannot differ. Only `name` is rendered, escaped; descriptions
    are repo metadata and an attribute never says what a part contains."""
    return "\n".join((
        f'<{tag} name="{escape_attr(name)}">',
        body.strip("\n"),
        f"</{tag}>",
    ))


@dataclass(frozen=True)
class InstructionSet:
    """One run's instruction: the text sent, its digest stamped on every row
    the run writes, and `{name: version}`. One object, so the text and the
    digest cannot disagree."""

    text: str
    sha256: str
    versions: dict[str, int]


@dataclass(frozen=True)
class DreamerSkill:
    """Inject after session instructions under the skill name. Hash the exact body after trimming
    blank lines so session versions identify what the model read. Archive each load by content."""

    name: str
    instructions: str
    sha256: str
    version: int


@dataclass(frozen=True)
class _Corpus:
    objectives: dict[str, ParsedDocument]
    shared: dict[int, ParsedDocument]
    checks: dict[str, ParsedDocument]
    skills: dict[str, ParsedDocument]


class DreamerInstructions:
    """Reload reflection passes, shared rules and independent checks as one corpus."""

    def __init__(
        self, dir: Path, *, reload: str = "mtime", strict: bool = True,
        metrics: Metrics,
    ) -> None:
        self._dir = Path(dir)
        self._strict = strict
        self._cache: dict[str, InstructionSet] = {}
        self._generation = 0
        self._watcher: DirectoryWatcher[_Corpus] = DirectoryWatcher(
            self._dir, scan=self._scan, metrics=metrics, subject="dreamer_instructions",
            failure_counter=RELOAD_FAILURES_COUNTER, error=InstructionError,
            log=log, glob="**/*.md", reload=reload,
        )

    @property
    def reload_failures(self) -> int:
        return self._watcher.failures

    def loaded(self) -> Loaded:
        """The Dreamer's objective and skill files currently served and
        when they were loaded (`nora.app.revisions` records each load)."""
        return self._watcher.loaded()

    def for_objective(self, name: str) -> InstructionSet:
        """One objective, tagged (`render_part`), hashed and versioned.

        The tag matches the XML-framed INPUT that follows as the first user
        message (`<transcript>`, `<standing_prior>`, every `ContextBlock`).
        """
        corpus = self._current()
        cached = self._cache.get(name)
        if cached is not None:
            return cached
        objective = self._objective(corpus, name)
        parts = {**corpus.shared, _PASS_POSITION: objective}
        ordered = [parts[position] for position in sorted(parts)]
        body = "\n\n".join(doc.body.strip("\n") for doc in ordered)
        text = render_part(tag=OBJECTIVE_TAG, name=objective.name, body=body)
        instructions = InstructionSet(
            text=text,
            sha256=instruction_sha256(text),
            versions={doc.name: _version(doc) for doc in ordered},
        )
        self._cache[name] = instructions
        return instructions

    def objective_body(self, name: str) -> str:
        """Return the exact on-disk body. Observers reread per tick so live edits take effect."""
        corpus = self._current()
        if name in corpus.checks:
            return corpus.checks[name].body
        return self._objective(corpus, name).body

    def _objective(self, corpus: _Corpus, name: str) -> ParsedDocument:
        """One objective by name, or a refusal that names the ones there."""
        objective = corpus.objectives.get(name)
        if objective is None:
            known = ", ".join(sorted(corpus.objectives)) or "(none)"
            raise InstructionError(
                f"unknown Dreamer objective {name!r} in {self._dir / 'passes'} "
                f"— have: {known}"
            )
        return objective

    def objective_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._current().objectives))

    def skill(self, name: str) -> DreamerSkill | None:
        """One skill by name, as the corpus serves it now (hot-reloaded), or
        None when no skill of that name is loaded: `SessionGuidance` turns a None
        into the refusal that names it."""
        doc = self._current().skills.get(name)
        if doc is None:
            return None
        instructions = doc.body.strip("\n")
        return DreamerSkill(
            name=doc.name, instructions=instructions,
            sha256=hashlib.sha256(instructions.encode("utf-8")).hexdigest(),
            version=_version(doc),
        )

    def _current(self) -> _Corpus:
        corpus = self._watcher.current()
        if self._watcher.generation != self._generation:
            self._generation = self._watcher.generation
            self._cache.clear()
        return corpus

    def _scan(self) -> _Corpus:
        objectives = self._named("passes", OBJECTIVE_KIND)
        checks = self._named("checks", OBJECTIVE_KIND)
        shared = self._shared()
        names = {doc.name for doc in shared.values()}
        if objectives.keys() & (names | checks.keys()):
            raise InstructionError("duplicate objective name across reflection files")
        return _Corpus(objectives, shared, checks, self._named("skills", SKILL_KIND))

    def _shared(self) -> dict[int, ParsedDocument]:
        shared: dict[int, ParsedDocument] = {}
        names: set[str] = set()
        for path in sorted(self._dir.glob("*.md")):
            match = re.fullmatch(r"([0-9]{2})_.+\.md", path.name)
            if not match:
                raise InstructionError(f"{path.name}: expected a two-digit position")
            position = int(match[1])
            if position == _PASS_POSITION or position in shared:
                raise InstructionError(f"{path.name}: position {position} already taken")
            doc = self._parse(path, expected_kind=SHARED_KIND)
            if doc is None or doc.name in names:
                raise InstructionError(f"{path.name}: invalid or duplicate shared instruction")
            shared[position] = doc
            names.add(doc.name)
        if missing := _REQUIRED_SHARED - names:
            raise InstructionError(f"missing shared Dreamer instructions: {sorted(missing)}")
        return shared

    def _named(self, subdir: str, kind: str) -> dict[str, ParsedDocument]:
        """Index files by name, treating an absent directory as empty."""
        out: dict[str, ParsedDocument] = {}
        for path in sorted((self._dir / subdir).glob("*.md")):
            parsed = self._parse(path, expected_kind=kind)
            if parsed is None:
                continue
            if parsed.name in out:
                raise InstructionError(
                    f"duplicate {kind} name {parsed.name!r}: "
                    f"{out[parsed.name].path.name}, {path.name}"
                )
            out[parsed.name] = parsed
        return out

    def _parse(self, path: Path, *, expected_kind: str) -> ParsedDocument | None:
        try:
            parsed = parse_document(path, required=REQUIRED, name_re=PROMPT_NAME)
            if not parsed.body.strip():
                raise InstructionError(f"{path.name}: empty instruction")
            kind = str(parsed.meta.get("kind"))
            if kind not in KINDS:
                raise InstructionError(
                    f"{path.name}: kind {kind!r} is not one of {', '.join(KINDS)}"
                )
            if kind != expected_kind:
                raise InstructionError(
                    f"{path.name}: kind {kind!r} does not belong in "
                    f"{path.parent.name}/ — that directory holds {expected_kind!r}"
                )
            change_policy = str(parsed.meta.get("change_policy"))
            if change_policy not in CHANGE_POLICIES:
                raise InstructionError(
                    f"{path.name}: change_policy {change_policy!r} is not one of "
                    f"{', '.join(CHANGE_POLICIES)}"
                )
            _version(parsed)                      # int(), or an InstructionError
        except InstructionError:
            if self._strict:
                raise
            log.warning("skipping invalid Dreamer instruction file %s", path.name)
            return None
        return parsed


def _version(doc: ParsedDocument) -> int:
    try:
        return int(doc.meta["version"])
    except (KeyError, TypeError, ValueError) as exc:
        raise InstructionError(
            f"{doc.path.name}: version must be an integer"
        ) from exc
